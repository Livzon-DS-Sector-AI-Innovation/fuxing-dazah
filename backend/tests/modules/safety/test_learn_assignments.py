"""L2-03：指派学习任务——批量建任务＋发卡；撤回／重置／改截止／重发卡。

工号/部门展开到 HR 在职员工；重复指派跳过未完成的人；没有平台账号的人建任务
发不出卡；有在建档案就挂档案两列。卡走现有出口表（learn_task，与档案无关），
内容断言走纯函数 build_card，发送链路用假飞书走一轮 sender。
"""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta

import httpx
import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppException
from app.core.time import APP_TZ
from app.modules.safety.constants import (
    ASSIGNMENT_COMPLETED,
    ASSIGNMENT_NOT_STARTED,
    ASSIGNMENT_RECALLED,
    CARD_LEARN_TASK,
    DELIVERY_PENDING,
    LEVEL_PENDING_START,
    STATUS_ARCHIVED,
)
from app.modules.safety.feishu.card_client import CardClient
from app.modules.safety.feishu.client import FeishuClient
from app.modules.safety.models import (
    CardDelivery,
    LearnAssignment,
    LearnCourse,
    LearnEvent,
    LearnLesson,
    LearnLessonProgress,
    LearnSession,
    LearnStudyRecord,
    TrainingArchive,
    TrainingLevelProgress,
)
from app.modules.safety.repository import load_raw_settings, upsert_raw_settings
from app.modules.safety.service import learn_assignments, learn_auto_assign
from app.modules.safety.service.card_builder import build_card
from app.modules.safety.service.card_sender import CardSender
from app.modules.safety.service.change_log import Operator
from app.modules.safety.service.config import load_settings
from app.modules.safety.service.schedule_flow import apply_confirmed_dates
from tests.modules.safety.conftest import (
    SessionFactory,
    add_hr_employee,
    add_identity_user,
    unique_tag,
)
from tests.modules.safety.fake_feishu import FakeFeishu
from tests.modules.safety.test_card_sender import enable_push

NOW = datetime(2026, 12, 14, 9, 0, tzinfo=UTC)


async def _make_course(
    db: AsyncSession, *, published: bool = True, level_tag: str = "company"
) -> LearnCourse:
    course = LearnCourse(
        title=f"L2TEST-课程{unique_tag()}",
        level_tag=level_tag,
        is_required=True,
        status="published" if published else "draft",
    )
    db.add(course)
    await db.flush()
    return course


async def _make_worker(
    db: AsyncSession,
    *,
    department: str = "L2TEST-车间",
    with_account: bool = True,
) -> tuple[str, str]:
    """一名在职员工；返回（工号, 飞书 user_id——无账号时为空串）。"""
    employee_no = await add_hr_employee(
        db,
        department=department,
        number=f"L2T-{unique_tag()}",
        name=f"L2TEST-{unique_tag()}",
    )
    if not with_account:
        return employee_no, ""
    feishu_user_id = await add_identity_user(
        db,
        name=f"L2TEST-{employee_no}",
        employee_no=employee_no,
        department=department,
    )
    return employee_no, feishu_user_id


async def _deliveries(db: AsyncSession, assignment_ids: list[uuid.UUID] | None = None) -> list[CardDelivery]:
    """learn_task 卡；开发库里有实跑残留时按任务 id 过滤（只看本用例的）。"""
    stmt = select(CardDelivery).where(CardDelivery.card_type == CARD_LEARN_TASK)
    if assignment_ids is not None:
        stmt = stmt.where(CardDelivery.dedupe_key.in_(
            [learn_assignments.learn_task_key(aid, version) for aid in assignment_ids for version in (1, 2, 3)]
        ))
    return list((await db.execute(stmt)).scalars())


def _make_sender(shared_session_factory: SessionFactory, fake: FakeFeishu) -> CardSender:
    feishu = FeishuClient(
        app_id="cli_test",
        app_secret="s",
        http=httpx.AsyncClient(transport=fake.transport()),
    )
    return CardSender(shared_session_factory, cards=CardClient(feishu), clock=lambda: NOW)


async def _make_archive(
    db: AsyncSession,
    employee_no: str,
    *,
    overall_status: str = "待启动",
    levels: list[tuple[str, str]] | None = None,
) -> TrainingArchive:
    """一份档案＋级次进度行（levels＝(level_code, level_status) 列表）。"""
    archive = TrainingArchive(
        archive_no=f"2026-L2T-{unique_tag()}",
        employee_number=employee_no,
        name=f"L2TEST-{employee_no}",
        department="L2TEST-车间",
        position="萃取操作工",
        hire_date=date(2026, 12, 1),
        overall_status=overall_status,
    )
    db.add(archive)
    await db.flush()
    for level_code, level_status in levels or [("company", LEVEL_PENDING_START)]:
        db.add(
            TrainingLevelProgress(
                archive_id=archive.id,
                level_code=level_code,
                level_status=level_status,
                required_hours={"company": 8, "department": 16, "team": 48}.get(level_code, 8),
            )
        )
    await db.flush()
    return archive


