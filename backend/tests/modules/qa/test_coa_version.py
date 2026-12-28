"""COA「更新版本」：导入新 docx 建成新标准接替旧标准，旧版本未出报的登记迁入。

沿用 test_coa_api 的 harness（整条用例共用一个最终回滚的会话）。旧版本的项目叫
pH / 水分 / 炽灼残渣，新版本叫 pH / 水分 / 硫酸灰分 / 溶液澄清度：炽灼残渣新版
没有（旧版的值确认后丢弃），后两项新版才有（迁入后留空或填默认值）。
"""

from __future__ import annotations

import asyncio
from contextlib import suppress
from typing import Any
from uuid import UUID, uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.qa.models import CoaProduct, CoaRenderRecord, CoaReport, CoaStandard
from app.modules.qa.schemas.coa import CoaMigrateReportsIn
from app.modules.qa.service.coa import render_report_docx
from app.modules.qa.service.coa.copy import migrate_predecessor_reports
from tests.conftest import _test_session_factory
from tests.modules.qa.test_coa_api import (
    ISSUE,
    MANAGE,
    READ,
    _client,
    _mk_product,
    _mk_product_with_batch_fields,
    _mk_report,
    _mk_standard,
    _uniq,
)

pytestmark = pytest.mark.anyio

ISSUE_AND_MANAGE = MANAGE | ISSUE

_NO_ONE = "00000000-0000-0000-0000-000000000000"


def _item(standard: dict[str, Any], name_cn: str) -> dict[str, Any]:
    return next(i for i in standard["items"] if i["name_cn"] == name_cn)


async def _mk_old_version(ac: AsyncClient, product_id: str) -> dict[str, Any]:
    return await _mk_standard(
        ac,
        product_id,
        items=[
            {"name_cn": "pH", "value_type": "number", "spec_text": "2.5～4.5"},
            {"name_cn": "水分", "value_type": "number", "spec_text": "≤5.0%"},
            {"name_cn": "炽灼残渣", "value_type": "number", "spec_text": "≤1.0%"},
        ],
    )


async def _mk_new_version(
    ac: AsyncClient, product_id: str, old_id: str | None = None, **overrides: Any
) -> dict[str, Any]:
    return await _mk_standard(
        ac,
        product_id,
        code=_uniq("33"),
        name=_uniq("新版客户标准 "),
        supersede_standard_id=old_id,
        items=[
            {"name_cn": "pH", "value_type": "number", "spec_text": "2.5～4.5"},
            {"name_cn": "水分", "value_type": "number", "spec_text": "≤5.0%"},
            {"name_cn": "硫酸灰分", "value_type": "number", "spec_text": "≤1.0%"},
            {
                "name_cn": "溶液澄清度",
                "value_type": "text",
                "default_value": "符合规定",
            },
        ],
        **overrides,
    )


