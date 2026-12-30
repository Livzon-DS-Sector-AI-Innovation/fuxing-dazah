"""QA COA 按检验方法录入结果：检验员给「批号 + 检验方法 SOP 号」和一批结果，
系统定位到该批次所有登记记录里挂这个方法的格。

业务前提（本文件的断言都从这里来）：
- 检验员不知道结果进哪份 COA，接单员先按批号把要出的模板各登记一条（结果留空）；
- 一个检验方法测出的值对所有含该项目的 COA 都一样 → 填一次，写进全部含该项目的记录；
- 跨模板同 code 的项目合并成一行；项目绑了别的检验方法的记录不写；
- 只改命中的格，记录里已有的其它结果不能丢（update 的 values 是全量替换语义）；
- 载荷里有定位不到的项目就整单拒收，一个格都不写；
- 检验方法可不给（移动端列出整批）：此时就是该批次全部项目，每行带出挂的检验方法编号。

沿用 test_coa_api 的 harness（整条用例共用一个最终回滚的会话）；批号带随机前缀，
避免共享开发库里已有数据干扰断言。
"""

from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import patch
from uuid import uuid4

import pytest
from httpx import AsyncClient, Response
from sqlalchemy import delete, select

from app.modules.qa.models import (
    CoaProduct,
    CoaReport,
    CoaReportValue,
    CoaStandard,
    CoaStandardItem,
)
from app.modules.qa.schemas.coa import CoaMethodValuesIn
from app.modules.qa.service.coa import method_entry
from app.platform.audit.models import AuditLog
from tests.conftest import _test_session_factory
from tests.modules.qa.test_coa_api import (
    ISSUE,
    MANAGE,
    READ,
    _client,
    _mk_product,
    _mk_report,
    _mk_standard,
    _uniq,
)

pytestmark = pytest.mark.anyio

ALL_PERMS = MANAGE | ISSUE
ITEMS_URL = "/api/v1/qa/coa/reports/method-items"
VALUES_URL = "/api/v1/qa/coa/reports/method-values"
HPLC = "SOP.03.5246"


def _item(standard: dict[str, Any], name: str) -> dict[str, Any]:
    return next(item for item in standard["items"] if item["name_cn"] == name)


def _tighter_items(water_max: float) -> list[dict[str, Any]]:
    """与默认项目相同，只是「水分」的标准更严——同一项目在不同客户模板里限度不同。"""
    return [
        {
            "name_cn": "pH",
            "value_type": "number",
            "spec_text": "2.5～4.5",
            "spec_min": 2.5,
            "spec_max": 4.5,
        },
        {
            "name_cn": "水分",
            "name_en": "Water",
            "value_type": "number",
            "spec_text": f"≤{water_max}%",
            "spec_max": water_max,
        },
        {
            "name_cn": "炽灼残渣",
            "value_type": "number",
            "spec_text": "≤1.0%",
            "spec_max": 1.0,
        },
    ]


async def _bind_methods(
    ac: AsyncClient, standard: dict[str, Any], **codes_by_name: str
) -> None:
    """给标准项目保存检验方法 SOP 号（「项目名 → 编号」）；没点名的项目不动。"""
    resp = await ac.put(
        f"/api/v1/qa/coa/standards/{standard['id']}/spec-methods",
        json={
            "items": [
                {"item_id": _item(standard, name)["id"], "method_codes": [code]}
                for name, code in codes_by_name.items()
            ]
        },
    )
    assert resp.status_code == 200, resp.text


async def _items(ac: AsyncClient, batch: str, method: str) -> dict[str, Any]:
    """按批号 + 检验方法取要填的项目；状态码不是 200 时把响应带进断言信息。"""
    resp = await ac.get(ITEMS_URL, params={"q": batch, "method": method})
    assert resp.status_code == 200, resp.text
    payload: dict[str, Any] = resp.json()["data"]
    return payload


