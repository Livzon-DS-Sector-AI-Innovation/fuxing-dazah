"""COA 出具流水号：出具前先「生成流水号」（系统按当天日期 + 品种当日序号编号并写回），再出具；
重开先换号再出具。出具本身不发号。

沿用 test_coa_template_api 的 harness（权限打桩、文件存储换内存字典、AI 标注
打桩、模板现搭）。每条用例自己建品种，「该品种当天已用到的号」从空起算，序号可预期。
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy import delete, select

from app.core import time as app_time
from app.modules.qa.models import CoaProduct, CoaRenderRecord, CoaReport, CoaStandard
from app.modules.qa.service.coa import generate_report_serial, render_archive
from app.modules.qa.service.coa.template_address import TemplateDoc
from tests.modules.qa.test_coa_api import ISSUE, MANAGE, READ, _client
from tests.modules.qa.test_coa_template_api import (
    _binding_payload,
    _bound_standard,
    _check,
    _get_template,
    _report,
)
from tests.modules.qa.test_coa_template_api import (
    memory_storage as _memory_storage,
)
from tests.modules.qa.test_coa_template_api import (
    stub_annotation as _stub_annotation,
)

# pytest 按名字在模块里找 fixture：把别处定义的两个 fixture 挂到本模块名下
memory_storage = _memory_storage
stub_annotation = _stub_annotation

pytestmark = pytest.mark.anyio

ISSUE_PERMS = MANAGE | ISSUE
TITLE = "CERTIFICATE OF ANALYSIS   {}"


def _serial(seq: int) -> str:
    """今天该品种的第 seq 个系统流水号。"""
    return f"{app_time.today():%y%m%d}{seq:02d}"


def _base(report_id: str) -> str:
    return f"/api/v1/qa/coa/reports/{report_id}"


async def _generate(ac: AsyncClient, report_id: str, *, reissue: bool = False) -> str:
    """生成流水号（reissue=重开换新号），返回系统给的号。"""
    resp = await ac.post(
        f"{_base(report_id)}/serial", params={"reissue": str(reissue).lower()}
    )
    assert resp.status_code == 200, resp.text[:200]
    return _check(resp)["serial_no"]


async def _preview(ac: AsyncClient, report_id: str) -> dict[str, Any]:
    """出具前的预检。"""
    return _check(await ac.post(f"{_base(report_id)}/render", params={"dry_run": "true"}))


async def _report_serial(ac: AsyncClient, report_id: str) -> str | None:
    return _check(await ac.get(_base(report_id)))["serial_no"]


async def _rendered_serials(ac: AsyncClient, report_id: str) -> list[str | None]:
    """这份报告每次出具各用了哪个流水号。"""
    resp = await ac.get("/api/v1/qa/coa/renders", params={"report_id": report_id})
    assert resp.status_code == 200, resp.text[:200]
    return [row["serial_no"] for row in resp.json()["data"]]


async def _matrix_row(ac: AsyncClient, report: dict[str, Any]) -> dict[str, Any]:
    """台账里这条登记的那一行。"""
    resp = await ac.get(
        "/api/v1/qa/coa/reports/matrix",
        params={"product_id": report["product_id"], "standard_id": report["standard_id"]},
    )
    assert resp.status_code == 200, resp.text[:200]
    return next(row for row in _check(resp)["rows"] if row["id"] == report["id"])


async def _issued_count(ac: AsyncClient, report: dict[str, Any]) -> int:
    """台账里这一行的出具次数。"""
    return (await _matrix_row(ac, report))["issued_count"]


class TestGenerateSerial:
    async def test_numbers_follow_what_the_product_already_used_today(
        self, memory_storage: dict[str, bytes], stub_annotation: list[str]
    ) -> None:
        """序号按品种各数各的，而且生成就算占用：同一品种连着生成两份是 01、02（都还没出具），
        换一个品种又从 01 起。出具用的是记录上已生成的号，不另发。"""
        async with _client(ISSUE_PERMS) as (ac, _):
            standard = await _bound_standard(ac)
            first = await _report(ac, standard, serial_no=None)
            second = await _report(ac, standard, serial_no=None)
            assert [await _generate(ac, r["id"]) for r in (first, second)] == [
                _serial(1),
                _serial(2),
            ]
            assert await _report_serial(ac, first["id"]) == _serial(1)

            assert (await ac.post(f"{_base(first['id'])}/render")).status_code == 200
            assert await _report_serial(ac, first["id"]) == _serial(1)
            assert await _rendered_serials(ac, first["id"]) == [_serial(1)]

            another_product = await _bound_standard(ac)  # 每建一次标准都换一个新品种
            report = await _report(ac, another_product, serial_no=None)
            assert await _generate(ac, report["id"]) == _serial(1)

    async def test_generating_again_keeps_the_number(
        self, memory_storage: dict[str, bytes], stub_annotation: list[str]
    ) -> None:
        """已经生成过的记录再点一次生成不换号（重开才换）。"""
        async with _client(ISSUE_PERMS) as (ac, _):
            standard = await _bound_standard(ac)
            report = await _report(ac, standard, serial_no=None)
            assert [await _generate(ac, report["id"]) for _ in range(2)] == [_serial(1)] * 2

    async def test_manual_serial_is_kept(
        self, memory_storage: dict[str, bytes], stub_annotation: list[str]
    ) -> None:
        """登记时人工指定了流水号：生成接口原样返回这个号、不出新号，出具照用。"""
        async with _client(ISSUE_PERMS) as (ac, _):
            standard = await _bound_standard(ac)
            report = await _report(ac, standard, serial_no="26081215")
            assert await _generate(ac, report["id"]) == "26081215"
            preview = await _preview(ac, report["id"])
            assert (preview["ok"], preview["serial_no"]) == (True, "26081215")
            resp = await ac.post(f"{_base(report['id'])}/render")
            assert TemplateDoc(resp.content).by_id["P1"].text == TITLE.format("26081215")

    async def test_numbers_taken_by_hand_are_skipped(
        self, memory_storage: dict[str, bytes], stub_annotation: list[str]
    ) -> None:
        """同品种已有人工填了今天格式的号（…01）：系统生成从下一个号起，不与之重号。"""
        async with _client(ISSUE_PERMS) as (ac, _):
            standard = await _bound_standard(ac)
            await _report(ac, standard, serial_no=_serial(1))
            report = await _report(ac, standard, serial_no=None)
            assert await _generate(ac, report["id"]) == _serial(2)

    async def test_issuing_never_mints_a_serial(
        self, memory_storage: dict[str, bytes], stub_annotation: list[str]
    ) -> None:
        """没有流水号的记录直接出具会被拦下，也不会替人生成一个号——生成是明确的一步。"""
        async with _client(ISSUE_PERMS) as (ac, _):
            standard = await _bound_standard(ac)
            report = await _report(ac, standard, serial_no=None)
            blocked = await ac.post(f"{_base(report['id'])}/render")
            assert blocked.status_code == 422
            assert await _report_serial(ac, report["id"]) is None

    async def test_ledger_counts_issuances_not_generations(
        self, memory_storage: dict[str, bytes], stub_annotation: list[str]
    ) -> None:
        """台账行的出具次数只数真正出过文件的：生成流水号不算，重开换了号也等出具后才加一。"""
        async with _client(ISSUE_PERMS) as (ac, _):
            standard = await _bound_standard(ac)
            report = await _report(ac, standard, serial_no=None)
            await _generate(ac, report["id"])
            assert await _issued_count(ac, report) == 0

            assert (await ac.post(f"{_base(report['id'])}/render")).status_code == 200
            assert await _issued_count(ac, report) == 1

            await _generate(ac, report["id"], reissue=True)
            assert await _issued_count(ac, report) == 1
            assert (await ac.post(f"{_base(report['id'])}/render")).status_code == 200
            assert await _issued_count(ac, report) == 2
            # 几条留档写在同一事务里时间戳相同，先后不作数：只看各用了哪个号
            assert sorted(await _rendered_serials(ac, report["id"])) == [_serial(1), _serial(2)]

    async def test_generating_is_on_the_record_history(
        self, memory_storage: dict[str, bytes], stub_annotation: list[str]
    ) -> None:
        """生成和换号在记录的修改记录里留痕：谁在什么时候把流水号从什么换成了什么。"""
        async with _client(ISSUE_PERMS) as (ac, _):
            standard = await _bound_standard(ac)
            report = await _report(ac, standard, serial_no=None)
            await _generate(ac, report["id"])
            await _generate(ac, report["id"], reissue=True)

            resp = await ac.get(f"{_base(report['id'])}/logs")
            assert resp.status_code == 200, resp.text[:200]
            changes = [c for c in resp.json()["data"] if c["action"] == "report_updated"]
            assert all(c["actor_name"] for c in changes)
            # 几条日志写在同一事务里时间戳相同，先后不作数：按换到的号排
            swaps = sorted(
                [
                    (
                        c["old_value"]["流水号"]["值"] if c["old_value"] else None,
                        c["new_value"]["流水号"]["值"],
                    )
                    for c in changes
                ],
                key=lambda swap: swap[1],
            )
            assert swaps == [(None, _serial(1)), (_serial(1), _serial(2))]


class TestReissue:
    async def test_reissue_takes_a_new_system_serial(
        self, memory_storage: dict[str, bytes], stub_annotation: list[str]
    ) -> None:
        """重开不看已有的流水号（哪怕是人填的）：先生成新号写回记录，再出具时用新号，原号的留档照常保留。"""
        async with _client(ISSUE_PERMS) as (ac, _):
            standard = await _bound_standard(ac)
            report = await _report(ac, standard, serial_no="26081215")
            assert (await ac.post(f"{_base(report['id'])}/render")).status_code == 200

            assert await _generate(ac, report["id"], reissue=True) == _serial(1)
            assert await _report_serial(ac, report["id"]) == _serial(1)

            reopened = await ac.post(f"{_base(report['id'])}/render")
            assert reopened.status_code == 200, reopened.text[:200]
            assert TemplateDoc(reopened.content).by_id["P1"].text == TITLE.format(_serial(1))
            assert sorted(await _rendered_serials(ac, report["id"])) == sorted(
                [_serial(1), "26081215"]
            )

    async def test_every_serial_the_record_was_issued_under_still_represents_it(
        self, memory_storage: dict[str, bytes], stub_annotation: list[str]
    ) -> None:
        """重开前的号 A1、A2 和重开后的 A3 都表示这份 COA：台账行列出全部号（旧→新），
        按其中任何一个旧号检索都还能查到这条记录，并能看到它的全部号。"""
        async with _client(ISSUE_PERMS) as (ac, session):
            standard = await _bound_standard(ac)
            report = await _report(ac, standard, serial_no="26081215")
            base = _base(report["id"])
            await ac.post(f"{base}/render")  # A1：人工号出的第一份
            await _generate(ac, report["id"], reissue=True)  # A2
            await ac.post(f"{base}/render")
            await _generate(ac, report["id"], reissue=True)  # A3
            await ac.post(f"{base}/render")
            assert await _report_serial(ac, report["id"]) == _serial(2)

            # 三次出具写在同一个事务里，留档时间戳相同、先后是随机的：按各次印的号把时间倒填出来
            order = {"26081215": 0, _serial(1): 1, _serial(2): 2}
            records = (
                await session.execute(
                    select(CoaRenderRecord).where(
                        CoaRenderRecord.report_id == UUID(report["id"])
                    )
                )
            ).scalars()
            for record in records:
                minutes = order[render_archive._serial_no(record)]
                record.created_at = datetime(2026, 12, 21, 9, 0, tzinfo=app_time.APP_TZ) + timedelta(
                    minutes=minutes
                )
            await session.flush()

            row = await _matrix_row(ac, report)
            assert row["serial_nos"] == ["26081215", _serial(1), _serial(2)]
            assert row["issued_count"] == 3

            for old in ("26081215", _serial(1)):
                resp = await ac.get(
                    "/api/v1/qa/coa/reports/search", params={"q": old}
                )
                assert resp.status_code == 200, resp.text[:200]
                data = _check(resp)
                assert data["mode"] == "serial"
                # 检索跨全部产品，共享开发库里别的记录可能有同一个号：只断言这条在里面
                found = {item["id"]: item for item in data["items"]}
                assert report["id"] in found
                assert found[report["id"]]["serial_nos"] == [
                    "26081215",
                    _serial(1),
                    _serial(2),
                ]

    async def test_old_serial_lookup_ignores_case(
        self, memory_storage: dict[str, bytes], stub_annotation: list[str]
    ) -> None:
        """旧流水号仍按大小写不敏感匹配：人工号 AbC-123 重开换号后，搜 abc-123 也能查到这份记录。"""
        async with _client(ISSUE_PERMS) as (ac, _):
            standard = await _bound_standard(ac)
            report = await _report(ac, standard, serial_no="AbC-123")
            base = _base(report["id"])
            assert (await ac.post(f"{base}/render")).status_code == 200
            await _generate(ac, report["id"], reissue=True)
            assert (await ac.post(f"{base}/render")).status_code == 200

            resp = await ac.get(
                "/api/v1/qa/coa/reports/search", params={"q": "abc-123"}
            )
            assert resp.status_code == 200, resp.text[:200]
            data = _check(resp)
            assert data["mode"] == "serial"
            found = {item["id"]: item for item in data["items"]}
            assert report["id"] in found
            # 同一测试事务里两次留档的 created_at 相同，顺序不作数：只看号都在
            assert set(found[report["id"]]["serial_nos"]) == {"AbC-123", _serial(1)}

    async def test_serial_stays_in_archive_when_template_does_not_bind_it(
        self, memory_storage: dict[str, bytes], stub_annotation: list[str]
    ) -> None:
        """标注没给流水号绑位置（页面允许保存）时，留档仍要记下每次用的号：
        换号后台账 serial_nos 和留档 serial_no 都还有旧号，重开才认得出。"""
        async with _client(ISSUE_PERMS) as (ac, _):
            standard = await _bound_standard(ac)
            view = await _get_template(ac, standard["id"])
            payload = _binding_payload(view["binding"])
            payload["fields"] = [
                f for f in payload["fields"] if f["field"] != "batch:serial_no"
            ]
            saved = await ac.put(
                f"/api/v1/qa/coa/standards/{standard['id']}/template/binding",
                json=payload,
            )
            assert saved.status_code == 200, saved.text[:200]

            report = await _report(ac, standard, serial_no="AbC-123")
            base = _base(report["id"])
            assert (await ac.post(f"{base}/render")).status_code == 200
            await _generate(ac, report["id"], reissue=True)
            assert (await ac.post(f"{base}/render")).status_code == 200

            assert sorted(await _rendered_serials(ac, report["id"])) == sorted(
                ["AbC-123", _serial(1)]
            )
            assert set((await _matrix_row(ac, report))["serial_nos"]) == {
                "AbC-123",
                _serial(1),
            }

    async def test_legacy_archive_without_top_level_serial_still_matches(
        self, memory_storage: dict[str, bytes], stub_annotation: list[str]
    ) -> None:
        """上线前的留档快照没有顶层 serial_no：仍旧从 fields 里读旧号，大小写也不敏感。"""
        async with _client(ISSUE_PERMS) as (ac, session):
            standard = await _bound_standard(ac)
            report = await _report(ac, standard, serial_no="AbC-123")
            base = _base(report["id"])
            assert (await ac.post(f"{base}/render")).status_code == 200
            await _generate(ac, report["id"], reissue=True)
            assert (await ac.post(f"{base}/render")).status_code == 200

            records = (
                await session.execute(
                    select(CoaRenderRecord).where(
                        CoaRenderRecord.report_id == UUID(report["id"])
                    )
                )
            ).scalars()
            for record in records:
                record.values_snapshot = {"fields": record.values_snapshot["fields"]}
            await session.flush()

            resp = await ac.get(
                "/api/v1/qa/coa/reports/search", params={"q": "abc-123"}
            )
            assert resp.status_code == 200, resp.text[:200]
            data = _check(resp)
            assert data["mode"] == "serial"
            assert report["id"] in {item["id"] for item in data["items"]}


class TestConcurrentSerial:
    async def test_two_reports_of_one_product_get_distinct_serials(self) -> None:
        """同品种两份记录并发生成流水号：品种行锁把发号串行化，拿到不同序号而不是同一个号。"""
        from app.platform.audit.models import AuditLog
        from tests.conftest import _test_session_factory

        async with _test_session_factory() as session:
            product = CoaProduct(
                code=f"CC{uuid4().hex[:8].upper()}", name=f"并发{uuid4().hex[:6]}"
            )
            session.add(product)
            await session.flush()
            standard = CoaStandard(
                product_id=product.id,
                code=f"S{uuid4().hex[:8].upper()}",
                name="并发标准",
            )
            session.add(standard)
            await session.flush()
            first = CoaReport(
                product_id=product.id,
                standard_id=standard.id,
                batch_no=f"B{uuid4().hex[:8]}",
            )
            second = CoaReport(
                product_id=product.id,
                standard_id=standard.id,
                batch_no=f"B{uuid4().hex[:8]}",
            )
            session.add_all([first, second])
            await session.commit()
            product_id, standard_id = product.id, standard.id
            ids = (first.id, second.id)

        async def generate(report_id: UUID) -> str:
            async with _test_session_factory() as db:
                serial = await generate_report_serial(db, report_id, None)
                await db.commit()
                return serial

        try:
            got = await asyncio.gather(generate(ids[0]), generate(ids[1]))
            assert sorted(got) == [_serial(1), _serial(2)]
        finally:
            async with _test_session_factory() as db:
                await db.execute(delete(AuditLog).where(AuditLog.resource_id.in_(ids)))
                await db.execute(delete(CoaReport).where(CoaReport.id.in_(ids)))
                await db.execute(
                    delete(CoaStandard).where(CoaStandard.id == standard_id)
                )
                await db.execute(delete(CoaProduct).where(CoaProduct.id == product_id))
                await db.commit()


class TestAccess:
    async def test_logs_need_only_a_coa_read_permission(self) -> None:
        """记录上的修改记录走 COA 读门禁：有出具权限就能看、不需要审计读权限；没有 COA 权限是 403。"""
        url = f"{_base(str(uuid4()))}/logs"
        async with _client(set()) as (ac, _):
            assert (await ac.get(url)).status_code == 403
        async with _client(ISSUE) as (ac, _):
            resp = await ac.get(url)
            assert resp.status_code == 200
            assert resp.json()["data"] == []

    async def test_generating_a_serial_needs_issue_permission(self) -> None:
        """生成流水号会改记录，是出具动作的一部分：只有查看权限的人不能生成。"""
        url = f"{_base(str(uuid4()))}/serial"
        async with _client(READ) as (ac, _):
            assert (await ac.post(url)).status_code == 403