# ── 指派 ──


async def test_assign_creates_tasks_and_cards(
    db_session: AsyncSession, shared_session_factory: SessionFactory
) -> None:
    """按工号指派：任务建好、有账号的入队 learn_task 卡、没账号的标触达失败。"""
    course = await _make_course(db_session)
    no1, feishu1 = await _make_worker(db_session)
    no2, feishu2 = await _make_worker(db_session)
    no3, _ = await _make_worker(db_session, with_account=False)

    outcome = await learn_assignments.assign_course(
        db_session,
        course=course,
        employee_nos=[no1, no2, no3],
        operator=Operator.system(),
    )

    assert len(outcome.created) == 3
    assert outcome.no_account == [no3]
    assert outcome.skipped == []
    rows = list(
        (
            await db_session.execute(
                select(LearnAssignment).where(LearnAssignment.course_id == course.id)
            )
        ).scalars()
    )
    assert {row.employee_no for row in rows} == {no1, no2, no3}
    row1 = next(row for row in rows if row.employee_no == no1)
    assert row1.status == ASSIGNMENT_NOT_STARTED
    assert row1.recipient_feishu_user_id == feishu1
    assert row1.deadline_at is not None  # 缺省按设置 learn.assign_deadline_days

    deliveries = await _deliveries(db_session, [row.id for row in rows])
    assert len(deliveries) == 2  # 只有有账号的两个人有卡
    assert all(d.archive_id is None for d in deliveries)
    assert all(d.status == DELIVERY_PENDING for d in deliveries)
    by_recipient = {d.recipient_feishu_user_id: d for d in deliveries}
    assert set(by_recipient) == {feishu1, feishu2}
    delivery = by_recipient[feishu1]
    assert delivery.dedupe_key == learn_assignments.learn_task_key(row1.id, 1)
    assert delivery.payload is not None
    assert delivery.payload["course_title"] == course.title
    assert delivery.payload["assignment_id"] == str(row1.id)

    # 卡内容（纯函数）：标题、级次行、「开始学习」按钮指向工人端任务页
    settings = await load_settings(db_session)
    card = build_card(delivery, None, [], settings)
    assert card["header"]["title"]["content"] == f"学习任务：{course.title}"
    elements = card["body"]["elements"]
    button = elements[-1]
    assert button["behaviors"][0]["default_url"].endswith(
        f"/learn/assignments/{row1.id}"
    )


async def test_assign_skips_unfinished(
    db_session: AsyncSession, shared_session_factory: SessionFactory
) -> None:
    """重复指派：未完成的任务跳过并写明原因；撤回后允许再来一轮（Q9 甲）。"""
    course = await _make_course(db_session)
    employee_no, _feishu = await _make_worker(db_session)

    first = await learn_assignments.assign_course(
        db_session, course=course, employee_nos=[employee_no], operator=Operator.system()
    )
    assert len(first.created) == 1
    second = await learn_assignments.assign_course(
        db_session, course=course, employee_nos=[employee_no], operator=Operator.system()
    )
    assert second.created == []
    assert second.skipped == [
        {"employee_no": employee_no, "reason": "已有未完成的任务"}
    ]

    await learn_assignments.recall_assignment(
        db_session, first.created[0].id, operator=Operator.system()
    )
    third = await learn_assignments.assign_course(
        db_session, course=course, employee_nos=[employee_no], operator=Operator.system()
    )
    assert len(third.created) == 1  # 撤回后可以再指派（新一轮从零开始）


async def test_assign_by_department(
    db_session: AsyncSession, shared_session_factory: SessionFactory
) -> None:
    """按部门指派：只展开该部门的在职员工（部门名归一匹配）。"""
    course = await _make_course(db_session)
    no1, _ = await _make_worker(db_session, department="L2TEST-一号车间")
    no2, _ = await _make_worker(db_session, department="L2TEST-二号车间")

    outcome = await learn_assignments.assign_course(
        db_session,
        course=course,
        employee_nos=[],
        departments=["  L2TEST-一号车间 "],  # 部门名归一（剥空白）后匹配
        operator=Operator.system(),
    )

    assert {row.employee_no for row in outcome.created} == {no1}


