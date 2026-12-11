"""签字闸门（M4，03 卡）：考核环节结束进「待签字」、开两个签字点，不放行下一级。

外部行为：考试合格与开关关的培训完成都停在「待签字」；本级两个签字点（受教育人＝
员工、教育人＝该级培训师）以开启时的快照建档；完成日挪到取证后，此刻不写；
下一级的卡不发；重复触发不重复开点；待办提示写明等谁签字。
"""

from __future__ import annotations

from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.safety import repository
from app.modules.safety.constants import (
    LEVEL_PENDING_SIGN,
    SIGN_CAPTURED,
    SIGN_ROLE_EDUCATEE,
    SIGN_ROLE_EDUCATOR,
    SIGN_ROW_PENDING,
)
from app.modules.safety.service import sign_flow
from app.modules.safety.service.change_log import ENTITY_LEVEL_PROGRESS
from app.modules.safety.service.progress import todo_hint
from app.modules.safety.service.transit_sync import SessionFactory
from tests.modules.safety.fake_wenjuanxing import FakeWenjuanxing
from tests.modules.safety.test_advance_flow import (
    COMPANY_HOURS,
    build_scene,
    complete,
    delivery_of,
    schedule,
)
from tests.modules.safety.test_card_actions_flow import card_types
from tests.modules.safety.test_card_sender import AT, change_logs
from tests.modules.safety.test_exam_fetch import (
    VID,
    delivered_scene,
    make_fetcher,
)
from tests.modules.safety.test_exam_gate import exam_session_of


async def sign_records_of(
    sessions: SessionFactory, archive_id: Any, level_code: str
) -> list[Any]:
    async with sessions() as db:
        return await repository.list_sign_records(db, archive_id, level_code=level_code)


async def test_exam_pass_holds_for_signing(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
    patch_cards: Any,
) -> None:
    sc = await delivered_scene(
        db_session, shared_session_factory, patch_cards, archive_factory
    )
    session = await exam_session_of(shared_session_factory, sc.archive.id)
    fake = FakeWenjuanxing()
    fake.add_answer(
        VID,
        source_detail=session.token,
        score=85.0,
        submit_time="2026-12-08 09:30:00",
    )
    fetcher = make_fetcher(shared_session_factory, fake, sc.fake)

    stats = await fetcher.run()

    assert stats.passed == 1
    async with shared_session_factory() as db:
        levels = await repository.list_level_progress(db, sc.archive.id)
        archive = await repository.get_archive(db, sc.archive.id)
    row = next(r for r in levels if r.level_code == "company")
    assert row is not None and row.level_status == LEVEL_PENDING_SIGN
    assert row.level_completed_date is None  # 完成日挪到两个签字点都取证之后
    assert archive is not None
    assert archive.current_level == "company"  # 不放行：当前级次不动

    records = await sign_records_of(shared_session_factory, sc.archive.id, "company")
    assert {r.sign_role for r in records} == {SIGN_ROLE_EDUCATEE, SIGN_ROLE_EDUCATOR}
    for record in records:
        assert record.status == SIGN_ROW_PENDING
        assert record.bitable_record_id is None
    by_role = {r.sign_role: r for r in records}
    assert by_role[SIGN_ROLE_EDUCATEE].signee_name == sc.archive.name
    assert by_role[SIGN_ROLE_EDUCATEE].signee_feishu_user_id == "u_emp"
    assert by_role[SIGN_ROLE_EDUCATOR].signee_name  # 培训师姓名有快照

    # 不放行：部门级任务卡不发（成绩卡是 M3 既有行为）
    assert await card_types(sc) == ["welcome", "task", "task", "notice", "exam_invite", "exam_result"]

    # 留痕：级次状态 → 待签字（change_logs 返回 (实体, 字段, 原值, 新值, 操作人类型, 原因)）
    logs = await change_logs(shared_session_factory, sc.archive.id)
    assert any(
        entity == ENTITY_LEVEL_PROGRESS
        and field_name == "level_status"
        and new_value == LEVEL_PENDING_SIGN
        for entity, field_name, _old, new_value, _op_type, _reason in logs
    )


async def test_complete_without_exam_holds_for_signing(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
    patch_cards: Any,
) -> None:
    sc = await build_scene(db_session, shared_session_factory, patch_cards, archive_factory)
    company_task = await delivery_of(sc, "task", "company")
    await schedule(sc, company_task, "u_trainer")
    await complete(sc, company_task, "u_trainer", COMPANY_HOURS)

    async with shared_session_factory() as db:
        levels = await repository.list_level_progress(db, sc.archive.id)
    row = next(r for r in levels if r.level_code == "company")
    assert row.level_status == LEVEL_PENDING_SIGN
    assert row.level_completed_date is None

    records = await sign_records_of(shared_session_factory, sc.archive.id, "company")
    assert {r.sign_role for r in records} == {SIGN_ROLE_EDUCATEE, SIGN_ROLE_EDUCATOR}
    assert await card_types(sc) == ["welcome", "task", "task", "notice"]


async def test_begin_signing_is_idempotent(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
    patch_cards: Any,
) -> None:
    sc = await build_scene(db_session, shared_session_factory, patch_cards, archive_factory)
    company_task = await delivery_of(sc, "task", "company")
    await schedule(sc, company_task, "u_trainer")
    await complete(sc, company_task, "u_trainer", COMPANY_HOURS)

    async with shared_session_factory() as db:
        levels = await repository.list_level_progress(db, sc.archive.id)
        archive = await repository.get_archive(db, sc.archive.id)
        assert archive is not None
        row = next(r for r in levels if r.level_code == "company")
        await sign_flow.begin_signing(
            db, archive=archive, row=row, levels=levels, at=AT, reason="重复触发"
        )

    records = await sign_records_of(shared_session_factory, sc.archive.id, "company")
    assert len(records) == 2


async def test_todo_hint_names_who_should_sign(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
    patch_cards: Any,
) -> None:
    sc = await build_scene(db_session, shared_session_factory, patch_cards, archive_factory)
    company_task = await delivery_of(sc, "task", "company")
    await schedule(sc, company_task, "u_trainer")
    await complete(sc, company_task, "u_trainer", COMPANY_HOURS)

    async with shared_session_factory() as db:
        levels = await repository.list_level_progress(db, sc.archive.id)
        archive = await repository.get_archive(db, sc.archive.id)
        records = await repository.list_sign_records(db, sc.archive.id)
    assert archive is not None

    hint = todo_hint(archive, levels, sign_records=records)
    assert hint is not None
    assert "签" in hint and sc.archive.name in hint

    # 员工那点取证了：剩培训师
    for record in records:
        if record.sign_role == SIGN_ROLE_EDUCATEE:
            record.status = SIGN_CAPTURED
    hint_after_employee = todo_hint(archive, levels, sign_records=records)
    assert hint_after_employee is not None and hint is not None
    assert hint_after_employee != hint
    assert "培训师" in hint_after_employee and sc.archive.name not in hint_after_employee

    # 两点都取证：不再「等谁签字」（瞬时状态，随即放行）
    for record in records:
        record.status = SIGN_CAPTURED
    hint_all = todo_hint(archive, levels, sign_records=records)
    assert hint_all is not None
    assert "签字已齐" in hint_all