async def _post(
    ac: AsyncClient, batch: str, method: str, values: list[dict[str, Any]]
) -> Response:
    """提交一批结果（返回原始响应，拒收用例要看状态码）。"""
    return await ac.post(
        VALUES_URL, json={"batch_no": batch, "method": method, "values": values}
    )


async def _submit(
    ac: AsyncClient, batch: str, method: str, values: list[dict[str, Any]]
) -> dict[str, Any]:
    """提交一批结果并要求成功，返回 data。"""
    resp = await _post(ac, batch, method, values)
    assert resp.status_code == 200, resp.text
    payload: dict[str, Any] = resp.json()["data"]
    return payload


async def _value_of(
    ac: AsyncClient, standard: dict[str, Any], report: dict[str, Any], name: str
) -> dict[str, Any] | None:
    """这条登记里某个项目当前登记的值（没登记返回 None）。"""
    resp = await ac.get(f"/api/v1/qa/coa/reports/{report['id']}")
    assert resp.status_code == 200, resp.text
    values = resp.json()["data"]["values"]
    item_id = _item(standard, name)["id"]
    return next((value for value in values if value["item_id"] == item_id), None)


async def _edit_logs(ac: AsyncClient, report: dict[str, Any]) -> list[dict[str, Any]]:
    """这条登记历史里的编辑记录。"""
    resp = await ac.get(f"/api/v1/qa/coa/reports/{report['id']}/logs")
    assert resp.status_code == 200, resp.text
    return [log for log in resp.json()["data"] if log["action"] == "report_updated"]


