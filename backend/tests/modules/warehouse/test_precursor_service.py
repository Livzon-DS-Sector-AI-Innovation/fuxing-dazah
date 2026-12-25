"""易制毒三表 service：时间段校验、「读飞书 → 组装」编排、按已保存数据导出。"""

from __future__ import annotations

import io
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

import pytest
from openpyxl import load_workbook

from app.modules.warehouse.precursor import feishu_reader, service
from app.modules.warehouse.precursor.balance import (
    BalanceGroup,
    BalanceLine,
    BalanceRead,
    PrecursorReport,
    Signoff,
    build_report,
)
from app.modules.warehouse.precursor.errors import PrecursorConfigError
from app.modules.warehouse.precursor.excel_export import export_report_workbook
from app.modules.warehouse.precursor.feishu_reader import (
    BitableCoordinates,
    TableRef,
    load_material_names,
)
from app.modules.warehouse.precursor.records import Direction, MovementRecord
from app.modules.warehouse.precursor.schemas import (
    PrecursorReportResponse,
    PrecursorSignoff,
)
from app.modules.warehouse.precursor.service import (
    PrecursorPayloadError,
    PrecursorPeriodError,
    validate_period,
)


def _seg(text: str) -> list[dict[str, str]]:
    """公式列在飞书接口里的形态：文本片段数组。"""
    return [{"text": text, "type": "text"}]


def _person(*names: str) -> list[dict[str, str]]:
    """人员列在飞书接口里的形态：选了的人。"""
    return [{"id": f"ou_{name}", "name": name} for name in names]


def _balance_row(**overrides: Any) -> dict[str, Any]:
    """一条飞书月度平衡表记录：丙酮 H26112004，11-20 入库 8 吨，提炼工程四部领走 0.64 吨（使用人已签）。"""
    fields: dict[str, Any] = {
        "月份": "2026-11",
        "序": _seg("1020261120"),
        "组内序": _seg("99999|033|提炼工程四部"),
        "首行": 1,
        "本月入库": 1,
        "证号": _seg("G35260503738660"),
        "备案证号": "*G35260503738660",
        "批号": _seg("H26112004"),
        "批次": _seg("G35260503738660|H26112004"),
        "物料名称": "丙酮",
        "品名": "丙酮",
        "级别": "工业级",
        "入库单位": "吨",
        "上月转存": "/",
        "入库数量": "8",
        "入库时间": "2026-11-20",
        "领料部门": "提炼工程四部",
        "出库单位": "吨",
        "出库数量": "0.64",
        "出库时间": "2026-11-26",
        "本月结余": "7.36",
        "仓管员人员": _person("张三", "李四"),
        "使用人人员": _person("王五"),
    }
    fields.update(overrides)
    return {"record_id": f"bal-{fields['月份']}", "fields": fields}


class _StubStore:
    def __init__(self) -> None:
        self.values: dict[str, str] = {}

    def get_value(self, key: str) -> object:
        return self.values.get(key, "")


class _FakeReader:
    """替换 PrecursorFeishuReader：不碰网络，直接回预设流水与平衡表行。"""

    instances: list[dict[str, Any]] = []

    def __init__(self, **kwargs: Any) -> None:
        self.kwargs = kwargs

    async def fetch_records(self, coordinates: BitableCoordinates) -> tuple[list[Any], list[Any]]:
        _FakeReader.instances.append({"coords": coordinates})
        inbound = [
            MovementRecord(
                direction="inbound", record_id="in1", cert="G35260503738660",
                batch="H26112004", name="丙酮", grade="工业级", qty=Decimal("8"),
                unit="吨", day=date(2026, 11, 20), dept="", supplier="", doc_no="", issues=(),
            )
        ]
        outbound: list[Any] = []
        return inbound, outbound

    async def fetch_balance_rows(self, coordinates: BitableCoordinates) -> list[dict[str, Any]]:
        # 12 月那行不该被 11 月的时间段读到
        return [_balance_row(), _balance_row(月份="2026-12")]