async def test_assign_reports_unknown_targets(
    db_session: AsyncSession, shared_session_factory: SessionFactory
) -> None:
    """写错的工号、已离职的人、不存在的部门进 unknown_targets，不静默忽略也不混进 skipped。"""
    course = await _make_course(db_session)
    good_no, _ = await _make_worker(db_session, department="L2TEST-甲车间")
    left_no = await add_hr_employee(
        db_session, department="L2TEST-甲车间", number=f"L2T-{unique_tag()}", status="离职"
    )

    outcome = await learn_assignments.assign_course(
        db_session,
        course=course,
        employee_nos=[good_no, left_no, "L2T-NO-SUCH-404"],
        departments=["L2TEST-甲车间", "L2TEST-不存在车间"],
        operator=Operator.system(),
    )

    assert len(outcome.created) == 1  # 只有在职名单里对得上的人建任务
    assert outcome.skipped == []  # 对不上的不算「跳过」
    unknown_nos = {
        item["employee_no"] for item in outcome.unknown_targets if "employee_no" in item
    }
    unknown_depts = {
        item["department"] for item in outcome.unknown_targets if "department" in item
    }
    assert unknown_nos == {left_no, "L2T-NO-SUCH-404"}  # 已离职与不存在的工号都对不上
    assert unknown_depts == {"L2TEST-不存在车间"}
    assert {
        item["reason"] for item in outcome.unknown_targets
    } == {
        learn_assignments.UNKNOWN_EMPLOYEE_REASON,
        learn_assignments.UNKNOWN_DEPARTMENT_REASON,
    }
    assert "找不到 3" in outcome.as_summary()  # 摘要带上数量（进接口 message 与留痕）

    # 一个都对不上时同样要有结果（此前返回「新建 0，跳过 0」全静默）
    empty = await learn_assignments.assign_course(
        db_session,
        course=course,
        employee_nos=["L2T-NO-SUCH-404"],
        operator=Operator.system(),
    )
    assert empty.created == [] and empty.skipped == []
    assert len(empty.unknown_targets) == 1


async def test_assign_attaches_archive(
    db_session: AsyncSession, shared_session_factory: SessionFactory
) -> None:
    """档案两列：有在建档案就挂、级次对齐；通用课挂当前级；已归档不挂（Q7 甲）。"""
    course = await _make_course(db_session, level_tag="company")
    common_course = await _make_course(db_session, level_tag="common")
    employee_no, _ = await _make_worker(db_session)
    await _make_archive(
        db_session,
        employee_no,
        levels=[("company", LEVEL_PENDING_START), ("department", "待启动")],
    )
    archived_no, _ = await _make_worker(db_session)
    await _make_archive(db_session, archived_no, overall_status=STATUS_ARCHIVED)

    outcome = await learn_assignments.assign_course(
        db_session,
        course=course,
        employee_nos=[employee_no, archived_no],
        operator=Operator.system(),
    )
    linked = next(row for row in outcome.created if row.employee_no == employee_no)
    assert linked.archive_id is not None
    assert linked.archive_level == "company"  # 课程级次直接对齐
    detached = next(row for row in outcome.created if row.employee_no == archived_no)
    assert detached.archive_id is None  # 已归档的档案不挂

    common_outcome = await learn_assignments.assign_course(
        db_session,
        course=common_course,
        employee_nos=[employee_no],
        operator=Operator.system(),
    )
    common_row = common_outcome.created[0]
    assert common_row.archive_id == linked.archive_id
    assert common_row.archive_level == "company"  # 通用课挂档案当前级（还没完成的级）


async def test_common_course_after_all_levels_done_attaches_last_finished_level(
    db_session: AsyncSession, shared_session_factory: SessionFactory
) -> None:
    """三级全部完成后补指派通用课：挂最后完成的一级，不再落 None（否则培训记录、
    门槛、催办、中转表按 archive_level 取数时这条任务会从档案里消失）。"""
    common_course = await _make_course(db_session, level_tag="common")
    employee_no, _ = await _make_worker(db_session)
    archive = await _make_archive(
        db_session,
        employee_no,
        overall_status="待签上岗证",
        levels=[
            ("company", "已完成"),
            ("department", "已完成"),
            ("team", "已完成"),
        ],
    )

    outcome = await learn_assignments.assign_course(
        db_session, course=common_course, employee_nos=[employee_no], operator=Operator.system()
    )
    row = outcome.created[0]
    assert row.archive_id == archive.id
    assert row.archive_level == "team"  # 最后完成的一级

    # 后面的级没建行时：退到最后完成的级（部门）
    employee_no2, _ = await _make_worker(db_session)
    await _make_archive(
        db_session,
        employee_no2,
        levels=[("company", "已完成"), ("department", "已完成")],
    )
    outcome2 = await learn_assignments.assign_course(
        db_session, course=common_course, employee_nos=[employee_no2], operator=Operator.system()
    )
    assert outcome2.created[0].archive_level == "department"


# ── 撤回 / 重置 / 改截止 / 重发卡 ──