async def _mk_product_and_old_version(
    ac: AsyncClient,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """产品带两个批次字段（一个镜像生产日期固定列，一个纯自定义），旧版本一套项目。

    新版本要等旧版本下的登记建好之后再建（建新版本会把旧版本停用，停用后登不进
    新记录）——各用例自己调 _mk_new_version。
    """
    product = await _mk_product_with_batch_fields(
        ac,
        [
            {"key": "manufacturing_date", "label_cn": "生产日期", "field_type": "date"},
            {"key": "appearance", "label_cn": "性状", "field_type": "text"},
        ],
    )
    old = await _mk_old_version(ac, product["id"])
    return product, old


def _mapping(old: dict[str, Any], new: dict[str, Any]) -> dict[str, Any]:
    """人工确认过的字段对应：pH、水分与两个批次字段同名对上，炽灼残渣新版没有。"""
    return {
        "item_sources": {
            _item(new, "pH")["id"]: _item(old, "pH")["id"],
            _item(new, "水分")["id"]: _item(old, "水分")["id"],
        },
        "batch_sources": {
            "manufacturing_date": "manufacturing_date",
            "appearance": "appearance",
        },
    }


async def _migrate(ac: AsyncClient, new: dict[str, Any], payload: dict[str, Any]):
    return await ac.post(
        f"/api/v1/qa/coa/standards/{new['id']}/migrate-reports", json=payload
    )


async def _rows(
    ac: AsyncClient, product: dict[str, Any], standard: dict[str, Any]
) -> list[dict[str, Any]]:
    """这个标准名下的登记（出具页矩阵行，带 value_map / batch_info / issued_count）。"""
    resp = await ac.get(
        "/api/v1/qa/coa/reports/matrix",
        params={"product_id": product["id"], "standard_id": standard["id"]},
    )
    assert resp.status_code == 200, resp.text[:200]
    return list(resp.json()["data"]["rows"])


async def _seed_render(
    session: AsyncSession,
    product: dict[str, Any],
    standard: dict[str, Any],
    report: dict[str, Any],
) -> None:
    """给登记补一条生成留档 = 这份 COA 已经出过报（文件不存在不影响，迁入只数条数）。"""
    session.add(
        CoaRenderRecord(
            report_id=UUID(report["id"]),
            product_id=UUID(product["id"]),
            standard_id=UUID(standard["id"]),
            standard_code=standard["code"],
            batch_no=report["batch_no"],
            filename="coa.docx",
            file_key="tests/none",
            file_sha256="0" * 64,
            values_snapshot={},
        )
    )
    await session.flush()


async def _standard(ac: AsyncClient, standard_id: str) -> dict[str, Any]:
    resp = await ac.get(f"/api/v1/qa/coa/standards/{standard_id}")
    assert resp.status_code == 200, resp.text[:200]
    return resp.json()["data"]


class TestSupersede:
    """建新标准时带 supersede_standard_id：旧标准停用并记下被谁接替。"""

    async def test_new_version_deactivates_old_and_links_it(self):
        """新版本建成后旧版本立即停用、指向新版本；新版本本身启用，没有接替关系。"""
        async with _client(ISSUE_AND_MANAGE) as (ac, _):
            product = await _mk_product(ac)
            old = await _mk_old_version(ac, product["id"])
            new = await _mk_new_version(ac, product["id"], old["id"])

            old_after = await _standard(ac, old["id"])
            assert old_after["is_active"] is False
            assert old_after["superseded_by_id"] == new["id"]

            new_after = await _standard(ac, new["id"])
            assert new_after["is_active"] is True
            assert new_after["superseded_by_id"] is None

    async def test_supersede_requires_same_product(self):
        """只能更新同一产品下的标准：跨产品 400，新标准不落库，旧标准照旧启用。"""
        async with _client(ISSUE_AND_MANAGE) as (ac, _):
            product = await _mk_product(ac)
            other = await _mk_product(ac)
            old = await _mk_old_version(ac, product["id"])

            resp = await ac.post(
                "/api/v1/qa/coa/standards",
                json={
                    "product_id": other["id"],
                    "code": _uniq("33"),
                    "name": _uniq("新版客户标准 "),
                    "supersede_standard_id": old["id"],
                },
            )
            assert resp.status_code == 400, resp.text

            assert (await _standard(ac, old["id"]))["is_active"] is True
            resp = await ac.get(
                "/api/v1/qa/coa/standards", params={"product_id": other["id"]}
            )
            assert resp.json()["data"] == []

    async def test_supersede_requires_active_old(self):
        """旧标准已停用时不能再更新它的版本（409）：多半是被接过一次，要先启用。"""
        async with _client(ISSUE_AND_MANAGE) as (ac, _):
            product = await _mk_product(ac)
            old = await _mk_old_version(ac, product["id"])
            resp = await ac.patch(
                f"/api/v1/qa/coa/standards/{old['id']}", json={"is_active": False}
            )
            assert resp.status_code == 200, resp.text

            resp = await ac.post(
                "/api/v1/qa/coa/standards",
                json={
                    "product_id": product["id"],
                    "code": _uniq("33"),
                    "name": _uniq("新版客户标准 "),
                    "supersede_standard_id": old["id"],
                },
            )
            assert resp.status_code == 409, resp.text

    async def test_failed_create_leaves_old_standard_active(self):
        """新标准没建成（编号撞车 409）时旧标准照旧启用，不留下旧版停了、新版没有的局面。"""
        async with _client(ISSUE_AND_MANAGE) as (ac, _):
            product = await _mk_product(ac)
            old = await _mk_old_version(ac, product["id"])

            resp = await ac.post(
                "/api/v1/qa/coa/standards",
                json={
                    "product_id": product["id"],
                    "code": old["code"],
                    "name": _uniq("撞编号的新版 "),
                    "supersede_standard_id": old["id"],
                },
            )
            assert resp.status_code == 409, resp.text
            old_after = await _standard(ac, old["id"])
            assert old_after["is_active"] is True
            assert old_after["superseded_by_id"] is None


class TestMigrateReports:
    """迁入未出报登记：逐条走「复制到其它模板」，再把旧记录作废。"""

    async def test_unissued_reports_move_with_their_values(self):
        """未出报的登记迁到新版本：结果值、批次字段、流水号按对应关系落位；旧记录作废。"""
        async with _client(ISSUE_AND_MANAGE) as (ac, _):
            product, old = await _mk_product_and_old_version(ac)
            report = await _mk_report(
                ac,
                product["id"],
                old,
                batch_data={
                    "manufacturing_date": "2026-07-01",
                    "appearance": "白色粉末",
                },
            )
            new = await _mk_new_version(ac, product["id"], old["id"])

            resp = await _migrate(ac, new, _mapping(old, new))
            assert resp.status_code == 200, resp.text
            assert resp.json()["data"] == {"moved": [report["batch_no"]], "kept": []}

            rows = await _rows(ac, product, new)
            assert [r["batch_no"] for r in rows] == [report["batch_no"]]
            moved = rows[0]
            assert moved["standard_id"] == new["id"]
            assert moved["serial_no"] == report["serial_no"]
            assert moved["value_map"][_item(new, "pH")["id"]]["num"] == 2.85
            assert moved["value_map"][_item(new, "水分")["id"]]["num"] == 2.3
            assert moved["batch_info"]["manufacturing_date"] == "2026-07-01"
            assert moved["batch_info"]["appearance"] == "白色粉末"

            assert await _rows(ac, product, old) == []
            resp = await ac.get(f"/api/v1/qa/coa/reports/{report['id']}")
            assert resp.status_code == 404

    async def test_batch_field_whose_key_changed_between_versions_moves(self):
        """两版批次字段的键不一样（产品默认的 package、新模板导入出的 packaging，都是
        「包装规格」）：映射按「目标 → 来源」给，值要落到新版的键上；键没变的照旧带过来。"""
        async with _client(ISSUE_AND_MANAGE) as (ac, _):
            product = await _mk_product_with_batch_fields(
                ac,
                [
                    {"key": "package", "label_cn": "包装规格", "field_type": "text"},
                    {"key": "mfg_date", "label_cn": "生产日期", "field_type": "date"},
                ],
            )
            old = await _mk_old_version(ac, product["id"])
            await _mk_report(
                ac,
                product["id"],
                old,
                batch_data={"package": "25kg/桶", "mfg_date": "2026-12-20"},
            )
            new = await _mk_new_version(
                ac,
                product["id"],
                old["id"],
                batch_fields=[
                    {"key": "packaging", "label_cn": "包装规格", "field_type": "text"},
                    {"key": "mfg_date", "label_cn": "生产日期", "field_type": "date"},
                ],
            )

            resp = await _migrate(
                ac,
                new,
                {
                    "item_sources": _mapping(old, new)["item_sources"],
                    "batch_sources": {"packaging": "package", "mfg_date": "mfg_date"},
                },
            )
            assert resp.status_code == 200, resp.text

            moved = (await _rows(ac, product, new))[0]
            assert moved["batch_info"]["packaging"] == "25kg/桶"
            assert moved["batch_info"]["mfg_date"] == "2026-12-20"

    async def test_issued_reports_stay_with_the_old_version(self):
        """出过报的登记留在旧版本不动（旧版已停用，但仍可出具、重开）；返回里迁入与保留分开列。"""
        async with _client(ISSUE_AND_MANAGE) as (ac, session):
            product, old = await _mk_product_and_old_version(ac)
            issued = await _mk_report(ac, product["id"], old)
            pending = await _mk_report(ac, product["id"], old)
            await _seed_render(session, product, old, issued)
            new = await _mk_new_version(ac, product["id"], old["id"])

            resp = await _migrate(ac, new, _mapping(old, new))
            assert resp.status_code == 200, resp.text
            assert resp.json()["data"] == {
                "moved": [pending["batch_no"]],
                "kept": [issued["batch_no"]],
            }

            old_rows = await _rows(ac, product, old)
            assert [r["id"] for r in old_rows] == [issued["id"]]
            assert old_rows[0]["issued_count"] == 1
            new_rows = await _rows(ac, product, new)
            assert [r["batch_no"] for r in new_rows] == [pending["batch_no"]]

    async def test_values_without_a_target_are_dropped_and_new_items_get_defaults(self):
        """旧版有、新版没有对应字段的值不迁（人工确认过即丢弃）；新版新增的文字项目按
        复制口径填默认值，新增的数值项目留空。"""
        async with _client(ISSUE_AND_MANAGE) as (ac, _):
            product, old = await _mk_product_and_old_version(ac)
            residue = _item(old, "炽灼残渣")
            await _mk_report(
                ac,
                product["id"],
                old,
                values=[
                    {
                        "item_id": _item(old, "pH")["id"],
                        "value_num": 2.85,
                        "value_text": "2.85",
                    },
                    {"item_id": residue["id"], "value_num": 0.5, "value_text": "0.5"},
                ],
            )
            new = await _mk_new_version(ac, product["id"], old["id"])

            resp = await _migrate(ac, new, _mapping(old, new))
            assert resp.status_code == 200, resp.text

            moved = (await _rows(ac, product, new))[0]
            resp = await ac.get(f"/api/v1/qa/coa/reports/{moved['id']}")
            values = {v["item_id"]: v for v in resp.json()["data"]["values"]}
            assert set(values) == {
                _item(new, "pH")["id"],
                _item(new, "溶液澄清度")["id"],
            }
            assert values[_item(new, "pH")["id"]]["value_num"] == 2.85
            assert values[_item(new, "溶液澄清度")["id"]]["value_text"] == "符合规定"

    async def test_existing_record_under_new_version_is_merged(self):
        """新版本下已有同批号记录 → 并进去：对应上的格被覆盖，其余格和流水号原样保留。"""
        async with _client(ISSUE_AND_MANAGE) as (ac, _):
            product, old = await _mk_product_and_old_version(ac)
            source = await _mk_report(ac, product["id"], old)
            new = await _mk_new_version(ac, product["id"], old["id"])
            resp = await ac.post(
                "/api/v1/qa/coa/reports",
                json={
                    "product_id": product["id"],
                    "standard_id": new["id"],
                    "batch_no": source["batch_no"],
                    "serial_no": "OLD-1",
                    "values": [
                        {
                            "item_id": _item(new, "硫酸灰分")["id"],
                            "value_num": 0.5,
                            "value_text": "0.5",
                        }
                    ],
                },
            )
            assert resp.status_code == 201, resp.text
            existing = resp.json()["data"]

            resp = await _migrate(ac, new, _mapping(old, new))
            assert resp.status_code == 200, resp.text

            rows = await _rows(ac, product, new)
            assert [r["id"] for r in rows] == [existing["id"]]
            moved = rows[0]
            assert moved["serial_no"] == "OLD-1"
            assert moved["value_map"][_item(new, "pH")["id"]]["num"] == 2.85
            assert moved["value_map"][_item(new, "硫酸灰分")["id"]]["num"] == 0.5
            # 旧记录照样作废，不会两边各留一条
            assert await _rows(ac, product, old) == []

    async def test_report_with_only_a_batch_number_moves_too(self):
        """只登记了批号、一格结果都还没录的记录照样迁：新版本下建一条空记录。"""
        async with _client(ISSUE_AND_MANAGE) as (ac, _):
            product, old = await _mk_product_and_old_version(ac)
            report = await _mk_report(ac, product["id"], old, values=[])
            new = await _mk_new_version(ac, product["id"], old["id"])

            resp = await _migrate(ac, new, _mapping(old, new))
            assert resp.status_code == 200, resp.text
            assert resp.json()["data"]["moved"] == [report["batch_no"]]

            rows = await _rows(ac, product, new)
            assert [(r["batch_no"], r["value_map"]) for r in rows] == [
                (report["batch_no"], {})
            ]

    async def test_standard_without_a_predecessor_is_404(self):
        """不是「更新版本」产生的标准没有可迁入的旧版本 → 404（先放一条正常的 200 做对照）。"""
        async with _client(ISSUE_AND_MANAGE) as (ac, _):
            product, old = await _mk_product_and_old_version(ac)
            new = await _mk_new_version(ac, product["id"], old["id"])
            assert (await _migrate(ac, new, {})).status_code == 200

            plain = await _mk_new_version(ac, product["id"])
            resp = await _migrate(ac, plain, {})
            assert resp.status_code == 404, resp.text

    async def test_requires_manage_permission(self):
        """迁入是模板维护动作，要 qa:coa:manage：只有登记权限的人 403。"""
        async with _client(ISSUE) as (ac, _):
            resp = await ac.post(
                f"/api/v1/qa/coa/standards/{_NO_ONE}/migrate-reports", json={}
            )
            assert resp.status_code == 403
        async with _client(READ) as (ac, _):
            resp = await ac.post(
                f"/api/v1/qa/coa/standards/{_NO_ONE}/migrate-reports", json={}
            )
            assert resp.status_code == 403

    async def test_duplicate_source_mapping_is_rejected(self):
        """同一旧字段配给多个新字段 → 400：倒排映射会覆盖前面的落点，不能静默只迁一格。"""
        async with _client(ISSUE_AND_MANAGE) as (ac, _):
            product, old = await _mk_product_and_old_version(ac)
            report = await _mk_report(ac, product["id"], old)
            new = await _mk_new_version(ac, product["id"], old["id"])

            payload = _mapping(old, new)
            payload["item_sources"][_item(new, "水分")["id"]] = _item(old, "pH")["id"]
            resp = await _migrate(ac, new, payload)
            assert resp.status_code == 400, resp.text
            assert [r["id"] for r in await _rows(ac, product, old)] == [report["id"]]

            payload = _mapping(old, new)
            payload["batch_sources"]["appearance"] = "manufacturing_date"
            resp = await _migrate(ac, new, payload)
            assert resp.status_code == 400, resp.text

    async def test_invalid_item_uuid_mapping_is_400(self):
        """映射里的项目 id 不是 UUID → 400，不是 500。"""
        async with _client(ISSUE_AND_MANAGE) as (ac, _):
            product, old = await _mk_product_and_old_version(ac)
            new = await _mk_new_version(ac, product["id"], old["id"])
            resp = await _migrate(
                ac, new, {"item_sources": {"not-a-uuid": "still-not"}}
            )
            assert resp.status_code == 400, resp.text


class TestMigrationLock:
    """迁入与出报争同一份旧登记：两边都要等报告行锁，不能拿旧快照抢先。"""

    async def _seed(self) -> tuple[UUID, UUID, UUID, UUID]:
        product_id, old_id, new_id, report_id = (uuid4() for _ in range(4))
        batch = _uniq("LOCK")
        async with _test_session_factory() as setup:
            setup.add(CoaProduct(id=product_id, code=_uniq("LOCK"), name=f"并发迁入 {batch}"))
            setup.add_all(
                [
                    CoaStandard(
                        id=old_id,
                        product_id=product_id,
                        code=_uniq("OLD"),
                        name="旧版",
                        is_active=False,
                        superseded_by_id=new_id,
                    ),
                    CoaStandard(
                        id=new_id,
                        product_id=product_id,
                        code=_uniq("NEW"),
                        name="新版",
                    ),
                ]
            )
            await setup.flush()
            setup.add(
                CoaReport(
                    id=report_id,
                    product_id=product_id,
                    standard_id=old_id,
                    batch_no=batch,
                )
            )
            await setup.commit()
        return product_id, old_id, new_id, report_id

    async def _cleanup(self, product_id: UUID, old_id: UUID, new_id: UUID, report_id: UUID) -> None:
        async with _test_session_factory() as db:
            await db.execute(delete(CoaReport).where(CoaReport.id == report_id))
            await db.execute(delete(CoaStandard).where(CoaStandard.id.in_([old_id, new_id])))
            await db.execute(delete(CoaProduct).where(CoaProduct.id == product_id))
            await db.commit()

    async def test_migration_waits_for_report_row_lock(self) -> None:
        """行锁被别人拿着时，迁入不能先读未出报快照并继续作废旧记录。"""
        product_id, old_id, new_id, report_id = await self._seed()
        try:
            async with _test_session_factory() as blocker:
                await blocker.execute(
                    select(CoaReport).where(CoaReport.id == report_id).with_for_update()
                )

                async def migrate() -> None:
                    async with _test_session_factory() as db:
                        await migrate_predecessor_reports(
                            db, new_id, CoaMigrateReportsIn(), None
                        )
                        await db.commit()

                task = asyncio.create_task(migrate())
                await asyncio.sleep(0.3)
                assert not task.done(), "迁入没等报告行锁就先走了"
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task
                await blocker.rollback()
        finally:
            await self._cleanup(product_id, old_id, new_id, report_id)

    async def test_render_waits_for_report_row_lock(self) -> None:
        """出报/打印要在生成前拿同一把报告行锁，和迁入互斥。"""
        product_id, old_id, new_id, report_id = await self._seed()
        try:
            async with _test_session_factory() as blocker:
                await blocker.execute(
                    select(CoaReport).where(CoaReport.id == report_id).with_for_update()
                )

                async def render() -> None:
                    async with _test_session_factory() as db:
                        try:
                            await render_report_docx(db, report_id, None)
                        except Exception:  # 没模板没标注会正常报错；这里只看加锁先后
                            pass

                task = asyncio.create_task(render())
                await asyncio.sleep(0.3)
                assert not task.done(), "出报没等报告行锁就开始了"
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task
                await blocker.rollback()
        finally:
            await self._cleanup(product_id, old_id, new_id, report_id)