class TestMethodItems:
    async def test_rows_merge_same_item_across_templates(self) -> None:
        """跨模板的同名项目合并成一行，只列出挂了这个检验方法的记录。

        检验员只给批号和 SOP 号：同批登记在两份模板下、项目都绑 5246 的，合成一行只填
        一次；第三份模板没绑这个方法，既不出行也不在「会写进哪些记录」里。各模板的
        标准要求不同时并列给出，上下限取最严的一条。
        """
        async with _client(ALL_PERMS) as (ac, _):
            product = await _mk_product(ac)
            first = await _mk_standard(ac, product["id"])
            second = await _mk_standard(
                ac, product["id"], name=_uniq("第二模板 "), items=_tighter_items(3.0)
            )
            unbound = await _mk_standard(ac, product["id"], name=_uniq("未绑方法 "))
            batch = _uniq("MTH")
            await _mk_report(ac, product["id"], first, batch_no=batch, values=[])
            await _mk_report(ac, product["id"], second, batch_no=batch, values=[])
            await _mk_report(ac, product["id"], unbound, batch_no=batch, values=[])
            await _bind_methods(ac, first, 水分=HPLC, 炽灼残渣="SOP.03.5218")
            await _bind_methods(ac, second, 水分=HPLC)

            data = await _items(ac, batch, "5246")

            assert [row["name_cn"] for row in data["rows"]] == ["水分"]
            row = data["rows"][0]
            assert row["code"] == _item(first, "水分")["code"]
            # 两份模板的标准要求并列；越界提醒按最严的一条判
            assert set(row["spec_texts"]) == {"≤5.0%", "≤3.0%"}
            assert row["spec_max"] == 3.0
            assert row["current"] is None
            assert {report["standard"]["code"] for report in data["reports"]} == {
                first["code"],
                second["code"],
            }

    async def test_bare_number_and_full_code_match_the_same_rows(self) -> None:
        """输入 5246 与输入 SOP.03.5246（大小写不论）定位到同一批项目。

        检验员手头可能只记得 4 位号，也可能照抄完整的 SOP 编号，两种写法都要认。
        """
        async with _client(ALL_PERMS) as (ac, _):
            product = await _mk_product(ac)
            standard = await _mk_standard(ac, product["id"])
            batch = _uniq("MTH")
            await _mk_report(ac, product["id"], standard, batch_no=batch, values=[])
            await _bind_methods(ac, standard, 水分=HPLC)

            codes = [
                [row["code"] for row in (await _items(ac, batch, typed))["rows"]]
                for typed in ("5246", "SOP.03.5246", "sop.03.5246")
            ]

            assert codes[0] == [_item(standard, "水分")["code"]]
            assert codes[0] == codes[1] == codes[2]

    async def test_existing_value_is_prefilled(self) -> None:
        """这一格已经有值时带出来：检验员重填时看得见现在登记的是什么。

        同批各模板应是同一个数，取第一条非空值回填。
        """
        async with _client(ALL_PERMS) as (ac, _):
            product = await _mk_product(ac)
            standard = await _mk_standard(ac, product["id"])
            batch = _uniq("MTH")
            await _mk_report(
                ac,
                product["id"],
                standard,
                batch_no=batch,
                values=[{"item_id": _item(standard, "水分")["id"], "value_num": 2.3}],
            )
            await _bind_methods(ac, standard, 水分=HPLC)

            data = await _items(ac, batch, "5246")

            current = data["rows"][0]["current"]
            assert current is not None and current["value_num"] == 2.3

    async def test_no_method_lists_every_item_with_method_codes(self) -> None:
        """不给检验方法时列出该批次的全部项目，每行带出各模板挂的检验方法编号。

        检验员在手机上只给批号：没绑方法的「pH」、绑了 5246 的「水分」、在两份模板里
        绑了不同方法的「炽灼残渣」都要列出来；行的编号是各模板的并集，前端按它分组。
        """
        async with _client(ALL_PERMS) as (ac, _):
            product = await _mk_product(ac)
            first = await _mk_standard(ac, product["id"])
            second = await _mk_standard(ac, product["id"], name=_uniq("第二模板 "))
            batch = _uniq("MTH")
            await _mk_report(ac, product["id"], first, batch_no=batch, values=[])
            await _mk_report(ac, product["id"], second, batch_no=batch, values=[])
            await _bind_methods(ac, first, 水分=HPLC, 炽灼残渣="SOP.03.5218")
            await _bind_methods(ac, second, 水分=HPLC, 炽灼残渣="SOP.03.5270")

            resp = await ac.get(ITEMS_URL, params={"q": batch})
            assert resp.status_code == 200, resp.text
            data: dict[str, Any] = resp.json()["data"]

            assert data["method"] is None
            rows = {row["name_cn"]: row for row in data["rows"]}
            assert set(rows) == {"pH", "水分", "炽灼残渣"}
            assert rows["pH"]["method_codes"] == []
            assert rows["水分"]["method_codes"] == [HPLC]
            # 同一项目在不同模板里挂的方法不同：并集都给出，归哪一组由前端定
            assert set(rows["炽灼残渣"]["method_codes"]) == {
                "SOP.03.5218",
                "SOP.03.5270",
            }
            assert {report["standard"]["code"] for report in data["reports"]} == {
                first["code"],
                second["code"],
            }

    async def test_blank_method_is_treated_as_absent(self) -> None:
        """检验方法传空串与不传一样：前端把清空的输入框原样发过来也不该报错。"""
        async with _client(ALL_PERMS) as (ac, _):
            product = await _mk_product(ac)
            standard = await _mk_standard(ac, product["id"])
            batch = _uniq("MTH")
            report = await _mk_report(
                ac, product["id"], standard, batch_no=batch, values=[]
            )
            await _bind_methods(ac, standard, 水分=HPLC)

            omitted = await ac.get(ITEMS_URL, params={"q": batch})
            blank = await ac.get(ITEMS_URL, params={"q": batch, "method": ""})
            assert blank.status_code == 200, blank.text
            assert [row["code"] for row in blank.json()["data"]["rows"]] == [
                row["code"] for row in omitted.json()["data"]["rows"]
            ]
            resp = await ac.post(
                VALUES_URL,
                json={
                    "batch_no": batch,
                    "method": "",
                    "values": [
                        {"code": _item(standard, "水分")["code"], "value_num": 2.3}
                    ],
                },
            )
            assert resp.status_code == 200, resp.text
            water = await _value_of(ac, standard, report, "水分")
            assert water is not None and water["value_num"] == 2.3