async def test_recall_ends_sessions_and_keeps_records(
    db_session: AsyncSession, shared_session_factory: SessionFactory
) -> None:
    """撤回：任务作废、进行中的会话按 recalled 结束；学习记录保留。"""
    course = await _make_course(db_session)
    employee_no, _ = await _make_worker(db_session)
    outcome = await learn_assignments.assign_course(
        db_session, course=course, employee_nos=[employee_no], operator=Operator.system()
    )
    assignment = outcome.created[0]
    assignment.status = "in_progress"
    session = LearnSession(
        assignment_id=assignment.id,
        lesson_id=uuid.uuid4(),
        lesson_version=1,
        employee_no=employee_no,
        session_token=uuid.uuid4().hex,
        started_at=NOW,
    )
    record = LearnStudyRecord(
        employee_no=employee_no,
        assignment_id=assignment.id,
        lesson_id=uuid.uuid4(),
        lesson_version=1,
        study_date=date(2026, 12, 14),
        recorded_seconds=300,
    )
    db_session.add_all([session, record])
    await db_session.flush()

    await learn_assignments.recall_assignment(
        db_session, assignment.id, operator=Operator.system()
    )

    refreshed = await learn_assignments.get_assignment(db_session, assignment.id)
    assert refreshed is not None and refreshed.status == ASSIGNMENT_RECALLED
    ended = (
        await db_session.execute(select(LearnSession).where(LearnSession.id == session.id))
    ).scalar_one()
    assert ended.status == "ended" and ended.end_reason == "recalled"
    kept = (
        await db_session.execute(
            select(LearnStudyRecord).where(LearnStudyRecord.id == record.id)
        )
    ).scalar_one()
    assert kept.recorded_seconds == 300  # 学习记录保留
    events = (
        await db_session.execute(
            select(LearnEvent).where(
                LearnEvent.assignment_id == assignment.id,
                LearnEvent.event_type == "assignment_recalled",
            )
        )
    ).scalars().all()
    assert len(events) == 1


async def test_reset_clears_progress_keeps_records(
    db_session: AsyncSession, shared_session_factory: SessionFactory
) -> None:
    """重置：进度行软删、状态回未开始；学习记录与旧进度行都保留在库（留痕）。"""
    course = await _make_course(db_session)
    employee_no, _ = await _make_worker(db_session)
    outcome = await learn_assignments.assign_course(
        db_session, course=course, employee_nos=[employee_no], operator=Operator.system()
    )
    assignment = outcome.created[0]
    assignment.status = "in_progress"
    progress = LearnLessonProgress(
        assignment_id=assignment.id,
        lesson_id=uuid.uuid4(),
        lesson_version=1,
        studied_seconds=600,
    )
    record = LearnStudyRecord(
        employee_no=employee_no,
        assignment_id=assignment.id,
        lesson_id=progress.lesson_id,
        lesson_version=1,
        study_date=date(2026, 12, 14),
        recorded_seconds=600,
    )
    db_session.add_all([progress, record])
    await db_session.flush()

    await learn_assignments.reset_assignment(
        db_session, assignment.id, operator=Operator.system()
    )

    refreshed = await learn_assignments.get_assignment(db_session, assignment.id)
    assert refreshed is not None and refreshed.status == ASSIGNMENT_NOT_STARTED
    assert refreshed.started_at is None and refreshed.completed_at is None
    cleared = (
        await db_session.execute(
            select(LearnLessonProgress).where(LearnLessonProgress.id == progress.id)
        )
    ).scalar_one()
    assert cleared.is_deleted is True  # 进度清掉（软删）
    kept = (
        await db_session.execute(
            select(LearnStudyRecord).where(LearnStudyRecord.id == record.id)
        )
    ).scalar_one()
    assert kept.is_deleted is False and kept.recorded_seconds == 600  # 学习记录保留


async def test_deadline_and_resend_card(
    db_session: AsyncSession, shared_session_factory: SessionFactory
) -> None:
    """改截止留痕；重发卡版次 +1、新去重键；推送开着（假飞书）时一轮发到收件人。"""
    course = await _make_course(db_session)
    employee_no, feishu_user_id = await _make_worker(db_session)
    outcome = await learn_assignments.assign_course(
        db_session, course=course, employee_nos=[employee_no], operator=Operator.system()
    )
    assignment = outcome.created[0]

    new_deadline = datetime(2027, 1, 15, 23, 59, tzinfo=UTC)
    refreshed = await learn_assignments.set_deadline(
        db_session, assignment.id, new_deadline, operator=Operator.system()
    )
    assert refreshed.deadline_at == new_deadline

    resent = await learn_assignments.resend_card(
        db_session, assignment.id, operator=Operator.system()
    )
    assert resent.card_dedupe_version == 2
    deliveries = await _deliveries(db_session, [assignment.id])
    keys = {d.dedupe_key for d in deliveries}
    assert learn_assignments.learn_task_key(assignment.id, 2) in keys  # 新版次的卡入队

    # 发送一轮（假飞书，推送开关只在用例事务里打开，不产生外部效果）：
    # learn_task 卡无档案也能发；原卡与重发卡都还待发，两张都会发出去
    await upsert_raw_settings(db_session, {"push.enabled": "true"})
    fake = FakeFeishu()
    sender = _make_sender(shared_session_factory, fake)
    stats = await sender.run()
    assert stats.sent == 2
    cards = fake.sent_cards(feishu_user_id)
    assert len(cards) == 2
    assert all("学习任务" in card["header"]["title"]["content"] for card in cards)


