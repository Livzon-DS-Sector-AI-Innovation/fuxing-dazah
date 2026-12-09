"""培训完成与逐级推进：公司级 → 部门级 → 班组级；班组级负责人确认卡的三种情景。

每一级都是培训师在任务卡上点「培训已完成」即完成并放行下一级；飞书用内存假件模拟。
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Callable
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.time import now
from app.modules.safety.constants import (
    ACTION_ASSIGN_TEAM,
    ACTION_COMPLETE,
    ACTION_CONFIRM_TEAM,
    ACTION_SCHEDULE,
    DELIVERY_UNREACHABLE,
    LEVEL_COMPLETED,
    LEVEL_PENDING_SCHEDULE,
    LEVEL_PENDING_SIGN,
    LEVEL_TRAINING,
    SIGN_CAPTURED,
    STATUS_IN_PROGRESS,
    STATUS_PENDING_WORK_CERT,
    Issue,
    make_issue,
)
from app.modules.safety.feishu.card_client import CardClient
from app.modules.safety.models import (
    CardDelivery,
    TrainingArchive,
    TrainingLevelProgress,
)
from app.modules.safety.repository import (
    get_archive,
    list_level_progress,
    list_sign_records,
)
from app.modules.safety.service import sign_capture
from app.modules.safety.service import task_card_actions as acting
from app.modules.safety.service import team_confirm_actions as confirming
from tests.modules.safety.conftest import (
    ArchiveFactory,
    SessionFactory,
    add_hr_employee,
    add_identity_user,
)
from tests.modules.safety.fake_feishu import FakeFeishu
from tests.modules.safety.test_card_actions_flow import (
    DONE,
    REJECTED,
    Scene,
    buttons_of,
    card_types,
    click,
    last_update,
    process,
    text_of,
)
from tests.modules.safety.test_card_sender import (
    AT,
    Clock,
    card,
    change_logs,
    enable_push,
    make_sender,
    queue_initial,
)
from tests.modules.safety.test_card_sender import deliveries as list_deliveries

DEPT_TRAINER = "u_dept"
COMPANY_HOURS = "8"
DEPARTMENT_HOURS = "16"
TEAM_HOURS = "48"


async def build_scene(
    db_session: AsyncSession,
    sessions: SessionFactory,
    patch_cards: Callable[[FakeFeishu], CardClient],
    archive_factory: ArchiveFactory,
    *,
    issues: list[dict[str, str | None]] | None = None,
) -> Scene:
    """欢迎卡、公司级任务卡已发出的档案；部门级培训师有账号。"""
    extra: dict[str, Any] = {
        "feishu_user_id": "u_emp",
        "company_trainer_name": "许垚鹏",
        "company_trainer_feishu_user_id": "u_trainer",
        "department_trainer_name": "李安全",
        "department_trainer_feishu_user_id": DEPT_TRAINER,
    }
    archive = await archive_factory(
        tag=uuid.uuid4().hex[:6],
        suffix="01",
        issues=issues if issues is not None else None,
        extra=extra,
    )
    await queue_initial(sessions, archive)
    await enable_push(db_session, archive.department)
    fake = FakeFeishu()
    patch_cards(fake)
    sender = make_sender(sessions, fake, Clock(AT))
    await sender.run()
    return Scene(
        archive=archive,
        sessions=sessions,
        fake=fake,
        sender=sender,
        welcome=await card(sessions, archive, "welcome"),
        task=await card(sessions, archive, "task"),
    )


async def archive_of(sc: Scene) -> TrainingArchive:
    async with sc.sessions() as db:
        row = await get_archive(db, sc.archive.id)
    assert row is not None
    return row


async def delivery_of(sc: Scene, card_type: str, level_code: str) -> CardDelivery:
    return next(
        row
        for row in await list_deliveries(sc.sessions, sc.archive.id)
        if row.card_type == card_type and row.level_code == level_code
    )


async def level_of(sc: Scene, level_code: str) -> TrainingLevelProgress:
    async with sc.sessions() as db:
        rows = await list_level_progress(db, sc.archive.id)
    return next(row for row in rows if row.level_code == level_code)


async def act(
    sc: Scene,
    delivery: CardDelivery,
    *,
    user: str,
    action: str,
    form: dict[str, Any] | None = None,
) -> str:
    assert delivery.message_id is not None
    return await process(
        sc.sessions,
        click(delivery.message_id, user=user, action=action, token=str(delivery.id), form=form),
    )


async def schedule(sc: Scene, delivery: CardDelivery, user: str) -> None:
    await act(
        sc, delivery, user=user, action=ACTION_SCHEDULE, form={"start_date": "2026-12-10 +0800"}
    )


async def complete(sc: Scene, delivery: CardDelivery, user: str, hours: str) -> str:
    return await act(sc, delivery, user=user, action=ACTION_COMPLETE, form={"hours": hours})


async def sign_off_level(sc: Scene, level_code: str) -> None:
    """该级两个签字点置「已取证」并走放行（签字闸门的测试替身：取证机制在 06 卡测）。"""
    async with sc.sessions() as db:
        archive = await get_archive(db, sc.archive.id)
        assert archive is not None
        levels = await list_level_progress(db, sc.archive.id)
        row = next(r for r in levels if r.level_code == level_code)
        records = await list_sign_records(db, sc.archive.id, level_code=level_code)
        for record in records:
            record.status = SIGN_CAPTURED
        await sign_capture.complete_signed_level(
            db, archive=archive, row=row, levels=levels, at=now()
        )
        await db.commit()


async def to_department_task(sc: Scene) -> CardDelivery:
    """公司级约课、完成、签字齐：部门级任务卡已发出。"""
    company = await delivery_of(sc, "task", "company")
    await schedule(sc, company, "u_trainer")
    await complete(sc, company, "u_trainer", COMPANY_HOURS)
    await sign_off_level(sc, "company")
    await sc.sender.run()
    return await delivery_of(sc, "task", "department")


async def to_team_confirm(sc: Scene) -> CardDelivery:
    """部门级也约课、完成、签字齐：班组级负责人确认卡已发给部门级培训师。"""
    department = await to_department_task(sc)
    await schedule(sc, department, DEPT_TRAINER)
    await complete(sc, department, DEPT_TRAINER, DEPARTMENT_HOURS)
    await sign_off_level(sc, "department")
    await sc.sender.run()
    return await delivery_of(sc, "team_confirm", "team")


async def seed_person(
    db: AsyncSession,
    department: str,
    *,
    name: str,
    account: str | None,
    position: str = "萃取班长",
) -> dict[str, str]:
    """造一位在岗员工（可带飞书账号），返回她在确认卡上的候选。"""
    number = f"M2T-{uuid.uuid4().hex[:8]}"
    await add_hr_employee(
        db, department=department, position=position, number=number, name=name
    )
    if account is not None:
        await add_identity_user(
            db, name=name, employee_no=number, department=department, feishu_user_id=account
        )
    return {
        "employee_number": number,
        "name": name,
        "position": position,
        "source_rule": "同工序班长",
    }


async def set_candidates(sc: Scene, candidates: list[dict[str, Any]]) -> None:
    async with sc.sessions() as db:
        rows = await list_level_progress(db, sc.archive.id)
        next(row for row in rows if row.level_code == "team").trainer_candidates = candidates
        await db.commit()


# ── 公司级完成 → 部门级 ──


async def test_completing_company_level_releases_the_department_task_card(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: ArchiveFactory,
    patch_cards: Callable[[FakeFeishu], CardClient],
) -> None:
    sc = await build_scene(db_session, shared_session_factory, patch_cards, archive_factory)
    company_task = await delivery_of(sc, "task", "company")
    # 上一级没走完时，下一级没有任何卡
    assert await card_types(sc) == ["welcome", "task"]
    await schedule(sc, company_task, "u_trainer")
    assert await card_types(sc) == ["welcome", "task", "notice"]
    logs_before = await change_logs(sc.sessions, sc.archive.id)

    status = await complete(sc, company_task, "u_trainer", COMPANY_HOURS)

    assert status == DONE
    level = await level_of(sc, "company")
    # M4 签字闸门：完成停在「待签字」，完成日与放行都等签字齐（取证机制在 06 卡测）
    assert (level.level_status, level.actual_hours) == (LEVEL_PENDING_SIGN, Decimal(COMPANY_HOURS))
    assert level.level_completed_date is None
    assert (level.trainer_confirmed_name, level.trainer_confirmed_feishu_user_id) == (
        "许垚鹏",
        "u_trainer",
    )
    assert level.trainer_confirmed_at is not None
    row = await archive_of(sc)
    assert (row.current_level, row.overall_status) == ("company", STATUS_IN_PROGRESS)
    # 逐字段留痕，操作人是点按钮的培训师；本级两个签字点已开
    logs = (await change_logs(sc.sessions, sc.archive.id))[len(logs_before) :]
    assert [(log[0], log[1], log[2]) for log in logs] == [
        ("level_progress", "actual_hours", None),
        ("level_progress", "level_status", "培训中"),
        ("level_progress", "trainer_confirmed_name", None),
        ("level_progress", "trainer_confirmed_feishu_user_id", None),
        ("level_progress", "trainer_confirmed_at", None),
        ("sign_record", "status", None),
        ("sign_record", "status", None),
    ]
    assert [log[3] for log in logs][:2] == ["8.0", "待签字"]
    assert [log[3] for log in logs][5:] == ["待建行", "待建行"]
    assert {(log[4], log[5]) for log in logs} == {("feishu", acting.COMPLETE_REASON)}
    # 任务卡变成只读的已完成形态，说明改为等签字
    updated = last_update(sc.fake, company_task.message_id or "")
    assert updated["header"]["title"]["content"] == "公司级培训已完成（等签字）"
    assert "**实际学时**：8 学时" in text_of(updated)
    assert "签字" in text_of(updated)
    assert buttons_of(updated) == []
    # 不放行：部门级任务卡没有排
    assert await card_types(sc) == ["welcome", "task", "notice"]

    # 本级两个签字点都取证 → 完成、放行（这里用测试替身走放行路径）
    await sign_off_level(sc, "company")

    level = await level_of(sc, "company")
    assert (level.level_status, level.level_completed_date) == (LEVEL_COMPLETED, now().date())
    row = await archive_of(sc)
    assert (row.current_level, row.overall_status) == ("department", STATUS_IN_PROGRESS)
    # 部门级任务卡排进出口表，发出后部门级变「待约课」
    assert (await delivery_of(sc, "task", "department")).level_code == "department"

    stats = await sc.sender.run()

    assert stats.sent == 2  # 上课通知卡给员工，任务卡给部门级培训师
    department_task = await delivery_of(sc, "task", "department")
    assert department_task.recipient_feishu_user_id == DEPT_TRAINER
    sent = sc.fake.sent_cards(DEPT_TRAINER)
    assert [message["header"]["title"]["content"] for message in sent] == ["请安排部门级培训"]
    assert (await level_of(sc, "department")).level_status == LEVEL_PENDING_SCHEDULE


# ── 实际学时的校验 ──


@pytest.mark.parametrize(
    ("hours", "message"),
    [
        ("", acting.MISSING_HOURS_MESSAGE),
        ("abc", acting.BAD_HOURS_MESSAGE),
        ("8学时", acting.BAD_HOURS_MESSAGE),
        ("0", acting.NOT_POSITIVE_HOURS_MESSAGE),
        ("-1", acting.NOT_POSITIVE_HOURS_MESSAGE),
        ("7.5", "实际学时不能少于应修学时（8 学时）"),
        ("7.25", acting.TOO_PRECISE_HOURS_MESSAGE),
        ("99999", acting.BAD_HOURS_MESSAGE),
    ],
)
async def test_bad_hours_are_rejected_and_explained_on_the_card(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: ArchiveFactory,
    patch_cards: Callable[[FakeFeishu], CardClient],
    hours: str,
    message: str,
) -> None:
    sc = await build_scene(db_session, shared_session_factory, patch_cards, archive_factory)
    company_task = await delivery_of(sc, "task", "company")
    await schedule(sc, company_task, "u_trainer")
    logs_before = await change_logs(sc.sessions, sc.archive.id)

    status = await complete(sc, company_task, "u_trainer", hours)

    assert status == REJECTED
    level = await level_of(sc, "company")
    assert (level.level_status, level.actual_hours) == (LEVEL_TRAINING, None)
    assert await change_logs(sc.sessions, sc.archive.id) == logs_before  # 档案没动
    assert await card_types(sc) == ["welcome", "task", "notice"]  # 下一级没有卡
    updated = last_update(sc.fake, company_task.message_id or "")
    assert f"**{message}**" in text_of(updated)
    assert buttons_of(updated) == ["complete"]  # 表单还在，可以改了再交


@pytest.mark.parametrize(
    ("typed", "stored"), [("16", "16"), (" 16 ", "16"), ("16.5", "16.5"), ("24", "24")]
)
async def test_hours_at_or_above_the_requirement_are_accepted(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: ArchiveFactory,
    patch_cards: Callable[[FakeFeishu], CardClient],
    typed: str,
    stored: str,
) -> None:
    sc = await build_scene(db_session, shared_session_factory, patch_cards, archive_factory)
    company_task = await delivery_of(sc, "task", "company")
    await schedule(sc, company_task, "u_trainer")

    # 应修 8 学时：填的不少于 8 就行
    status = await complete(sc, company_task, "u_trainer", typed)

    assert status == DONE
    level = await level_of(sc, "company")
    # M4 签字闸门：学时达标停「待签字」，完成挪到签齐之后
    assert (level.level_status, level.actual_hours) == (LEVEL_PENDING_SIGN, Decimal(stored))
    async with sc.sessions() as db:
        records = await list_sign_records(db, sc.archive.id, level_code="company")
    assert {r.sign_role for r in records} == {"educatee", "educator"}


async def test_completing_a_level_twice_is_rejected_as_already_done(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: ArchiveFactory,
    patch_cards: Callable[[FakeFeishu], CardClient],
) -> None:
    sc = await build_scene(db_session, shared_session_factory, patch_cards, archive_factory)
    company_task = await delivery_of(sc, "task", "company")
    await schedule(sc, company_task, "u_trainer")
    await complete(sc, company_task, "u_trainer", COMPANY_HOURS)
    logs_before = await change_logs(sc.sessions, sc.archive.id)

    status = await complete(sc, company_task, "u_trainer", "9")

    assert status == REJECTED
    assert (await level_of(sc, "company")).actual_hours == Decimal(COMPANY_HOURS)
    assert await change_logs(sc.sessions, sc.archive.id) == logs_before
    department_cards = [
        row
        for row in await list_deliveries(sc.sessions, sc.archive.id)
        if row.level_code == "department"
    ]
    assert len(department_cards) == 0  # 第一次完成进了签字闸门，部门级任务卡没排过
    updated = last_update(sc.fake, company_task.message_id or "")
    assert "**这一步已处理**" in text_of(updated)


# ── 部门级完成 → 班组级确认卡 ──


async def test_completing_department_level_sends_the_team_confirm_card(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: ArchiveFactory,
    patch_cards: Callable[[FakeFeishu], CardClient],
) -> None:
    sc = await build_scene(db_session, shared_session_factory, patch_cards, archive_factory)

    confirm = await to_team_confirm(sc)

    assert confirm.recipient_feishu_user_id == DEPT_TRAINER  # 发给部门级培训师
    sent = sc.fake.sent_cards(DEPT_TRAINER)
    assert [message["header"]["title"]["content"] for message in sent] == [
        "请安排部门级培训",
        "请确认班组级培训负责人",
    ]
    row = await archive_of(sc)
    assert (row.current_level, row.overall_status) == ("team", STATUS_IN_PROGRESS)
    # 没确认负责人时班组级不启动：还没有班组级任务卡
    assert not [
        item
        for item in await list_deliveries(sc.sessions, sc.archive.id)
        if item.card_type == "task" and item.level_code == "team"
    ]


# ── 确认班组级负责人：三种情景 ──


async def test_with_one_candidate_the_department_trainer_just_confirms(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: ArchiveFactory,
    patch_cards: Callable[[FakeFeishu], CardClient],
) -> None:
    sc = await build_scene(db_session, shared_session_factory, patch_cards, archive_factory)
    candidate = await seed_person(
        db_session, sc.archive.department, name="张三", account="u_zhang"
    )
    await set_candidates(sc, [candidate])
    confirm = await to_team_confirm(sc)
    logs_before = await change_logs(sc.sessions, sc.archive.id)

    status = await act(sc, confirm, user=DEPT_TRAINER, action=ACTION_CONFIRM_TEAM)

    assert status == DONE
    row = await archive_of(sc)
    assert (row.team_trainer_name, row.team_trainer_feishu_user_id) == ("张三", "u_zhang")
    logs = (await change_logs(sc.sessions, sc.archive.id))[len(logs_before) :]
    assert [(log[0], log[1], log[2], log[3]) for log in logs] == [
        ("archive", "team_trainer_name", None, "张三"),
        ("archive", "team_trainer_feishu_user_id", None, "u_zhang"),
    ]
    assert {(log[4], log[5]) for log in logs} == {("feishu", confirming.CONFIRM_REASON)}
    # 确认卡变成只读的结果
    updated = last_update(sc.fake, confirm.message_id or "")
    assert updated["header"]["title"]["content"] == "班组级培训负责人已确认"
    assert buttons_of(updated) == []

    stats = await sc.sender.run()  # 班组级任务卡发给这位负责人

    assert stats.sent == 1
    team_task = await delivery_of(sc, "task", "team")
    assert team_task.recipient_feishu_user_id == "u_zhang"
    assert sc.fake.sent_cards("u_zhang")[0]["header"]["title"]["content"] == "请安排班组级培训"
    assert (await level_of(sc, "team")).level_status == LEVEL_PENDING_SCHEDULE


async def test_with_several_candidates_the_department_trainer_picks_one(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: ArchiveFactory,
    patch_cards: Callable[[FakeFeishu], CardClient],
) -> None:
    sc = await build_scene(db_session, shared_session_factory, patch_cards, archive_factory)
    first = await seed_person(db_session, sc.archive.department, name="张三", account="u_zhang")
    second = await seed_person(db_session, sc.archive.department, name="李四", account="u_li")
    await set_candidates(sc, [first, second])
    confirm = await to_team_confirm(sc)

    status = await act(
        sc,
        confirm,
        user=DEPT_TRAINER,
        action=ACTION_CONFIRM_TEAM,
        form={"trainer": second["employee_number"]},
    )

    assert status == DONE
    row = await archive_of(sc)
    assert (row.team_trainer_name, row.team_trainer_feishu_user_id) == ("李四", "u_li")


async def test_picking_nobody_is_rejected(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: ArchiveFactory,
    patch_cards: Callable[[FakeFeishu], CardClient],
) -> None:
    sc = await build_scene(db_session, shared_session_factory, patch_cards, archive_factory)
    first = await seed_person(db_session, sc.archive.department, name="张三", account="u_zhang")
    second = await seed_person(db_session, sc.archive.department, name="李四", account="u_li")
    await set_candidates(sc, [first, second])
    confirm = await to_team_confirm(sc)

    # 下拉没选、也没填姓名
    status = await act(
        sc, confirm, user=DEPT_TRAINER, action=ACTION_ASSIGN_TEAM, form={"other_name": ""}
    )

    assert status == REJECTED
    assert f"**{confirming.NO_CHOICE_MESSAGE}**" in text_of(
        last_update(sc.fake, confirm.message_id or "")
    )


async def test_without_candidates_the_department_trainer_assigns_someone_by_name(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: ArchiveFactory,
    patch_cards: Callable[[FakeFeishu], CardClient],
) -> None:
    not_found = make_issue(Issue.TEAM_CANDIDATES_NOT_FOUND, "trainer_candidates")
    sc = await build_scene(
        db_session,
        shared_session_factory,
        patch_cards,
        archive_factory,
        issues=[not_found],  # 建档时没找到候选
    )
    await seed_person(db_session, sc.archive.department, name="王五", account="u_wang")
    await set_candidates(sc, [])
    confirm = await to_team_confirm(sc)

    status = await act(
        sc, confirm, user=DEPT_TRAINER, action=ACTION_ASSIGN_TEAM, form={"other_name": " 王五 "}
    )

    assert status == DONE
    row = await archive_of(sc)
    assert (row.team_trainer_name, row.team_trainer_feishu_user_id) == ("王五", "u_wang")
    # 建档时「没找到候选」的异常标记随之清掉，这次清理也留痕
    assert row.issues is None
    issues_logs = [
        log
        for log in await change_logs(sc.sessions, sc.archive.id)
        if log[:2] == ("archive", "issues")
    ]
    assert [(log[2], log[3]) for log in issues_logs] == [
        (json.dumps([not_found], ensure_ascii=False), None)
    ]


async def test_typing_a_name_overrides_the_suggested_candidate(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: ArchiveFactory,
    patch_cards: Callable[[FakeFeishu], CardClient],
) -> None:
    sc = await build_scene(db_session, shared_session_factory, patch_cards, archive_factory)
    candidate = await seed_person(
        db_session, sc.archive.department, name="张三", account="u_zhang"
    )
    await seed_person(db_session, sc.archive.department, name="王五", account="u_wang")
    await set_candidates(sc, [candidate])
    confirm = await to_team_confirm(sc)

    status = await act(
        sc, confirm, user=DEPT_TRAINER, action=ACTION_CONFIRM_TEAM, form={"other_name": "王五"}
    )

    assert status == DONE
    row = await archive_of(sc)
    assert (row.team_trainer_name, row.team_trainer_feishu_user_id) == ("王五", "u_wang")


@pytest.mark.parametrize("typed", ["查无此人", "离职的人"])
async def test_assigning_someone_not_in_the_active_roster_is_rejected(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: ArchiveFactory,
    patch_cards: Callable[[FakeFeishu], CardClient],
    typed: str,
) -> None:
    sc = await build_scene(db_session, shared_session_factory, patch_cards, archive_factory)
    await add_hr_employee(  # 离职的同名者不算
        db_session,
        department=sc.archive.department,
        number=f"M2T-{uuid.uuid4().hex[:8]}",
        name="离职的人",
        status="离职",
    )
    await set_candidates(sc, [])
    confirm = await to_team_confirm(sc)
    logs_before = await change_logs(sc.sessions, sc.archive.id)

    status = await act(
        sc, confirm, user=DEPT_TRAINER, action=ACTION_ASSIGN_TEAM, form={"other_name": typed}
    )

    assert status == REJECTED
    assert (await archive_of(sc)).team_trainer_name is None
    assert await change_logs(sc.sessions, sc.archive.id) == logs_before
    assert f"**{confirming.NAME_NOT_FOUND_MESSAGE}**" in text_of(
        last_update(sc.fake, confirm.message_id or "")
    )


async def test_a_trainer_without_an_account_is_flagged_and_her_card_waits(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: ArchiveFactory,
    patch_cards: Callable[[FakeFeishu], CardClient],
) -> None:
    sc = await build_scene(db_session, shared_session_factory, patch_cards, archive_factory)
    candidate = await seed_person(
        db_session, sc.archive.department, name="张三", account=None
    )
    await set_candidates(sc, [candidate])
    confirm = await to_team_confirm(sc)

    status = await act(sc, confirm, user=DEPT_TRAINER, action=ACTION_CONFIRM_TEAM)

    assert status == DONE
    row = await archive_of(sc)
    assert (row.team_trainer_name, row.team_trainer_feishu_user_id) == ("张三", None)
    assert "TEAM_TRAINER_FEISHU_UNRESOLVED" in {issue["code"] for issue in row.issues or []}
    assert "这位负责人还没有飞书账号" in text_of(
        last_update(sc.fake, confirm.message_id or "")
    )

    await sc.sender.run()

    assert (await delivery_of(sc, "task", "team")).status == DELIVERY_UNREACHABLE  # 卡排队等着


async def test_only_the_department_trainer_may_confirm(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: ArchiveFactory,
    patch_cards: Callable[[FakeFeishu], CardClient],
) -> None:
    sc = await build_scene(db_session, shared_session_factory, patch_cards, archive_factory)
    confirm = await to_team_confirm(sc)

    status = await act(sc, confirm, user="u_emp", action=ACTION_CONFIRM_TEAM)

    assert status == REJECTED
    assert (await archive_of(sc)).team_trainer_name is None
    assert sc.fake.messages[confirm.message_id or ""]["updates"] == []


# ── 班组级完成：三级全完成 ──


async def test_completing_team_level_finishes_the_training(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: ArchiveFactory,
    patch_cards: Callable[[FakeFeishu], CardClient],
) -> None:
    sc = await build_scene(db_session, shared_session_factory, patch_cards, archive_factory)
    candidate = await seed_person(
        db_session, sc.archive.department, name="张三", account="u_zhang"
    )
    await set_candidates(sc, [candidate])
    confirm = await to_team_confirm(sc)
    await act(sc, confirm, user=DEPT_TRAINER, action=ACTION_CONFIRM_TEAM)
    await sc.sender.run()
    team_task = await delivery_of(sc, "task", "team")
    await schedule(sc, team_task, "u_zhang")
    cards_before = await card_types(sc)

    status = await complete(sc, team_task, "u_zhang", TEAM_HOURS)

    assert status == DONE
    # M4 签字闸门：班组级完成也停在「待签字」，签字齐才完成并进上岗证段
    assert (await level_of(sc, "team")).level_status == LEVEL_PENDING_SIGN
    await sign_off_level(sc, "team")
    for level_code in ("company", "department", "team"):
        assert (await level_of(sc, level_code)).level_status == LEVEL_COMPLETED
    row = await archive_of(sc)
    assert (row.overall_status, row.current_level) == (STATUS_PENDING_WORK_CERT, "team")
    # 上岗证签字点已开（部门经理待签）；不再发下一级的卡
    async with sc.sessions() as db:
        work_cert = await list_sign_records(db, sc.archive.id, level_code="work_cert")
    assert {r.sign_role for r in work_cert} == {"manager"}
    assert await card_types(sc) == cards_before
    assert (
        "archive",
        "overall_status",
        STATUS_IN_PROGRESS,
        STATUS_PENDING_WORK_CERT,
        "system",
        sign_capture.CAPTURE_COMPLETE_REASON,
    ) in await change_logs(sc.sessions, sc.archive.id)
    updated = last_update(sc.fake, team_task.message_id or "")
    assert updated["header"]["title"]["content"] == "班组级培训已完成（等签字）"
    assert "签字" in text_of(updated)
    assert buttons_of(updated) == []


# ── 读学时的边界 ──


def test_read_hours_edge_cases() -> None:
    assert acting.read_hours(None, 8) == acting.MISSING_HOURS_MESSAGE
    assert acting.read_hours("Infinity", 8) == acting.BAD_HOURS_MESSAGE
    assert acting.read_hours("8.0", 8) == Decimal("8.0")
    assert acting.read_hours("9999.9", 8) == Decimal("9999.9")
    assert isinstance(acting.read_hours("8", 16), str)  # 不够应修学时