class TestSubmitMethodValues:
    async def test_submit_writes_every_record_and_keeps_untouched_values(self) -> None:
        """提交后所有含该项目的记录都写入，且记录里无关的已有值不丢。

        这是这次功能最容易出错的地方：update 的 values 是全量替换语义，只改「水分」
        时如果不同时带回「pH」，pH 的登记值会被悄悄清空。
        """
        async with _client(ALL_PERMS) as (ac, _):
            product = await _mk_product(ac)
            first = await _mk_standard(ac, product["id"])
            second = await _mk_standard(ac, product["id"], name=_uniq("第二模板 "))
            batch = _uniq("MTH")
            first_report = await _mk_report(
                ac,
                product["id"],
                first,
                batch_no=batch,
                values=[
                    {
                        "item_id": _item(first, "pH")["id"],
                        "value_num": 3.1,
                        "value_text": "3.1",
                    }
                ],
            )
            second_report = await _mk_report(
                ac, product["id"], second, batch_no=batch, values=[]
            )
            await _bind_methods(ac, first, 水分=HPLC)
            await _bind_methods(ac, second, 水分=HPLC)

            data = await _submit(
                ac,
                batch,
                "5246",
                [{"code": _item(first, "水分")["code"], "value_num": 2.3}],
            )

            assert (data["reports"], data["cells"]) == (2, 2)
            ph = await _value_of(ac, first, first_report, "pH")
            assert ph is not None and ph["value_num"] == 3.1
            for standard, report in ((first, first_report), (second, second_report)):
                water = await _value_of(ac, standard, report, "水分")
                assert water is not None and water["value_num"] == 2.3

    async def test_submit_without_method_writes_every_matching_record(self) -> None:
        """不给检验方法提交：项目写进该批次所有含它的记录，记录里无关的已有值不丢。

        手机上一次列出整批、分几次保存，每次只带改过的项目。不给方法时同名项目
        不再按方法挑记录——一个项目测的是这批货的事实，两边都写。
        """
        async with _client(ALL_PERMS) as (ac, _):
            product = await _mk_product(ac)
            first = await _mk_standard(ac, product["id"])
            second = await _mk_standard(ac, product["id"], name=_uniq("第二模板 "))
            batch = _uniq("MTH")
            first_report = await _mk_report(
                ac,
                product["id"],
                first,
                batch_no=batch,
                values=[{"item_id": _item(first, "pH")["id"], "value_num": 3.1}],
            )
            second_report = await _mk_report(
                ac, product["id"], second, batch_no=batch, values=[]
            )
            await _bind_methods(ac, first, 水分=HPLC)
            await _bind_methods(ac, second, 水分="SOP.03.5270")

            resp = await ac.post(
                VALUES_URL,
                json={
                    "batch_no": batch,
                    "values": [
                        {"code": _item(first, "水分")["code"], "value_num": 2.3},
                        {"code": _item(first, "pH")["code"], "value_num": 3.2},
                    ],
                },
            )
            assert resp.status_code == 200, resp.text
            data: dict[str, Any] = resp.json()["data"]

            assert (data["method"], data["reports"], data["cells"]) == (None, 2, 4)
            for standard, report in ((first, first_report), (second, second_report)):
                water = await _value_of(ac, standard, report, "水分")
                assert water is not None and water["value_num"] == 2.3
            ph = await _value_of(ac, first, first_report, "pH")
            assert ph is not None and ph["value_num"] == 3.2

    async def test_submit_skips_record_whose_item_is_bound_to_another_method(
        self,
    ) -> None:
        """同名项目在另一份模板里绑的是别的检验方法：那条记录不写。

        同一个「水分」在不同市场可能按不同的 SOP 检验，测出来的数不一定一样——
        只写挂了这个方法的格，别的记录留给人按它自己的方法填。
        """
        async with _client(ALL_PERMS) as (ac, _):
            product = await _mk_product(ac)
            ours = await _mk_standard(ac, product["id"])
            theirs = await _mk_standard(ac, product["id"], name=_uniq("另一市场 "))
            batch = _uniq("MTH")
            ours_report = await _mk_report(
                ac, product["id"], ours, batch_no=batch, values=[]
            )
            theirs_report = await _mk_report(
                ac, product["id"], theirs, batch_no=batch, values=[]
            )
            await _bind_methods(ac, ours, 水分=HPLC)
            await _bind_methods(ac, theirs, 水分="SOP.03.5270")

            data = await _submit(
                ac,
                batch,
                "5246",
                [{"code": _item(ours, "水分")["code"], "value_num": 2.3}],
            )

            assert data["reports"] == 1
            water = await _value_of(ac, ours, ours_report, "水分")
            assert water is not None and water["value_num"] == 2.3
            assert await _value_of(ac, theirs, theirs_report, "水分") is None

    async def test_resubmit_overwrites_and_leaves_an_edit_record(self) -> None:
        """重复提交就是更正：新值覆盖各记录里的旧值，每条记录的历史里多一条编辑记录。

        检验员填错了要能自己改，不必找人；改过什么留在记录的历史里。文字型结果
        （只给 value_text）同样能提交。
        """
        async with _client(ALL_PERMS) as (ac, _):
            product = await _mk_product(ac)
            standard = await _mk_standard(ac, product["id"])
            batch = _uniq("MTH")
            report = await _mk_report(
                ac, product["id"], standard, batch_no=batch, values=[]
            )
            await _bind_methods(ac, standard, 水分=HPLC)
            code = _item(standard, "水分")["code"]

            await _submit(ac, batch, "5246", [{"code": code, "value_num": 2.3}])
            await _submit(ac, batch, "5246", [{"code": code, "value_text": "4.8%"}])

            water = await _value_of(ac, standard, report, "水分")
            assert water is not None
            assert (water["value_num"], water["value_text"]) == (None, "4.8%")
            assert len(await _edit_logs(ac, report)) == 2

    async def test_write_requires_issue_permission(self) -> None:
        """只读权限能看要填的项目，但不能提交——写接口沿用出具登记的写权限码。"""
        async with _client(ALL_PERMS) as (ac, _):
            product = await _mk_product(ac)
            standard = await _mk_standard(ac, product["id"])
            batch = _uniq("MTH")
            report = await _mk_report(
                ac, product["id"], standard, batch_no=batch, values=[]
            )
            await _bind_methods(ac, standard, 水分=HPLC)

            async def _read_only(user_id: str, db: object) -> set[str]:
                return set(READ)

            with patch(
                "app.platform.permission.deps.get_user_permissions", new=_read_only
            ):
                assert (
                    await ac.get(ITEMS_URL, params={"q": batch, "method": "5246"})
                ).status_code == 200
                resp = await _post(
                    ac,
                    batch,
                    "5246",
                    [{"code": _item(standard, "水分")["code"], "value_num": 2.3}],
                )
            assert resp.status_code == 403
            assert await _value_of(ac, standard, report, "水分") is None