async def test_resend_card_blocked_when_completed(
    db_session: AsyncSession, shared_session_factory: SessionFactory
) -> None:
    """已完成的任务不能重发任务卡（与催办同口径 409）——否则工人会收到已学完课程的学习卡。"""
    course = await _make_course(db_session)
    employee_no, _feishu = await _make_worker(db_session)
    outcome = await learn_assignments.assign_course(
        db_session, course=course, employee_nos=[employee_no], operator=Operator.system()
    )
    assignment = outcome.created[0]
    assignment.status = ASSIGNMENT_COMPLETED
    assignment.completed_at = NOW
    await db_session.flush()

    with pytest.raises(AppException) as exc_info:
        await learn_assignments.resend_card(db_session, assignment.id, operator=Operator.system())
    assert exc_info.value.status_code == 409
    assert "已完成" in str(exc_info.value)

    # 卡没多发：版次还是 1，出口表里仍只有最初那张卡
    refreshed = await learn_assignments.get_assignment(db_session, assignment.id)
    assert refreshed is not None and refreshed.card_dedupe_version == 1
    deliveries = await _deliveries(db_session, [assignment.id])
    assert len(deliveries) == 1
    assert deliveries[0].dedupe_key == learn_assignments.learn_task_key(assignment.id, 1)


# ── 列表与详情 ──


async def test_list_and_detail_aggregates(
    db_session: AsyncSession, shared_session_factory: SessionFactory
) -> None:
    """列表带有效时长（只算当前版本进度）与发卡状态；详情按小节展开。"""
    course = await _make_course(db_session)
    lesson = LearnLesson(
        course_id=course.id,
        title="L2TEST-第一课",
        lesson_type="video",
        position=1,
    )
    db_session.add(lesson)
    await db_session.flush()
    employee_no, _ = await _make_worker(db_session)
    outcome = await learn_assignments.assign_course(
        db_session, course=course, employee_nos=[employee_no], operator=Operator.system()
    )
    assignment = outcome.created[0]
    db_session.add(
        LearnLessonProgress(
            assignment_id=assignment.id,
            lesson_id=lesson.id,
            lesson_version=lesson.version,
            studied_seconds=450,
        )
    )
    await db_session.flush()

    rows, total = await learn_assignments.list_assignments(db_session, keyword=course.title)
    assert total == 1
    studied = await learn_assignments.studied_seconds_by_assignment(
        db_session, [assignment.id]
    )
    assert studied[assignment.id] == 450
    cards = await learn_assignments.card_status_by_assignment(db_session, [assignment.id])
    assert cards[assignment.id] == DELIVERY_PENDING

    detail = await learn_assignments.assignment_detail(db_session, assignment.id)
    assert detail is not None
    assert detail["studied_seconds"] == 450
    assert detail["card_status"] == DELIVERY_PENDING
    assert len(detail["lessons"]) == 1
    assert detail["lessons"][0]["title"] == "L2TEST-第一课"
    assert detail["lessons"][0]["studied_seconds"] == 450


# ── API ──


async def test_assign_api_flow(
    db_client: AsyncClient,
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
) -> None:
    """指派 API：建任务、返回跳过与无账号；再指派返回跳过。"""
    course = await _make_course(db_session)
    employee_no, _feishu = await _make_worker(db_session)

    res = await db_client.post(
        "/api/v1/safety/learn/assignments",
        json={"course_id": str(course.id), "employee_nos": [employee_no]},
    )
    assert res.status_code == 200, res.text
    data = res.json()["data"]
    assert data["created"] == 1
    assert data["no_account"] == []

    res = await db_client.post(
        "/api/v1/safety/learn/assignments",
        json={"course_id": str(course.id), "employee_nos": [employee_no]},
    )
    assert res.json()["data"]["skipped"] == [
        {"employee_no": employee_no, "reason": "已有未完成的任务"}
    ]

    res = await db_client.get("/api/v1/safety/learn/assignments")
    assert res.status_code == 200, res.text
    assert res.json()["meta"]["total"] == 1


async def test_assign_api_rejects_draft_course(
    db_client: AsyncClient, db_session: AsyncSession
) -> None:
    course = await _make_course(db_session, published=False)
    res = await db_client.post(
        "/api/v1/safety/learn/assignments",
        json={"course_id": str(course.id), "employee_nos": []},
    )
    assert res.status_code == 422


