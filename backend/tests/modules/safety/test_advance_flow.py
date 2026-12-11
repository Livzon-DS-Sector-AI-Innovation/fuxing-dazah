"""培训时间确认与逐级推进（M6）：确认→培训→完成→签字放行；班组级负责人确认卡的三种情景。

三级时间在建档时预选，各级培训师在确定培训时间卡上确认自己的级（级联顺延、
下一级确认卡自动排队）；「培训已完成」点击即推卷（考试开关开着时）。飞书用内存假件模拟。
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Callable
from datetime import date, datetime, time, timedelta
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.time import APP_TZ, now
from app.modules.safety.constants import (
    ACTION_ASSIGN_TEAM,
    ACTION_COMPLETE,
    ACTION_CONFIRM_SCHEDULE,
    ACTION_CONFIRM_TEAM,
    DELIVERY_UNREACHABLE,
    LEVEL_COMPLETED,
    LEVEL_PENDING_CONFIRM,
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
from app.modules.safety.service import schedule_flow, sign_capture
from app.modules.safety.service import task_card_actions as acting
from app.modules.safety.service import team_confirm_actions as confirming
from app.modules.safety.service.schedule_prefill import prefill
from tests.modules.safety.conftest import (
    ArchiveFactory,
    SessionFactory,
    add_hr_employee,
    add_identity_user,
    confirm_form,
    set_level_schedule,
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


def d(offset: int) -> date:
    """相对今天（真实时钟）的日期：确认卡上的日期照真实日历取，测试不依赖运行日。"""
    return now().date() + timedelta(days=offset)


async def build_scene(
    db_session: AsyncSession,
    sessions: SessionFactory,
    patch_cards: Callable[[FakeFeishu], CardClient],
    archive_factory: ArchiveFactory,
    *,
    issues: list[dict[str, str | None]] | None = None,
) -> Scene:
    """欢迎卡、公司级确定培训时间卡已发出的档案；三级已预选，部门级培训师有账号。"""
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
    preselected = prefill(archive.hire_date, {})
    async with sessions() as db:
        for code in ("company", "department", "team"):
            await set_level_schedule(db, archive, code, dates=preselected[code])
        await db.commit()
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


async def confirm(sc: Scene, delivery: CardDelivery, user: str, dates: list[date]) -> str:
    return await act(
        sc,
        delivery,
        user=user,
        action=ACTION_CONFIRM_SCHEDULE,
        form=confirm_form(dates),
    )


# ── 给考试等场景的便捷助手：确认＝起始日今天（确认即「培训中」），完成不再收学时 ──

COMPANY_HOURS = "8"
DEPARTMENT_HOURS = "16"
TEAM_HOURS = "48"


async def schedule(sc: Scene, delivery: CardDelivery, user: str) -> None:
    await confirm(sc, delivery, user, [d(0)])


async def complete(sc: Scene, delivery: CardDelivery, user: str, hours: str | None = None) -> str:
    return await act(sc, delivery, user=user, action=ACTION_COMPLETE)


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


async def to_department_confirm(sc: Scene) -> CardDelivery:
    """公司级确认、完成、签字齐：部门级确定培训时间卡已发出。"""
    company = await delivery_of(sc, "task", "company")
    await confirm(sc, company, "u_trainer", [d(0)])
    await complete(sc, company, "u_trainer")
    await sign_off_level(sc, "company")
    await sc.sender.run()
    return await delivery_of(sc, "task", "department")


async def to_team_confirm(sc: Scene) -> CardDelivery:
    """部门级也确认、完成、签字齐：班组级负责人确认卡已发给部门级培训师。"""
    department = await to_department_confirm(sc)
    await confirm(sc, department, DEPT_TRAINER, [d(0), d(2)])
    await complete(sc, department, DEPT_TRAINER)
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


# ── 公司级确认：级联与下一级确认卡 ──


async def test_confirming_company_dates_schedules_the_department_card(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: ArchiveFactory,
    patch_cards: Callable[[FakeFeishu], CardClient],
) -> None:
    sc = await build_scene(db_session, shared_session_factory, patch_cards, archive_factory)
    company_task = await delivery_of(sc, "task", "company")
    # 确认之前，下一级没有任何卡（除了建档排的公司级那张）
    assert await card_types(sc) == ["welcome", "task"]

    status = await confirm(sc, company_task, "u_trainer", [d(0)])

    assert status == DONE
    level = await level_of(sc, "company")
    # 起始日＝今天：确认即「培训中」，学时＝1 天×8
    assert (level.level_status, level.actual_hours) == (LEVEL_TRAINING, 8)
    assert level.scheduled_dates == [d(0).isoformat()]
    row = await archive_of(sc)
    assert row.overall_status == STATUS_IN_PROGRESS
    # 卡片原地变成「培训中」形态
    updated = last_update(sc.fake, company_task.message_id or "")
    assert updated["header"]["title"]["content"] == "请确认公司级培训已完成"
    assert buttons_of(updated) == ["complete"]
    # 级联：部门级/班组级预选顺延，部门级确定培训时间卡排队
    department = await level_of(sc, "department")
    assert department.scheduled_dates == [d(1).isoformat(), d(2).isoformat()]
    team = await level_of(sc, "team")
    assert team.scheduled_dates == [d(offset).isoformat() for offset in range(3, 9)]
    assert await card_types(sc) == ["welcome", "task", "task", "notice"]

    stats = await sc.sender.run()

    assert stats.sent == 2  # 上课通知卡＋部门级的卡（部门级培训师有账号）
    sent = sc.fake.sent_cards("u_emp")
    assert [message["header"]["title"]["content"] for message in sent] == [
        "欢迎加入 · 三级安全培训",
        "公司级培训上课通知",
    ]
    department_task = await delivery_of(sc, "task", "department")
    assert department_task.status == "sent"
    assert (
        sc.fake.sent_cards(DEPT_TRAINER)[0]["header"]["title"]["content"]
        == "请确定部门级培训时间"
    )


async def test_confirming_future_dates_waits_for_the_start_day(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: ArchiveFactory,
    patch_cards: Callable[[FakeFeishu], CardClient],
) -> None:
    """确认的起始日还没到：级次停在「待确认时间」，到点由调度步升级「培训中」。"""
    sc = await build_scene(db_session, shared_session_factory, patch_cards, archive_factory)
    company_task = await delivery_of(sc, "task", "company")

    status = await confirm(sc, company_task, "u_trainer", [d(3)])

    assert status == DONE
    level = await level_of(sc, "company")
    assert (level.level_status, level.scheduled_dates) == (
        LEVEL_PENDING_CONFIRM,
        [d(3).isoformat()],
    )
    assert (await archive_of(sc)).overall_status == "待启动"  # 还没开始引导
    # 起始日到达：调度步升级「培训中」
    from app.modules.safety.service.dispatcher import Dispatcher

    start = d(3)
    dispatcher = Dispatcher(
        sc.sessions,
        sender=make_sender(sc.sessions, sc.fake, Clock(AT)),
        clock=lambda: datetime.combine(start, time(9, 0), tzinfo=APP_TZ),
    )
    stats = await dispatcher.run()

    assert stats.levels_promoted == 1
    level = await level_of(sc, "company")
    assert (level.level_status, level.level_started_date) == (LEVEL_TRAINING, start)


async def test_the_department_trainer_confirms_the_cascaded_dates(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: ArchiveFactory,
    patch_cards: Callable[[FakeFeishu], CardClient],
) -> None:
    """部门级确认卡带的是级联预选值；部门级再改日期，班组级跟着顺延（用户例：隔天培训）。"""
    sc = await build_scene(db_session, shared_session_factory, patch_cards, archive_factory)
    department_task = await to_department_confirm(sc)

    # 发出去的卡上，日期控件预填级联预选值
    sent = sc.fake.sent_cards(DEPT_TRAINER)
    assert sent[-1]["header"]["title"]["content"] == "请确定部门级培训时间"
    assert d(1).isoformat() in text_of(sent[-1])

    # 部门级培训师改日提交：今天开始、隔一天再训一天
    status = await confirm(sc, department_task, DEPT_TRAINER, [d(0), d(3)])

    assert status == DONE
    department = await level_of(sc, "department")
    assert department.scheduled_dates == [d(0).isoformat(), d(3).isoformat()]
    assert (department.actual_hours, department.level_status) == (16, LEVEL_TRAINING)
    # 班组级从部门级最后选中日的次日（d(4)）起顺延重预选
    team = await level_of(sc, "team")
    assert team.scheduled_dates == [d(offset).isoformat() for offset in range(4, 10)]
    logs = await change_logs(sc.sessions, sc.archive.id)
    cascades = [log for log in logs if log[5] == schedule_flow.CASCADE_REASON]
    # 公司级确认级联过一次（两级），这次部门级改日又级联班组级
    assert [log[1] for log in cascades] == ["scheduled_dates"] * 3
    assert cascades[-1][2:4] == (
        json.dumps([d(offset).isoformat() for offset in range(3, 9)], ensure_ascii=False),
        json.dumps([d(offset).isoformat() for offset in range(4, 10)], ensure_ascii=False),
    )


# ── 公司级完成 → 部门级（确认链路已排卡，完成不再重排） ──


async def test_completing_company_level_moves_on_without_requeuing(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: ArchiveFactory,
    patch_cards: Callable[[FakeFeishu], CardClient],
) -> None:
    sc = await build_scene(db_session, shared_session_factory, patch_cards, archive_factory)
    company_task = await delivery_of(sc, "task", "company")
    await confirm(sc, company_task, "u_trainer", [date(2026, 12, 7)])
    logs_before = await change_logs(sc.sessions, sc.archive.id)

    status = await complete(sc, company_task, "u_trainer")

    assert status == DONE
    level = await level_of(sc, "company")
    # M4 签字闸门：完成停在「待签字」，完成日与放行都等签字齐（取证机制在 06 卡测）
    assert (level.level_status, level.actual_hours) == (LEVEL_PENDING_SIGN, 8)
    assert level.level_completed_date is None
    assert (level.trainer_confirmed_name, level.trainer_confirmed_feishu_user_id) == (
        "许垚鹏",
        "u_trainer",
    )
    row = await archive_of(sc)
    assert (row.current_level, row.overall_status) == ("company", STATUS_IN_PROGRESS)
    # 逐字段留痕，操作人是点按钮的培训师；本级两个签字点已开。
    # 姓名与账号在确认时间时已经记过、值没变不留痕；确认时间刷新到「培训完成」这一刻
    logs = (await change_logs(sc.sessions, sc.archive.id))[len(logs_before) :]
    assert [(log[0], log[1]) for log in logs] == [
        ("level_progress", "level_status"),
        ("level_progress", "trainer_confirmed_at"),
        ("sign_record", "status"),
        ("sign_record", "status"),
    ]
    assert logs[0][2:4] == ("培训中", "待签字")
    assert logs[1][2] is not None and logs[1][3] is not None  # 确认时间被刷新
    assert [log[3] for log in logs][2:4] == ["待建行", "待建行"]
    assert {(log[4], log[5]) for log in logs} >= {("feishu", acting.COMPLETE_REASON)}
    # 任务卡变成只读的已完成形态，说明改为等签字
    updated = last_update(sc.fake, company_task.message_id or "")
    assert updated["header"]["title"]["content"] == "公司级培训已完成（等签字）"
    assert "**实际学时**：8 学时" in text_of(updated)
    assert "签字" in text_of(updated)
    assert buttons_of(updated) == []

    # 本级两个签字点都取证 → 完成、放行（测试替身走放行路径）
    await sign_off_level(sc, "company")

    level = await level_of(sc, "company")
    assert (level.level_status, level.level_completed_date) == (LEVEL_COMPLETED, now().date())
    row = await archive_of(sc)
    assert (row.current_level, row.overall_status) == ("department", STATUS_IN_PROGRESS)
    # 部门级确定培训时间卡在确认链路里已排过：完成只挪「当前级次」，不再重排
    deliveries = await list_deliveries(sc.sessions, sc.archive.id)
    assert len([row for row in deliveries if row.level_code == "department"]) == 1


async def test_completing_a_level_twice_is_rejected_as_already_done(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: ArchiveFactory,
    patch_cards: Callable[[FakeFeishu], CardClient],
) -> None:
    sc = await build_scene(db_session, shared_session_factory, patch_cards, archive_factory)
    company_task = await delivery_of(sc, "task", "company")
    await confirm(sc, company_task, "u_trainer", [date(2026, 12, 7)])
    await complete(sc, company_task, "u_trainer")
    logs_before = await change_logs(sc.sessions, sc.archive.id)

    status = await complete(sc, company_task, "u_trainer")

    assert status == REJECTED
    assert (await level_of(sc, "company")).actual_hours == 8
    assert await change_logs(sc.sessions, sc.archive.id) == logs_before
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

    confirm_card = await to_team_confirm(sc)

    assert confirm_card.recipient_feishu_user_id == DEPT_TRAINER  # 发给部门级培训师
    sent = sc.fake.sent_cards(DEPT_TRAINER)
    assert [message["header"]["title"]["content"] for message in sent] == [
        "请确定部门级培训时间",
        "请确认班组级培训负责人",
    ]
    row = await archive_of(sc)
    assert (row.current_level, row.overall_status) == ("team", STATUS_IN_PROGRESS)
    # 没确认负责人时班组级没有确定培训时间卡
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
    confirm_card = await to_team_confirm(sc)
    logs_before = await change_logs(sc.sessions, sc.archive.id)

    status = await act(sc, confirm_card, user=DEPT_TRAINER, action=ACTION_CONFIRM_TEAM)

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
    updated = last_update(sc.fake, confirm_card.message_id or "")
    assert updated["header"]["title"]["content"] == "班组级培训负责人已确认"
    assert buttons_of(updated) == []

    stats = await sc.sender.run()  # 班组级确定培训时间卡发给这位负责人

    assert stats.sent == 1
    team_task = await delivery_of(sc, "task", "team")
    assert team_task.recipient_feishu_user_id == "u_zhang"
    assert (
        sc.fake.sent_cards("u_zhang")[0]["header"]["title"]["content"]
        == "请确定班组级培训时间"
    )
    assert (await level_of(sc, "team")).level_status == LEVEL_PENDING_CONFIRM


async def test_team_schedule_card_carries_the_cascaded_dates(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: ArchiveFactory,
    patch_cards: Callable[[FakeFeishu], CardClient],
) -> None:
    """班组级的确定培训时间卡预填部门级确认后的级联预选值。"""
    sc = await build_scene(db_session, shared_session_factory, patch_cards, archive_factory)
    candidate = await seed_person(
        db_session, sc.archive.department, name="张三", account="u_zhang"
    )
    await set_candidates(sc, [candidate])
    confirm_card = await to_team_confirm(sc)
    await act(sc, confirm_card, user=DEPT_TRAINER, action=ACTION_CONFIRM_TEAM)
    await sc.sender.run()

    sent = sc.fake.sent_cards("u_zhang")

    assert sent[-1]["header"]["title"]["content"] == "请确定班组级培训时间"
    # 部门级确认 [d(0), d(2)] → 班组级预选从 d(3) 起六天
    for day in (d(3), d(8)):
        assert day.isoformat() in text_of(sent[-1])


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
    confirm_card = await to_team_confirm(sc)

    status = await act(
        sc,
        confirm_card,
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
    confirm_card = await to_team_confirm(sc)

    # 下拉没选、也没填姓名
    status = await act(
        sc, confirm_card, user=DEPT_TRAINER, action=ACTION_ASSIGN_TEAM, form={"other_name": ""}
    )

    assert status == REJECTED
    assert f"**{confirming.NO_CHOICE_MESSAGE}**" in text_of(
        last_update(sc.fake, confirm_card.message_id or "")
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
    confirm_card = await to_team_confirm(sc)

    status = await act(
        sc, confirm_card, user=DEPT_TRAINER, action=ACTION_ASSIGN_TEAM, form={"other_name": " 王五 "}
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
    confirm_card = await to_team_confirm(sc)

    status = await act(
        sc, confirm_card, user=DEPT_TRAINER, action=ACTION_CONFIRM_TEAM, form={"other_name": "王五"}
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
    confirm_card = await to_team_confirm(sc)
    logs_before = await change_logs(sc.sessions, sc.archive.id)

    status = await act(
        sc, confirm_card, user=DEPT_TRAINER, action=ACTION_ASSIGN_TEAM, form={"other_name": typed}
    )

    assert status == REJECTED
    assert (await archive_of(sc)).team_trainer_name is None
    assert await change_logs(sc.sessions, sc.archive.id) == logs_before
    assert f"**{confirming.NAME_NOT_FOUND_MESSAGE}**" in text_of(
        last_update(sc.fake, confirm_card.message_id or "")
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
    confirm_card = await to_team_confirm(sc)

    status = await act(sc, confirm_card, user=DEPT_TRAINER, action=ACTION_CONFIRM_TEAM)

    assert status == DONE
    row = await archive_of(sc)
    assert (row.team_trainer_name, row.team_trainer_feishu_user_id) == ("张三", None)
    assert "TEAM_TRAINER_FEISHU_UNRESOLVED" in {issue["code"] for issue in row.issues or []}
    assert "这位负责人还没有飞书账号" in text_of(
        last_update(sc.fake, confirm_card.message_id or "")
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
    confirm_card = await to_team_confirm(sc)

    status = await act(sc, confirm_card, user="u_emp", action=ACTION_CONFIRM_TEAM)

    assert status == REJECTED
    assert (await archive_of(sc)).team_trainer_name is None
    assert sc.fake.messages[confirm_card.message_id or ""]["updates"] == []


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
    confirm_card = await to_team_confirm(sc)
    await act(sc, confirm_card, user=DEPT_TRAINER, action=ACTION_CONFIRM_TEAM)
    await sc.sender.run()
    team_task = await delivery_of(sc, "task", "team")
    await confirm(sc, team_task, "u_zhang", [d(offset) for offset in range(0, 6)])
    cards_before = await card_types(sc)

    status = await complete(sc, team_task, "u_zhang")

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