@pytest.fixture
def wired(monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    """把坐标、飞书读取、运行参数都换成不出网的替身。"""
    store = _StubStore()
    monkeypatch.setattr(feishu_reader, "runtime_store", store)
    monkeypatch.setattr(service, "resolve_coordinates", lambda: BitableCoordinates(
        inbound=TableRef("base", "tblIN"),
        outbound=TableRef("base", "tblOUT"),
        balance=TableRef("base", "tblBAL"),
    ))
    monkeypatch.setattr(service, "PrecursorFeishuReader", _FakeReader)
    _FakeReader.instances = []
    return store.values


class TestValidatePeriod:
    def test_reversed_period_is_rejected(self) -> None:
        """开始晚于结束的时间段直接拒绝。"""
        with pytest.raises(PrecursorPeriodError, match="开始日期"):
            validate_period(date(2026, 11, 20), date(2026, 11, 1))

    def test_too_long_period_is_rejected(self) -> None:
        """跨度超过一年拒绝，避免误选超长区间。"""
        with pytest.raises(PrecursorPeriodError, match="跨度"):
            validate_period(date(2025, 1, 1), date(2025, 1, 1) + timedelta(days=service.MAX_PERIOD_DAYS))

    def test_one_year_is_accepted(self) -> None:
        """恰好一年（含首尾）可以通过。"""
        validate_period(date(2026, 1, 1), date(2026, 12, 31))


class TestGenerateReport:
    async def test_reads_feishu_and_assembles_report(self, wired: dict[str, str]) -> None:
        """生成 = 用解析出的坐标读入库表/出库表/平衡表 → 列流水表，平衡表原样取飞书的行。"""
        report = await service.generate_report(date(2026, 11, 1), date(2026, 11, 30))
        assert isinstance(report, PrecursorReport)
        assert _FakeReader.instances[0]["coords"].balance.table_id == "tblBAL"
        assert [row.name for row in report.inbound_rows] == ["丙酮"]
        assert report.balance_months == ("2026-11",)
        assert [
            (group.cert_display, group.month, group.inbound_qty, group.closing)
            for group in report.balance_groups
        ] == [("*G35260503738660", "2026-11", "8", "7.36")]

    async def test_movements_come_along_with_the_report(self, wired: dict[str, str]) -> None:
        """生成时读到的入库 / 出库流水原样带出来（全部历史），供平衡表出现负数时回查原因。"""
        report, inbound, outbound = await service.generate_report_with_records(
            date(2026, 11, 21), date(2026, 11, 30)
        )
        assert report.inbound_rows == ()  # 报表只留时间段内的流水
        assert [record.record_id for record in inbound] == ["in1"]  # 流水是读到的全部
        assert outbound == ()

    async def test_partial_month_reads_the_whole_month_balance(
        self, wired: dict[str, str]
    ) -> None:
        """时间段不是整月：入库表只列区间内的记录，平衡表仍读该月整月的行。"""
        report = await service.generate_report(date(2026, 11, 21), date(2026, 11, 30))
        assert report.inbound_rows == ()  # 11-20 入库不在 21~30 内
        assert report.balance_months == ("2026-11",)
        assert len(report.balance_groups) == 1

    async def test_material_filter_comes_from_runtime_param(self, wired: dict[str, str]) -> None:
        """易制毒清单取自运行参数：清单外的物料既不进流水表，也不读它的平衡表行。"""
        wired[feishu_reader.KEY_MATERIAL_NAMES] = "盐酸"
        assert load_material_names() == frozenset({"盐酸"})
        report = await service.generate_report(date(2026, 11, 1), date(2026, 11, 30))
        assert report.inbound_rows == ()
        assert report.balance_groups == ()

    async def test_missing_coordinates_raises_config_error(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """坐标没配好时在读飞书之前就报配置错误，不会发起网络请求。"""
        monkeypatch.setattr(feishu_reader, "runtime_store", _StubStore())
        with pytest.raises(PrecursorConfigError, match="系统配置"):
            await service.generate_report(date(2026, 11, 1), date(2026, 11, 30))

    async def test_export_returns_workbook_and_filename(self, wired: dict[str, str]) -> None:
        """导出返回 xlsx 字节与带时间段的文件名。"""
        content, filename = await service.export_report(date(2026, 11, 1), date(2026, 11, 30), ())
        assert content[:2] == b"PK"  # xlsx 是 zip 包
        assert filename == "易制毒三表-2026-11.xlsx"

    async def test_signatures_come_along_when_generating(self, wired: dict[str, str]) -> None:
        """生成时把月度平衡表里选的签的人（含提醒用的 open_id）一并带进报表。"""
        report = await service.generate_report(date(2026, 11, 1), date(2026, 11, 30))
        (group,) = report.balance_groups
        (line,) = group.lines
        assert group.keeper_sign == Signoff(("张三", "李四"), ("ou_张三", "ou_李四"))
        assert line.user_sign == Signoff(("王五",), ("ou_王五",))
        assert line.picker_sign == Signoff()  # 领料员还没选人


def _movement(
    direction: Direction, cert: str, batch: str, qty: str, day: date, dept: str = ""
) -> MovementRecord:
    return MovementRecord(
        direction=direction,
        record_id=f"{direction}-{batch}-{day}-{dept}",
        cert=cert,
        batch=batch,
        name="丙酮",
        grade="工业级",
        qty=Decimal(qty),
        unit="吨",
        day=day,
        dept=dept,
        supplier="",
        doc_no="",
        issues=(),
    )


def _line(
    dept: str,
    qty: str | None,
    balance: str,
    day: str | None = None,
    user: Signoff = Signoff(),
) -> BalanceLine:
    return BalanceLine(
        dept=dept, qty=qty, date_from=day, date_to=day, balance=balance, user_sign=user
    )


def _balance() -> BalanceRead:
    """与流水对应的平衡表批次组：沿用上月结存的一批 + 本月购买当月出库一批（仓管员、使用人已签）。"""
    carried = BalanceGroup(
        month="2026-11",
        cert="G35260385808448",
        cert_display="G35260385808448",
        batch="H26092001",
        name="丙酮",
        display_name="丙酮",
        grade="CP级",
        unit="吨",
        has_inbound=False,
        inbound_qty=None,
        inbound_date=None,
        opening="6.08",
        lines=(_line("提炼工程六部", "6.08", "0", "2026-11-03"),),
        closing="0",
        negative=False,
    )
    bought = BalanceGroup(
        month="2026-11",
        cert="G35260463179323",
        cert_display="*G35260463179323",
        batch="10405-261101",
        name="丙酮",
        display_name="丙酮",
        grade="CP级",
        unit="吨",
        has_inbound=True,
        inbound_qty="9.44",
        inbound_date="2026-11-19",
        opening=None,
        lines=(_line("提炼工程四部", "0.64", "8.8", "2026-11-26", Signoff(("王五",))),),
        closing="8.8",
        negative=False,
        keeper_sign=Signoff(("张三", "李四")),
    )
    return BalanceRead(("2026-11",), (carried, bought))


def _sample_report() -> PrecursorReport:
    """一份有代表性的生成结果：沿用上月结存的批次 + 本月购买当月出库的批次。"""
    inbound = [_movement("inbound", "G35260463179323", "10405-261101", "9.44", date(2026, 11, 19))]
    outbound = [
        _movement("outbound", "G35260385808448", "H26092001", "9.92", date(2026, 10, 10), "提炼工程六部"),
        _movement("outbound", "G35260385808448", "H26092001", "6.08", date(2026, 11, 3), "提炼工程六部"),
        _movement("outbound", "G35260463179323", "10405-261101", "0.64", date(2026, 11, 26), "提炼工程四部"),
    ]
    return build_report(
        inbound, outbound, date(2026, 11, 1), date(2026, 11, 30), frozenset({"丙酮"}), _balance()
    )


def _json_payload(report: PrecursorReport) -> PrecursorReportResponse:
    """模拟「前端拿到 JSON → 保存在本地 → 原样交回来」。"""
    return PrecursorReportResponse.model_validate_json(
        PrecursorReportResponse.model_validate(report).model_dump_json()
    )


def _workbook_content(content: bytes) -> dict[str, Any]:
    """工作簿逐格内容 + 合并区域，用于比对两份导出件。"""
    workbook = load_workbook(io.BytesIO(content))
    return {
        "cells": {
            (ws.title, cell.coordinate): cell.value
            for ws in workbook
            for row in ws.iter_rows()
            for cell in row
        },
        "merges": {(ws.title, str(rng)) for ws in workbook for rng in ws.merged_cells.ranges},
    }


class TestSavedReportExport:
    def test_json_payload_round_trips_to_equal_report(self) -> None:
        """报表数据经 JSON 序列化再交回来，还原出的结果与生成结果逐字段相等（含平衡表月份、签名）。"""
        report = _sample_report()
        assert report.balance_months == ("2026-11",)
        assert service.report_from_payload(_json_payload(report)) == report

    def test_signatures_round_trip_but_stay_out_of_the_workbook(self) -> None:
        """签的人随报表数据原样带回；导出件的签名列仍留空供手签。"""
        report = service.report_from_payload(_json_payload(_sample_report()))
        bought = report.balance_groups[1]
        assert bought.keeper_sign == Signoff(("张三", "李四"))
        assert bought.lines[0].user_sign == Signoff(("王五",))
        ws = load_workbook(io.BytesIO(export_report_workbook(report, ("balance",))))["平衡表"]
        # 第 6 行是本月购买的那批：F 仓管员签名、L 使用人签名、M 领料员签名
        assert [ws.cell(6, col).value for col in (6, 12, 13)] == [None, None, None]

    def test_payload_saved_before_signatures_existed_still_exports(self) -> None:
        """签名功能上线前保存在浏览器里的报表没有签名字段：仍能导出，签名按未签处理。"""
        payload = PrecursorReportResponse.model_validate(_sample_report()).model_dump(mode="json")
        for group in payload["balance_groups"]:
            group.pop("keeper_sign")
            for line in group["lines"]:
                line.pop("user_sign")
                line.pop("picker_sign")
        restored = PrecursorReportResponse.model_validate(payload)
        report = service.report_from_payload(restored)
        assert all(group.keeper_sign == Signoff() for group in report.balance_groups)
        assert all(line.user_sign == Signoff() for group in report.balance_groups for line in group.lines)
        content, _ = service.export_saved_report(restored, ("balance",))
        assert content[:2] == b"PK"

    def test_signer_added_to_the_payload_comes_back(self) -> None:
        """前端交回的数据里补选了签的人：照常带回（页面上显示名字）。"""
        payload = PrecursorReportResponse.model_validate(_sample_report())
        payload.balance_groups[1].lines[0].picker_sign = PrecursorSignoff(names=["赵六"])
        line = service.report_from_payload(payload).balance_groups[1].lines[0]
        assert line.picker_sign == Signoff(("赵六",))

    def test_payload_saved_before_balance_came_from_feishu_still_exports(self) -> None:
        """平衡表改读飞书之前保存在浏览器里的报表没有 month / balance_months：仍能导出。"""
        payload = PrecursorReportResponse.model_validate(_sample_report()).model_dump(mode="json")
        for group in payload["balance_groups"]:
            group.pop("month")
        payload.pop("balance_months")
        report = service.report_from_payload(PrecursorReportResponse.model_validate(payload))
        assert report.balance_months == ()
        assert [group.month for group in report.balance_groups] == ["", ""]
        assert report.balance_groups[1].closing == "8.8"

    def test_saved_export_matches_live_export(self) -> None:
        """按已保存数据导出的工作簿与实时生成后导出的逐格一致：页面上看到的 = 导出件。"""
        report = _sample_report()
        content, filename = service.export_saved_report(_json_payload(report), ())
        assert filename == "易制毒三表-2026-11.xlsx"
        assert _workbook_content(content) == _workbook_content(export_report_workbook(report, ()))

    def test_saved_export_does_not_read_feishu(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """按已保存数据导出不读飞书：读取器换成一调用就报错的替身也能导出。"""
        class _ExplodingReader:
            def __init__(self, **kwargs: Any) -> None:
                pass

            async def fetch_records(self, coordinates: Any) -> None:
                raise AssertionError("按已保存数据导出不应读飞书")

        monkeypatch.setattr(service, "PrecursorFeishuReader", _ExplodingReader)
        content, _ = service.export_saved_report(_json_payload(_sample_report()), ())
        assert content[:2] == b"PK"

    def test_bad_quantity_in_payload_is_rejected(self) -> None:
        """前端交回的数量不是数字时拒绝：不生成坏文件，也不是 500 级异常。"""
        payload = PrecursorReportResponse.model_validate(_sample_report()).model_dump(mode="json")
        payload["balance_groups"][0]["closing"] = "很多"
        with pytest.raises(PrecursorPayloadError, match="数量"):
            service.report_from_payload(PrecursorReportResponse.model_validate(payload))

    def test_bad_date_in_payload_is_rejected(self) -> None:
        """前端交回的日期文本不合法时同样拒绝。"""
        payload = PrecursorReportResponse.model_validate(_sample_report()).model_dump(mode="json")
        payload["inbound_rows"][0]["date"] = "11月19日"
        with pytest.raises(PrecursorPayloadError, match="日期"):
            service.report_from_payload(PrecursorReportResponse.model_validate(payload))

    def test_text_starting_with_equals_is_written_as_text(self) -> None:
        """以 = 开头的文本按文本写入而不是公式（数据来自前端，防公式注入）。"""
        payload = PrecursorReportResponse.model_validate(_sample_report()).model_dump(mode="json")
        payload["inbound_rows"][0]["supplier"] = "=HYPERLINK(\"http://evil\")"
        content, _ = service.export_saved_report(
            PrecursorReportResponse.model_validate(payload), ("inbound",)
        )
        cell = load_workbook(io.BytesIO(content))["入库表"]["G4"]
        assert cell.value == '=HYPERLINK("http://evil")' and cell.data_type == "s"


class TestSavedExportOutboundRowOrder:
    def test_saved_export_follows_the_outbound_row_order(self) -> None:
        """浏览器里存的是按旧行序（同一物品内按日期排）保存的报表：导出时出库表仍按现行规则排——
        同一物品内相同领料部门排在一起。"""
        report = build_report(
            [],
            [
                _movement("outbound", "G35260510008946", "B1106", "30", date(2026, 11, 6), "提炼工程二部"),
                _movement("outbound", "G35260510008946", "B1103", "6.835", date(2026, 11, 3), "提炼工程五部"),
                _movement("outbound", "G35260510008946", "B1128", "22.115", date(2026, 11, 28), "提炼工程二部"),
            ],
            date(2026, 11, 1),
            date(2026, 11, 30),
            frozenset({"丙酮"}),
        )
        payload = PrecursorReportResponse.model_validate(report)
        payload.outbound_rows.sort(key=lambda row: row.date)  # 旧行序：段内按日期
        assert [row.dept for row in payload.outbound_rows] == ["提炼工程五部", "提炼工程二部", "提炼工程二部"]
        content, _ = service.export_saved_report(payload, ("outbound",))
        ws = load_workbook(io.BytesIO(content))["出库表"]
        # 明细从第 4 行起，取领料部门
        assert [row[6] for row in ws.iter_rows(min_row=4, values_only=True)] == [
            "提炼工程二部", "提炼工程二部", "提炼工程五部",
        ]