async def test_assign_api_reports_unknown_targets(
    db_client: AsyncClient, db_session: AsyncSession
) -> None:
    """指派 API：对不上的目标不进 skipped，结构化列表和摘要里的「找不到 N」都带出来。"""
    course = await _make_course(db_session)
    employee_no, _feishu = await _make_worker(db_session)

    res = await db_client.post(
        "/api/v1/safety/learn/assignments",
        json={
            "course_id": str(course.id),
            "employee_nos": [employee_no, "L2T-GHOST-404"],
            "departments": ["L2TEST-幽灵车间"],
        },
    )
    assert res.status_code == 200, res.text
    body = res.json()
    data = body["data"]
    assert data["created"] == 1
    assert data["skipped"] == []  # 对不上的不算跳过
    assert data["no_account"] == []
    assert data["unknown_targets"] == [
        {"employee_no": "L2T-GHOST-404", "reason": data["unknown_targets"][0]["reason"]},
        {"department": "L2TEST-幽灵车间", "reason": data["unknown_targets"][1]["reason"]},
    ]
    assert all(item["reason"] for item in data["unknown_targets"])
    assert "找不到 2" in body["message"]


async def test_resend_card_api_blocked_when_completed(
    db_client: AsyncClient, db_session: AsyncSession
) -> None:
    """重发卡 API：已完成的任务 409（与催办同口径），文案一致。"""
    course = await _make_course(db_session)
    employee_no, _feishu = await _make_worker(db_session)
    outcome = await learn_assignments.assign_course(
        db_session, course=course, employee_nos=[employee_no], operator=Operator.system()
    )
    assignment = outcome.created[0]
    assignment.status = ASSIGNMENT_COMPLETED
    assignment.completed_at = NOW
    await db_session.flush()

    res = await db_client.post(
        f"/api/v1/safety/learn/assignments/{assignment.id}/resend-card"
    )
    assert res.status_code == 409, res.text
    assert "已完成" in res.json()["message"]