class TestSubmitRejected:
    async def test_bad_payload_rejects_the_whole_submission(self) -> None:
        """载荷里有一项不合格就整单拒收，一个格都不写。

        定位以服务端为准：前端传来的项目不在「批号 + 检验方法」的范围内（过期、
        填错模板）、结果值为空、同一项目出现两次，都不能出现一半写进去一半没写的情况。
        """
        async with _client(ALL_PERMS) as (ac, _):
            product = await _mk_product(ac)
            standard = await _mk_standard(ac, product["id"])
            batch = _uniq("MTH")
            report = await _mk_report(
                ac, product["id"], standard, batch_no=batch, values=[]
            )
            await _bind_methods(ac, standard, 水分=HPLC, 炽灼残渣=HPLC)
            water = {"code": _item(standard, "水分")["code"], "value_num": 2.3}
            bad_payloads = {
                "定位不到的项目": [
                    water,
                    {"code": "not-a-row-of-this-method", "value_num": 1.0},
                ],
                "空的结果值": [water, {"code": _item(standard, "炽灼残渣")["code"]}],
                "重复的项目": [water, {**water, "value_num": 4.0}],
            }

            for label, values in bad_payloads.items():
                resp = await _post(ac, batch, "5246", values)
                assert resp.status_code == 422, f"{label}: {resp.text[:200]}"
                assert await _value_of(ac, standard, report, "水分") is None, label

    async def test_submit_without_method_rejects_code_outside_the_batch(
        self,
    ) -> None:
        """不给方法时载荷里有不属于该批次的项目：整单拒收，提示里不再提「检验方法」。"""
        async with _client(ALL_PERMS) as (ac, _):
            product = await _mk_product(ac)
            standard = await _mk_standard(ac, product["id"])
            batch = _uniq("MTH")
            report = await _mk_report(
                ac, product["id"], standard, batch_no=batch, values=[]
            )
            await _bind_methods(ac, standard, 水分=HPLC)

            resp = await ac.post(
                VALUES_URL,
                json={
                    "batch_no": batch,
                    "values": [
                        {"code": _item(standard, "水分")["code"], "value_num": 2.3},
                        {"code": "not-a-row-of-this-batch", "value_num": 1.0},
                    ],
                },
            )

            assert resp.status_code == 422, resp.text
            assert "检验方法" not in resp.json()["message"]
            assert await _value_of(ac, standard, report, "水分") is None

    async def test_batch_without_records_is_rejected(self) -> None:
        """批号还没登记记录时不收：顺序是接单员先登记，检验员后录入。"""
        async with _client(ALL_PERMS) as (ac, _):
            batch = _uniq("MTH")

            resp = await ac.get(ITEMS_URL, params={"q": batch, "method": "5246"})
            assert resp.status_code == 404
            resp = await _post(ac, batch, "5246", [{"code": "any", "value_num": 1.0}])
            assert resp.status_code == 404

    async def test_batch_registered_under_two_products_is_rejected(self) -> None:
        """同一批号登记在两个产品下时拒收：结果不能写进另一个品种的记录。

        多半是登记时选错了产品又没作废。同名项目在两个品种下会合并成一行，不拦的话
        一次提交就把这个品种的结果写进了那个品种的 COA。
        """
        async with _client(ALL_PERMS) as (ac, _):
            batch = _uniq("MTH")
            for _ in range(2):
                product = await _mk_product(ac)
                standard = await _mk_standard(ac, product["id"])
                report = await _mk_report(
                    ac, product["id"], standard, batch_no=batch, values=[]
                )
                await _bind_methods(ac, standard, 水分=HPLC)

            resp = await ac.get(ITEMS_URL, params={"q": batch, "method": "5246"})
            assert resp.status_code == 422
            resp = await _post(
                ac,
                batch,
                "5246",
                [{"code": _item(standard, "水分")["code"], "value_num": 2.3}],
            )
            assert resp.status_code == 422
            assert await _value_of(ac, standard, report, "水分") is None

    async def test_method_without_digits_is_rejected(self) -> None:
        """检验方法里没有数字时不能当成「全部项目」：查询和提交都应拒收。"""
        async with _client(ALL_PERMS) as (ac, _):
            product = await _mk_product(ac)
            standard = await _mk_standard(ac, product["id"])
            batch = _uniq("MTH")
            report = await _mk_report(
                ac, product["id"], standard, batch_no=batch, values=[]
            )
            await _bind_methods(ac, standard, 水分=HPLC)

            resp = await ac.get(ITEMS_URL, params={"q": batch, "method": "SOP"})
            assert resp.status_code == 422
            resp = await _post(
                ac,
                batch,
                "SOP",
                [{"code": _item(standard, "水分")["code"], "value_num": 2.3}],
            )
            assert resp.status_code == 422
            assert await _value_of(ac, standard, report, "水分") is None


