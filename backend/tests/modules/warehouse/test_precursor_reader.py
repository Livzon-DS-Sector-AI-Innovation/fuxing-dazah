"""易制毒三表：飞书读取与运行参数坐标解析。

坐标由运维在「系统配置 → 运行参数 → 易制毒」里填：Base token + 入库表/出库表/月度平衡表
三张表的 table_id（或直接粘整条多维表链接）。这些测试锁定「各种填法都能解析、缺项能
说清楚缺什么、飞书失败能转成可读错误」。
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import pytest

from app.core.time import APP_TZ
from app.modules.warehouse.precursor import feishu_reader
from app.modules.warehouse.precursor.errors import (
    PrecursorConfigError,
    PrecursorFeishuError,
)
from app.modules.warehouse.precursor.feishu_reader import (
    BitableCoordinates,
    PrecursorFeishuReader,
    TableRef,
    load_material_names,
    parse_table_ref,
    resolve_config,
    resolve_coordinates,
)
from app.platform.integrations.feishu.http import FeishuAPIError

BASE = "LmuBb3WREah3BzsZW8CcfHqAnI3"
IN_TABLE = "tblQ8gFCdGkK1dwT"
OUT_TABLE = "tblIDHqvZkMQBXIz"
BAL_TABLE = "tblu0ou7dOeMY0TG"
URL_IN = f"https://xxx.feishu.cn/base/{BASE}?table={IN_TABLE}&view=vewN0Mitq8"
URL_OUT = f"https://xxx.feishu.cn/base/{BASE}?table={OUT_TABLE}&view=vewN0Mitq8"
URL_BAL = f"https://xxx.feishu.cn/base/{BASE}?table={BAL_TABLE}&view=vewv8uDu1D"


class _StubStore:
    """runtime_store 替身：按 key 返回预设值，未配置的 key 返回空串。"""

    def __init__(self, values: dict[str, str]) -> None:
        self._values = values

    def get_value(self, key: str) -> object:
        return self._values.get(key, "")


@pytest.fixture
def runtime(monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    """替换运行参数读取；返回可写的 dict，测试往里填即视为已配置。"""
    values: dict[str, str] = {}
    monkeypatch.setattr(feishu_reader, "runtime_store", _StubStore(values))
    return values


def _ms(year: int, month: int, day: int) -> int:
    """北京时间某天 0 点的毫秒时间戳（飞书日期列的存储形态）。"""
    return int(datetime(year, month, day, tzinfo=APP_TZ).timestamp() * 1000)


def _configured(values: dict[str, str], **overrides: str) -> dict[str, str]:
    values.update(
        {
            feishu_reader.KEY_BASE_TOKEN: BASE,
            feishu_reader.KEY_INBOUND_TABLE: IN_TABLE,
            feishu_reader.KEY_OUTBOUND_TABLE: OUT_TABLE,
            feishu_reader.KEY_BALANCE_TABLE: BAL_TABLE,
            **overrides,
        }
    )
    return values


class TestParseTableRef:
    def test_full_url_yields_base_and_table(self) -> None:
        """粘贴整条多维表链接：解析出 Base 的 app_token 与 table_id。"""
        assert parse_table_ref(URL_IN) == (BASE, IN_TABLE)

    def test_bare_table_id_has_no_base(self) -> None:
        """只填 tbl 开头的 table_id：table_id 取到，Base 需由 Base token 参数补齐。"""
        assert parse_table_ref(OUT_TABLE) == (None, OUT_TABLE)

    def test_blank_and_garbage(self) -> None:
        """空值视为未填；既不是链接也不是 table_id 的内容报「无法识别」。"""
        assert parse_table_ref("  ") == (None, None)
        with pytest.raises(PrecursorConfigError):
            parse_table_ref("入库表")


class TestResolveCoordinates:
    def test_base_token_plus_table_ids(self, runtime: dict[str, str]) -> None:
        """Base token + 三个 table_id：入库表/出库表/平衡表都解析到同一 Base。"""
        _configured(runtime)
        coords = resolve_coordinates()
        assert coords == BitableCoordinates(
            inbound=TableRef(BASE, IN_TABLE),
            outbound=TableRef(BASE, OUT_TABLE),
            balance=TableRef(BASE, BAL_TABLE),
        )
        assert resolve_config().configured is True

    def test_urls_without_base_token(self, runtime: dict[str, str]) -> None:
        """不填 Base token、三项都粘链接（带视图参数）：各自从链接里取 Base 与 table。"""
        _configured(runtime, **{
            feishu_reader.KEY_BASE_TOKEN: "",
            feishu_reader.KEY_INBOUND_TABLE: URL_IN,
            feishu_reader.KEY_OUTBOUND_TABLE: URL_OUT,
            feishu_reader.KEY_BALANCE_TABLE: URL_BAL,
        })
        coords = resolve_coordinates()
        assert coords.outbound == TableRef(BASE, OUT_TABLE)
        assert coords.balance == TableRef(BASE, BAL_TABLE)

    def test_bare_id_without_base_token_is_incomplete(self, runtime: dict[str, str]) -> None:
        """只填 table_id 不填 Base token：提示缺 Base token，而不是拿着空 token 去调飞书。"""
        # 平衡表粘的是整条链接、自带 Base，所以缺的只是两张流水表的 Base token
        _configured(
            runtime, **{feishu_reader.KEY_BASE_TOKEN: "", feishu_reader.KEY_BALANCE_TABLE: URL_BAL}
        )
        view = resolve_config()
        assert view.configured is False
        assert view.missing == ("Base token",)
        with pytest.raises(PrecursorConfigError, match="系统配置"):
            resolve_coordinates()

    def test_missing_items_are_named(self, runtime: dict[str, str]) -> None:
        """什么都没填：提示里点明缺入库表/出库表/平衡表 table_id。"""
        view = resolve_config()
        assert view.configured is False
        assert set(view.missing) == {"入库表 table_id", "出库表 table_id", "平衡表 table_id"}

    def test_missing_balance_table_is_named(self, runtime: dict[str, str]) -> None:
        """只配了两张流水表、没配平衡表：提示缺「平衡表 table_id」，生成时报配置错误。"""
        _configured(runtime, **{feishu_reader.KEY_BALANCE_TABLE: ""})
        view = resolve_config()
        assert view.configured is False
        assert view.missing == ("平衡表 table_id",)
        with pytest.raises(PrecursorConfigError, match="平衡表"):
            resolve_coordinates()

    def test_unrecognized_value_is_reported_not_raised(self, runtime: dict[str, str]) -> None:
        """填了无法识别的内容：配置状态页能看到是哪一项，生成时再报错。"""
        _configured(runtime, **{feishu_reader.KEY_INBOUND_TABLE: "随便写的"})
        assert "入库表坐标无法识别" in resolve_config().missing
        with pytest.raises(PrecursorConfigError):
            resolve_coordinates()

    def test_config_view_masks_token(self, runtime: dict[str, str]) -> None:
        """配置状态回给前端时 app_token 脱敏，只留后 4 位。"""
        _configured(runtime)
        view = resolve_config()
        assert view.base_token_masked == f"****{BASE[-4:]}"
        assert view.inbound is not None and view.inbound.table_id == IN_TABLE
        assert view.balance is not None and view.balance.table_id == BAL_TABLE


class TestFetchRecords:
    async def test_normalizes_both_tables(self) -> None:
        """读两张表并归一化：公式列证号/批号、字符串数量、毫秒时间戳都能取到。"""
        seen: list[dict[str, Any]] = []

        async def fake_fetch(app_token: str, table_id: str, **kwargs: Any) -> list[Any]:
            seen.append({"app_token": app_token, "table_id": table_id, **kwargs})
            if table_id == IN_TABLE:
                return [
                    "not-a-dict",  # 脏数据应被丢弃
                    {
                        "record_id": "in1",
                        "fields": {
                            "证号": [{"text": "G35260463179323", "type": "text"}],
                            "批号": [{"text": "10405-261101", "type": "text"}],
                            "物料名称": "丙酮",
                            "数量": "9.44",
                            "单位": "吨",
                            "入库日期": _ms(2026, 11, 19),
                        },
                    },
                ]
            return [
                {
                    "record_id": "out1",
                    "fields": {
                        "备案证号": "*G35260385808448",
                        "物料批号": "H26092001",
                        "物料名称": "丙酮",
                        "数量": "6.08",
                        "单位": "吨",
                        "出库日期": _ms(2026, 11, 3),
                        "领料部门": "提炼工程六部",
                    },
                }
            ]

        reader = PrecursorFeishuReader(app_id="cli_x", app_secret="secret", fetch_all=fake_fetch)
        coords = BitableCoordinates(
            inbound=TableRef(BASE, IN_TABLE),
            outbound=TableRef(BASE, OUT_TABLE),
            balance=TableRef(BASE, BAL_TABLE),
        )

        async def run() -> tuple[list[Any], list[Any]]:
            return await reader.fetch_records(coords)

        inbound, outbound = await run()
        assert [(r.cert, r.batch, r.qty, r.day) for r in inbound] == [
            ("G35260463179323", "10405-261101", Decimal("9.44"), date(2026, 11, 19))
        ]
        assert [(r.cert, r.dept, r.day) for r in outbound] == [
            ("G35260385808448", "提炼工程六部", date(2026, 11, 3))
        ]
        assert [(call["app_token"], call["table_id"], call["page_size"]) for call in seen] == [
            (BASE, IN_TABLE, 500),
            (BASE, OUT_TABLE, 500),
        ]
        assert seen[0]["app_id"] == "cli_x" and seen[0]["app_secret"] == "secret"

    async def test_reads_balance_rows_from_balance_table(self) -> None:
        """读月度平衡表：用平衡表的坐标，原样返回记录（非字典的脏数据丢弃）。"""
        seen: list[str] = []

        async def fake_fetch(app_token: str, table_id: str, **kwargs: Any) -> list[Any]:
            seen.append(table_id)
            return ["not-a-dict", {"record_id": "bal1", "fields": {"月份": "2026-11"}}]

        reader = PrecursorFeishuReader(app_id="cli_x", app_secret="secret", fetch_all=fake_fetch)
        coords = BitableCoordinates(
            inbound=TableRef(BASE, IN_TABLE),
            outbound=TableRef(BASE, OUT_TABLE),
            balance=TableRef(BASE, BAL_TABLE),
        )
        rows = await reader.fetch_balance_rows(coords)
        assert seen == [BAL_TABLE]
        assert rows == [{"record_id": "bal1", "fields": {"月份": "2026-11"}}]

    async def test_feishu_failure_becomes_readable_error(self) -> None:
        """飞书接口报错（权限/网络/业务码）时转成 PrecursorFeishuError，API 层回 502。"""
        async def failing_fetch(*args: Any, **kwargs: Any) -> list[dict[str, Any]]:
            raise FeishuAPIError("飞书 API 失败: code=91403 msg=no permission")

        reader = PrecursorFeishuReader(app_id="cli_x", app_secret="secret", fetch_all=failing_fetch)
        with pytest.raises(PrecursorFeishuError, match="91403"):
            await reader.fetch_items(TableRef(BASE, IN_TABLE))

    def test_credentials_default_to_warehouse_app(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """不显式传凭证时用仓储专属飞书应用，与仓储其他飞书调用一致。"""
        settings = SimpleNamespace(WAREHOUSE_FEISHU_APP_ID="cli_wh", WAREHOUSE_FEISHU_APP_SECRET="s3")
        monkeypatch.setattr(feishu_reader, "get_settings", lambda: settings)
        reader = PrecursorFeishuReader()
        assert reader._app_id == "cli_wh" and reader._app_secret == "s3"


class TestMaterialNames:
    def test_default_list_when_not_configured(self, runtime: dict[str, str]) -> None:
        """未配置物料清单时用默认清单（含四种常见易制毒）。"""
        names = load_material_names()
        assert {"盐酸", "硫酸", "丙酮", "三氯甲烷"} <= names

    def test_custom_list_splits_separators(self, runtime: dict[str, str]) -> None:
        """自定义清单支持中英文逗号、顿号、换行分隔，并去掉空白项。"""
        runtime[feishu_reader.KEY_MATERIAL_NAMES] = "盐酸，丙酮、甲苯\n乙醚; 硫酸，,"
        assert load_material_names() == frozenset({"盐酸", "丙酮", "甲苯", "乙醚", "硫酸"})