async def test_concurrent_assign_skips_by_unique_index(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """同人同课并发指派只建一条：撞「未完成唯一」部分唯一索引按「跳过」记账（P2-4）。

    先查后插挡不住并发窗口——把存在性检查蒙上，直接撞索引验证兜底。
    """
    course = await _make_course(db_session)
    employee_no, _feishu = await _make_worker(db_session)
    first = await learn_assignments.assign_course(
        db_session, course=course, employee_nos=[employee_no], operator=Operator.system()
    )
    assert len(first.created) == 1

    async def _pretend_not_exists(
        db: AsyncSession, employee_no: str, course_id: uuid.UUID
    ) -> LearnAssignment | None:
        return None

    monkeypatch.setattr(learn_assignments, "_find_open_assignment", _pretend_not_exists)
    second = await learn_assignments.assign_course(
        db_session, course=course, employee_nos=[employee_no], operator=Operator.system()
    )
    assert second.created == []
    assert second.skipped == [{"employee_no": employee_no, "reason": "已有未完成的任务"}]
    rows = (
        (await db_session.execute(
            select(LearnAssignment).where(
                LearnAssignment.employee_no == employee_no,
                LearnAssignment.course_id == course.id,
                LearnAssignment.is_deleted.is_(False),
            )
        )).scalars().all()
    )
    assert len(rows) == 1


# ── L3 验收整改回归（第零节）──


async def test_reset_blocked_when_another_open_round_exists(
    db_session: AsyncSession, shared_session_factory: SessionFactory
) -> None:
    """重置撞「未完成唯一」索引前先 409（L3 验收 P2-2）：同人同课还有另一轮未完成时不能重置。"""
    course = await _make_course(db_session)
    employee_no, _feishu = await _make_worker(db_session)
    first = (
        await learn_assignments.assign_course(
            db_session, course=course, employee_nos=[employee_no], operator=Operator.system()
        )
    ).created[0]
    first.status = ASSIGNMENT_COMPLETED  # 第一轮学完
    first.completed_at = NOW
    await db_session.flush()
    second = (
        await learn_assignments.assign_course(
            db_session, course=course, employee_nos=[employee_no], operator=Operator.system()
        )
    ).created[0]
    assert second.status == ASSIGNMENT_NOT_STARTED

    with pytest.raises(AppException) as exc_info:
        await learn_assignments.reset_assignment(db_session, first.id, operator=Operator.system())
    assert "另一轮未完成" in str(exc_info.value)

    # 另一轮撤回后：重置放行，状态回未开始
    await learn_assignments.recall_assignment(db_session, second.id, operator=Operator.system())
    await learn_assignments.reset_assignment(db_session, first.id, operator=Operator.system())
    await db_session.flush()
    refreshed = (
        await db_session.execute(
            select(LearnAssignment)
            .where(LearnAssignment.id == first.id)
            .execution_options(populate_existing=True)
        )
    ).scalar_one()
    assert refreshed.status == ASSIGNMENT_NOT_STARTED


async def test_learn_task_card_enqueues_with_archive_id(
    db_session: AsyncSession, shared_session_factory: SessionFactory
) -> None:
    """挂档案的任务把档案 id 带进出口表（L3 验收 P2-3）：发卡轮的灰度判断靠它。"""
    course = await _make_course(db_session)
    employee_no, feishu = await _make_worker(db_session)
    archive = await _make_archive(db_session, employee_no)
    outcome = await learn_assignments.assign_course(
        db_session, course=course, employee_nos=[employee_no], operator=Operator.system()
    )
    assert len(outcome.created) == 1
    deliveries = await _deliveries(db_session, [row.id for row in outcome.created])
    assert len(deliveries) == 1
    assert deliveries[0].archive_id == archive.id
    assert deliveries[0].recipient_feishu_user_id == feishu

    # 没挂档案的任务（人没有在建档案）照旧 archive_id=None
    no_archive_no, no_archive_feishu = await _make_worker(db_session)
    outcome2 = await learn_assignments.assign_course(
        db_session, course=course, employee_nos=[no_archive_no], operator=Operator.system()
    )
    deliveries2 = await _deliveries(db_session, [row.id for row in outcome2.created])
    assert len(deliveries2) == 1
    assert deliveries2[0].archive_id is None
    assert deliveries2[0].recipient_feishu_user_id == no_archive_feishu


async def test_learn_task_card_deferred_when_department_not_in_graylist(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
) -> None:
    """部门不在灰度名单：学习任务卡被推迟（L3 验收 P2-3 死代码的回归用例）。

    发卡轮用自己的会话读库——灰度名单必须**真提交**才可见；提交会落进真实
    库，测试结束后恢复原值，不能污染 `test_manual_trigger_endpoint` 这类
    「按库里配置断言」的用例（P2-5 隔离的设置键版本）。
    """
    original_gray = (await load_raw_settings(db_session)).get(
        "archive.gray_departments", ""
    )
    course = await _make_course(db_session)
    employee_no, feishu = await _make_worker(db_session)
    await _make_archive(db_session, employee_no)
    await learn_assignments.assign_course(
        db_session, course=course, employee_nos=[employee_no], operator=Operator.system()
    )
    await db_session.commit()

    # 推送开着，但灰度名单只有别的部门：任务卡留在队列里
    await enable_push(db_session, "L2TEST-别的车间")
    fake = FakeFeishu()
    stats = await _make_sender(shared_session_factory, fake).run()
    assert stats.deferred == 1 and stats.sent == 0
    assert all(message["receive_id"] != feishu for message in fake.messages.values())

    # 部门进了灰度名单：卡发出
    await enable_push(db_session, "L2TEST-车间")
    fake2 = FakeFeishu()
    stats2 = await _make_sender(shared_session_factory, fake2).run()
    assert stats2.sent == 1
    assert any(message["receive_id"] == feishu for message in fake2.messages.values())

    # 恢复库里的灰度名单（commit 型写入的清理）
    await upsert_raw_settings(
        db_session, {"archive.gray_departments": original_gray}
    )
    await db_session.commit()


async def test_by_level_deadline_follows_last_training_day(
    db_session: AsyncSession, shared_session_factory: SessionFactory
) -> None:
    """自动指派的截止时间＝该级最后一个选中培训日 23:59:59（L3 验收 P2-8 甲）。"""
    await _make_course(db_session)
    employee_no, _feishu = await _make_worker(db_session)
    archive = await _make_archive(
        db_session, employee_no, levels=[("company", "待确认时间")]
    )
    row = (
        await db_session.execute(
            select(TrainingLevelProgress).where(
                TrainingLevelProgress.archive_id == archive.id,
                TrainingLevelProgress.level_code == "company",
            )
        )
    ).scalar_one()
    row.scheduled_dates = ["2026-12-18", "2026-12-20"]
    await db_session.flush()

    summary = await learn_auto_assign.auto_assign_for_level(
        db_session, archive=archive, level_code="company", at=NOW
    )
    assert summary is not None and len(summary.created) == 1
    await db_session.flush()
    task = (
        await db_session.execute(
            select(LearnAssignment)
            .where(LearnAssignment.id == summary.created[0].id)
            .execution_options(populate_existing=True)
        )
    ).scalar_one()
    assert task.deadline_at == datetime(2026, 12, 20, 23, 59, 59, tzinfo=APP_TZ)

    # 这一级没有选中培训日时退回默认天数
    employee_no2, _feishu2 = await _make_worker(db_session)
    archive2 = await _make_archive(
        db_session, employee_no2, levels=[("company", "待启动")]
    )
    summary2 = await learn_auto_assign.auto_assign_for_level(
        db_session, archive=archive2, level_code="company", at=NOW
    )
    assert summary2 is not None and len(summary2.created) == 1
    task2 = (
        await db_session.execute(
            select(LearnAssignment)
            .where(LearnAssignment.id == summary2.created[0].id)
            .execution_options(populate_existing=True)
        )
    ).scalar_one()
    settings = await load_settings(db_session)
    assert settings.learn_assign_deadline_days == 14
    # 缺省期限按真实时钟 now()+14 天算（不是测试常量 NOW），容差给足
    assert task2.deadline_at is not None
    expected = datetime.now(UTC) + timedelta(days=settings.learn_assign_deadline_days)
    assert abs((task2.deadline_at - expected).total_seconds()) < 120


async def test_confirmed_dates_sync_deadlines_of_by_level_tasks(
    db_session: AsyncSession, shared_session_factory: SessionFactory
) -> None:
    """培训师确认/改期后：该级 by_level 任务的截止时间同步更新；手工指派的不动（P2-8 甲）。"""
    await _make_course(db_session)  # 自动指派的公司级必修课
    elective = await _make_course(db_session)
    elective.is_required = False  # 手工指派用的选修课
    await db_session.flush()
    employee_no, _feishu = await _make_worker(db_session)
    archive = await _make_archive(
        db_session, employee_no, levels=[("company", "待确认时间")]
    )
    row = (
        await db_session.execute(
            select(TrainingLevelProgress).where(
                TrainingLevelProgress.archive_id == archive.id,
                TrainingLevelProgress.level_code == "company",
            )
        )
    ).scalar_one()
    row.scheduled_dates = ["2026-12-18", "2026-12-20"]
    await db_session.flush()

    auto = await learn_auto_assign.auto_assign_for_level(
        db_session, archive=archive, level_code="company", at=NOW
    )
    assert auto is not None and len(auto.created) == 1
    manual = (
        await learn_assignments.assign_course(
            db_session, course=elective, employee_nos=[employee_no], operator=Operator.system()
        )
    ).created[0]
    manual_deadline = manual.deadline_at
    await db_session.flush()

    # 培训师改期确认：公司级选中日改成 12-22
    levels = list(
        (
            await db_session.execute(
                select(TrainingLevelProgress).where(
                    TrainingLevelProgress.archive_id == archive.id,
                    TrainingLevelProgress.is_deleted.is_(False),
                )
            )
        ).scalars()
    )
    await apply_confirmed_dates(
        db_session,
        archive,
        row,
        levels,
        [date(2026, 12, 22)],
        operator=Operator.system(),
        at=NOW,
    )
    await db_session.flush()
    refreshed_auto = (
        await db_session.execute(
            select(LearnAssignment)
            .where(LearnAssignment.id == auto.created[0].id)
            .execution_options(populate_existing=True)
        )
    ).scalar_one()
    refreshed_manual = (
        await db_session.execute(
            select(LearnAssignment)
            .where(LearnAssignment.id == manual.id)
            .execution_options(populate_existing=True)
        )
    ).scalar_one()
    assert refreshed_auto.deadline_at == datetime(2026, 12, 22, 23, 59, 59, tzinfo=APP_TZ)
    assert refreshed_manual.deadline_at == manual_deadline  # 手工指派的不被自动改


async def test_by_level_recalls_stale_task_on_dead_archive(
    db_session: AsyncSession, shared_session_factory: SessionFactory
) -> None:
    """旧档案（已终止）上还挂着未完成任务时，不挡新档案的自动指派：旧任务自动撤回（第零节小项）。"""
    course = await _make_course(db_session)
    employee_no, _feishu = await _make_worker(db_session)
    old_archive = await _make_archive(db_session, employee_no)
    stale = (
        await learn_assignments.assign_course(
            db_session, course=course, employee_nos=[employee_no], operator=Operator.system()
        )
    ).created[0]
    assert stale.archive_id == old_archive.id
    # 旧档案软删后同一工号重建档案（唯一索引只对未删除行生效）——
    # 旧档案上还挂着的未完成任务成了遗留
    old_archive.is_deleted = True
    await db_session.flush()

    new_archive = await _make_archive(db_session, employee_no)
    summary = await learn_auto_assign.auto_assign_for_level(
        db_session, archive=new_archive, level_code="company", at=NOW
    )
    assert summary is not None and len(summary.created) == 1
    await db_session.flush()
    refreshed_stale = (
        await db_session.execute(
            select(LearnAssignment)
            .where(LearnAssignment.id == stale.id)
            .execution_options(populate_existing=True)
        )
    ).scalar_one()
    assert refreshed_stale.status == ASSIGNMENT_RECALLED
    new_task = (
        await db_session.execute(
            select(LearnAssignment)
            .where(LearnAssignment.id == summary.created[0].id)
            .execution_options(populate_existing=True)
        )
    ).scalar_one()
    assert new_task.status == ASSIGNMENT_NOT_STARTED
    assert new_task.archive_id == new_archive.id