class TestConcurrentMethodSubmit:
    async def test_concurrent_methods_keep_each_others_values(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """不同检验方法并发写同一条记录时，不能把对方刚填的结果覆盖回旧值。"""
        product_id = uuid4()
        standard_id = uuid4()
        report_id = uuid4()
        water_id = uuid4()
        ph_id = uuid4()
        batch = _uniq("MTH")
        try:
            async with _test_session_factory() as setup:
                setup.add(
                    CoaProduct(
                        id=product_id,
                        code=_uniq("CONC"),
                        name=f"并发方法 {batch}",
                    )
                )
                setup.add(
                    CoaStandard(
                        id=standard_id,
                        product_id=product_id,
                        code=_uniq("32"),
                        name="并发方法标准",
                    )
                )
                await setup.flush()
                setup.add_all(
                    [
                        CoaStandardItem(
                            id=water_id,
                            standard_id=standard_id,
                            code="water",
                            name_cn="水分",
                            value_type="number",
                            method_codes=[HPLC],
                        ),
                        CoaStandardItem(
                            id=ph_id,
                            standard_id=standard_id,
                            code="ph",
                            name_cn="pH",
                            value_type="number",
                            method_codes=["SOP.03.5270"],
                        ),
                        CoaReport(
                            id=report_id,
                            product_id=product_id,
                            standard_id=standard_id,
                            batch_no=batch,
                        ),
                    ]
                )
                await setup.flush()
                setup.add_all(
                    [
                        CoaReportValue(
                            report_id=report_id,
                            item_id=water_id,
                            value_num=2.3,
                            value_text="2.3",
                        ),
                        CoaReportValue(
                            report_id=report_id,
                            item_id=ph_id,
                            value_num=2.85,
                            value_text="2.85",
                        ),
                    ]
                )
                await setup.commit()

            first_read = asyncio.Event()
            original_read = method_entry.repo.list_values_of_reports
            reads = 0

            async def slow_first_read(db: Any, report_ids: list[Any]) -> Any:
                nonlocal reads
                rows = await original_read(db, report_ids)
                reads += 1
                if reads == 1:
                    first_read.set()
                    await asyncio.sleep(0.5)
                return rows

            monkeypatch.setattr(
                method_entry.repo, "list_values_of_reports", slow_first_read
            )

            async def submit(method: str, code: str, value: float) -> None:
                async with _test_session_factory() as db:
                    await method_entry.submit_method_values(
                        db,
                        CoaMethodValuesIn(
                            batch_no=batch,
                            method=method,
                            values=[{"code": code, "value_num": value}],
                        ),
                        None,
                    )
                    await db.commit()

            first = asyncio.create_task(submit(HPLC, "water", 6.6))
            await asyncio.wait_for(first_read.wait(), timeout=5)
            second = asyncio.create_task(submit("SOP.03.5270", "ph", 4.4))
            await asyncio.wait_for(asyncio.gather(first, second), timeout=10)

            async with _test_session_factory() as check:
                rows = (await check.execute(
                    select(CoaReportValue).where(
                        CoaReportValue.report_id == report_id
                    )
                )).scalars().all()
            got = {row.item_id: row.value_num for row in rows}
            assert got == {water_id: 6.6, ph_id: 4.4}
        finally:
            async with _test_session_factory() as cleanup:
                await cleanup.execute(
                    delete(AuditLog).where(AuditLog.resource_id == report_id)
                )
                await cleanup.execute(
                    delete(CoaReportValue).where(
                        CoaReportValue.report_id == report_id
                    )
                )
                await cleanup.execute(delete(CoaReport).where(CoaReport.id == report_id))
                await cleanup.execute(
                    delete(CoaStandardItem).where(
                        CoaStandardItem.standard_id == standard_id
                    )
                )
                await cleanup.execute(
                    delete(CoaStandard).where(CoaStandard.id == standard_id)
                )
                await cleanup.execute(
                    delete(CoaProduct).where(CoaProduct.id == product_id)
                )
                await cleanup.commit()
