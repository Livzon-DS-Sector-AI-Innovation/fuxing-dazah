"""L2-04/05/06/07：会话与计时、随机验证、教材阅读、完成与汇总。

时间只由服务器记——跳看、倍速、断网补报、切后台、两台设备逐条有断言。
服务层用例直接传时刻（假时钟），路由层用例不依赖时刻。测试数据 L2TEST-。
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.time import APP_TZ
from app.modules.safety.constants import (
    ASSIGNMENT_COMPLETED,
    EVENT_COURSE_COMPLETED,
    MEDIA_READY,
)
from app.modules.safety.models import (
    LearnAssignment,
    LearnCourse,
    LearnEvent,
    LearnLesson,
    LearnLessonProgress,
    LearnMedia,
    LearnSession,
    LearnStudyRecord,
)
from app.modules.safety.repository import upsert_raw_settings
from app.modules.safety.service import learn_assignments, learn_sessions, learn_timing
from app.modules.safety.service.change_log import Operator
from app.modules.safety.service.config import load_settings
from tests.modules.safety.conftest import SessionFactory, add_hr_employee

START = datetime(2026, 12, 14, 8, 0, 0, tzinfo=UTC)


def _tick(moment: datetime, seconds: float) -> datetime:
    return moment + timedelta(seconds=seconds)


async def _ready_media(db: AsyncSession, *, duration: float, page_count: int | None, media_type: str) -> LearnMedia:
    media_id = uuid.uuid4()
    extension = "mp4" if media_type == "video" else "pdf"
    media = LearnMedia(
        id=media_id,
        media_type=media_type,
        original_filename=f"L2TEST-{media_id.hex[:6]}.{extension}",
        extension=extension,
        content_type="video/mp4" if media_type == "video" else "application/pdf",
        size_bytes=1024,
        sha256="d" * 64,
        original_key=f"learn/{media_id}/original.{extension}",
        processed_key=f"learn/{media_id}/video.mp4" if media_type == "video" else None,
        processed_sha256="d" * 64 if media_type == "video" else None,
        duration_seconds=duration,
        page_count=page_count,
        status=MEDIA_READY,
    )
    db.add(media)
    await db.flush()
    return media


async def _course_with_lessons(
    db: AsyncSession,
    *,
    video_count: int = 1,
    doc_count: int = 0,
    duration: float = 600.0,
) -> tuple[LearnCourse, list[LearnLesson]]:  # noqa: ANN201
    course = LearnCourse(
        title=f"L2TEST-课{uuid.uuid4().hex[:6]}", level_tag="company", is_required=True,
        status="published",
    )
    db.add(course)
    await db.flush()
    lessons: list[LearnLesson] = []
    for index in range(video_count):
        media = await _ready_media(db, duration=duration, page_count=None, media_type="video")
        lesson = LearnLesson(
            course_id=course.id,
            title=f"L2TEST-视频{index + 1}",
            lesson_type="video",
            media_id=media.id,
            position=len(lessons) + 1,
        )
        db.add(lesson)
        lessons.append(lesson)
    for index in range(doc_count):
        media = await _ready_media(db, duration=0, page_count=3, media_type="doc")
        lesson = LearnLesson(
            course_id=course.id,
            title=f"L2TEST-教材{index + 1}",
            lesson_type="doc",
            media_id=media.id,
            position=len(lessons) + 1,
        )
        db.add(lesson)
        lessons.append(lesson)
    await db.flush()
    return course, lessons


async def _assign(db: AsyncSession, course: LearnCourse) -> LearnAssignment:
    employee_no = await add_hr_employee(
        db, department="L2TEST-车间", number=f"L2T-{uuid.uuid4().hex[:8]}",
        name=f"L2TEST-{uuid.uuid4().hex[:6]}",
    )
    from tests.modules.safety.conftest import add_identity_user

    await add_identity_user(
        db, name=f"L2TEST-{employee_no}", employee_no=employee_no, department="L2TEST-车间"
    )
    outcome = await learn_assignments.assign_course(
        db, course=course, employee_nos=[employee_no], operator=Operator.system()
    )
    return outcome.created[0]


async def _start(
    db: AsyncSession, assignment: LearnAssignment, lesson: LearnLesson, moment: datetime = START
) -> dict[str, Any]:
    settings = await load_settings(db)
    return await learn_sessions.start_session(
        db,
        employee_no=assignment.employee_no,
        assignment_id=assignment.id,
        lesson_id=lesson.id,
        settings=settings,
        moment=moment,
    )


# ── 计时纯函数（表驱动）──


def test_video_tick_table() -> None:
    # 正常推进：记满推进量
    tick = learn_timing.video_tick(boundary=0, position=15, elapsed_seconds=15, wall_total=15,
                                   recorded_total=0, daily_remaining=3600)
    assert (tick.recorded_seconds, tick.abnormal, tick.rewatch) == (15.0, False, False)
    assert tick.new_position == 15.0
    # 回看：不记，不算异常
    tick = learn_timing.video_tick(boundary=100, position=40, elapsed_seconds=15, wall_total=60,
                                   recorded_total=45, daily_remaining=3600)
    assert (tick.recorded_seconds, tick.rewatch, tick.abnormal) == (0.0, True, False)
    # 跳看：越过允许值 2 秒以上 → 弹回
    tick = learn_timing.video_tick(boundary=0, position=600, elapsed_seconds=15, wall_total=15,
                                   recorded_total=0, daily_remaining=3600)
    assert (tick.recorded_seconds, tick.abnormal) == (0.0, True)
    # 断网补报：位置推 300、间隔 300 → 只记 60（单次上限）
    tick = learn_timing.video_tick(boundary=0, position=300, elapsed_seconds=300, wall_total=300,
                                   recorded_total=0, daily_remaining=36000)
    assert tick.recorded_seconds == 60.0
    # 单日余额压到 0：不记
    tick = learn_timing.video_tick(boundary=0, position=15, elapsed_seconds=15, wall_total=15,
                                   recorded_total=0, daily_remaining=0)
    assert tick.recorded_seconds == 0.0


def test_doc_tick_table() -> None:
    # 停在同一页：每页 180 秒封顶（基数由调用方按小节版本＋页码累计，翻页/重开不清零）
    first = learn_timing.doc_tick(page_recorded=0, elapsed_seconds=60,
                                  wall_total=60, recorded_total=0, daily_remaining=36000)
    assert (first.recorded_seconds, first.new_page_recorded) == (60.0, 60.0)
    third = learn_timing.doc_tick(page_recorded=170, elapsed_seconds=60,
                                  wall_total=230, recorded_total=170, daily_remaining=36000)
    assert third.recorded_seconds == 10.0  # 180 - 170
    assert third.new_page_recorded == 180.0
    fourth = learn_timing.doc_tick(page_recorded=180, elapsed_seconds=60,
                                   wall_total=290, recorded_total=180, daily_remaining=36000)
    assert fourth.recorded_seconds == 0.0  # 这页记满了
    # 回到上一页：基数还在（map 里带回该页的累计值），接着封顶，不重新计
    revisit = learn_timing.doc_tick(page_recorded=175.0, elapsed_seconds=30,
                                    wall_total=350, recorded_total=250, daily_remaining=36000)
    assert (revisit.recorded_seconds, revisit.new_page_recorded) == (5.0, 180.0)


def test_challenge_threshold_random_window() -> None:
    assert learn_timing.challenge_threshold(10, roll=0) == 600.0
    assert learn_timing.challenge_threshold(10, roll=-0.25) == 450.0
    assert learn_timing.challenge_threshold(10, roll=0.25) == 750.0


# ── 服务层：计时 ──


async def test_heartbeat_records_real_time(
    db_session: AsyncSession, shared_session_factory: SessionFactory
) -> None:
    """正常看 10 分钟记 10 分钟。"""
    course, lessons = await _course_with_lessons(db_session, video_count=1)
    assignment = await _assign(db_session, course)
    view = await _start(db_session, assignment, lessons[0])
    settings = await load_settings(db_session)
    session_row = (
        await db_session.execute(
            select(LearnSession).where(LearnSession.session_token == view["session_token"])
        )
    ).scalar_one()
    session_row.challenge_threshold_seconds = None  # 本用例专测计时，不发验证
    await db_session.flush()

    moment = START
    position = 0.0
    for _ in range(40):  # 40 × 15 秒 = 10 分钟
        moment = _tick(moment, 15)
        position += 15
        outcome = await learn_sessions.heartbeat(
            db_session, employee_no=assignment.employee_no, token=view["session_token"],
            position=position, page=None, settings=settings, moment=moment,
        )
        await db_session.flush()
    assert outcome.recorded_seconds == 15.0
    row = (
        await db_session.execute(
            select(LearnSession).where(LearnSession.session_token == view["session_token"])
        )
    ).scalar_one()
    assert row.recorded_seconds == 600
    progress = (
        await db_session.execute(
            select(LearnLessonProgress).where(
                LearnLessonProgress.assignment_id == assignment.id
            )
        )
    ).scalar_one()
    assert progress.studied_seconds == 600
    records = (
        await db_session.execute(
            select(LearnStudyRecord).where(
                LearnStudyRecord.assignment_id == assignment.id
            )
        )
    ).scalars().all()
    assert sum(r.recorded_seconds for r in records) == 600


async def test_seek_bounces_and_records_nothing(
    db_session: AsyncSession, shared_session_factory: SessionFactory
) -> None:
    """跳着看：这一次不记、标异常（前端弹回）、留事件。"""
    course, lessons = await _course_with_lessons(db_session, video_count=1)
    assignment = await _assign(db_session, course)
    view = await _start(db_session, assignment, lessons[0])
    settings = await load_settings(db_session)

    moment = _tick(START, 15)
    outcome = await learn_sessions.heartbeat(
        db_session, employee_no=assignment.employee_no, token=view["session_token"],
        position=15, page=None, settings=settings, moment=moment,
    )
    await db_session.flush()
    assert outcome.recorded_seconds == 15.0

    moment = _tick(moment, 15)
    outcome = await learn_sessions.heartbeat(
        db_session, employee_no=assignment.employee_no, token=view["session_token"],
        position=15 + 600, page=None, settings=settings, moment=moment,  # 跳 600 秒
    )
    assert outcome.recorded_seconds == 0.0 and outcome.abnormal is True
    events = (
        await db_session.execute(
            select(LearnEvent).where(
                LearnEvent.session_id.isnot(None), LearnEvent.event_type == "abnormal_seek"
            )
        )
    ).scalars().all()
    assert len(events) == 1
    row = (
        await db_session.execute(
            select(LearnSession).where(LearnSession.session_token == view["session_token"])
        )
    ).scalar_one()
    assert row.recorded_seconds == 15  # 分界线停在已看位置


async def test_double_speed_capped_by_wall_clock(
    db_session: AsyncSession, shared_session_factory: SessionFactory
) -> None:
    """2 倍速看 10 分钟：会话累计不超过墙钟 × 1.05。"""
    course, lessons = await _course_with_lessons(db_session, video_count=1, duration=3600.0)
    assignment = await _assign(db_session, course)
    view = await _start(db_session, assignment, lessons[0])
    settings = await load_settings(db_session)

    moment = START
    position = 0.0
    for _ in range(40):  # 真实 10 分钟，位置每 15 秒推 30 秒（2 倍速）
        moment = _tick(moment, 15)
        position += 30
        _outcome = await learn_sessions.heartbeat(
            db_session, employee_no=assignment.employee_no, token=view["session_token"],
            position=position, page=None, settings=settings, moment=moment,
        )
        await db_session.flush()
    row = (
        await db_session.execute(
            select(LearnSession).where(LearnSession.session_token == view["session_token"])
        )
    ).scalar_one()
    assert row.recorded_seconds <= 630  # 10 分钟 × 1.05


async def test_offline_catchup_records_at_most_60(
    db_session: AsyncSession, shared_session_factory: SessionFactory
) -> None:
    """断网 5 分钟后补报只记 60 秒。"""
    course, lessons = await _course_with_lessons(db_session, video_count=1)
    assignment = await _assign(db_session, course)
    view = await _start(db_session, assignment, lessons[0])
    settings = await load_settings(db_session)

    moment = _tick(START, 300)
    outcome = await learn_sessions.heartbeat(
        db_session, employee_no=assignment.employee_no, token=view["session_token"],
        position=300, page=None, settings=settings, moment=moment,
    )
    assert outcome.recorded_seconds == 60.0


async def test_background_pause_records_nothing(
    db_session: AsyncSession, shared_session_factory: SessionFactory
) -> None:
    """切后台 10 分钟回来（位置停在分界线）：不多记。"""
    course, lessons = await _course_with_lessons(db_session, video_count=1)
    assignment = await _assign(db_session, course)
    view = await _start(db_session, assignment, lessons[0])
    settings = await load_settings(db_session)

    moment = _tick(START, 15)
    outcome = await learn_sessions.heartbeat(
        db_session, employee_no=assignment.employee_no, token=view["session_token"],
        position=15, page=None, settings=settings, moment=moment,
    )
    assert outcome.recorded_seconds == 15.0
    moment = _tick(moment, 600)  # 切后台 10 分钟
    outcome = await learn_sessions.heartbeat(
        db_session, employee_no=assignment.employee_no, token=view["session_token"],
        position=15, page=None, settings=settings, moment=moment,  # 回来对齐分界线
    )
    assert outcome.recorded_seconds == 0.0
    row = (
        await db_session.execute(
            select(LearnSession).where(LearnSession.session_token == view["session_token"])
        )
    ).scalar_one()
    assert row.recorded_seconds == 15


async def test_two_devices_preempt(
    db_session: AsyncSession, shared_session_factory: SessionFactory
) -> None:
    """两台设备同时学：新会话顶掉旧会话，旧端心跳 409。"""
    course, lessons = await _course_with_lessons(db_session, video_count=1)
    assignment = await _assign(db_session, course)
    first = await _start(db_session, assignment, lessons[0])
    second = await _start(db_session, assignment, lessons[0], moment=_tick(START, 30))
    assert first["session_token"] != second["session_token"]
    settings = await load_settings(db_session)

    outcome = await learn_sessions.heartbeat(
        db_session, employee_no=assignment.employee_no, token=first["session_token"],
        position=15, page=None, settings=settings, moment=_tick(START, 45),
    )
    assert outcome.status_code == 409
    row = (
        await db_session.execute(
            select(LearnSession).where(LearnSession.session_token == first["session_token"])
        )
    ).scalar_one()
    assert row.end_reason == "preempted"


async def test_daily_cap(
    db_session: AsyncSession, shared_session_factory: SessionFactory
) -> None:
    """单日上限：超过 learn_daily_hour_cap 的部分不记。"""
    await upsert_raw_settings(db_session, {"learn.daily_hour_cap": "1"})
    course, lessons = await _course_with_lessons(db_session, video_count=1, duration=7200.0)
    assignment = await _assign(db_session, course)
    view = await _start(db_session, assignment, lessons[0])
    settings = await load_settings(db_session)
    session_row = (
        await db_session.execute(
            select(LearnSession).where(LearnSession.session_token == view["session_token"])
        )
    ).scalar_one()
    session_row.challenge_threshold_seconds = None  # 本用例不验证，专测单日上限
    await db_session.flush()

    moment = START
    position = 0.0
    for _ in range(260):  # 65 分钟，超过 1 小时上限
        moment = _tick(moment, 15)
        position += 15
        _outcome = await learn_sessions.heartbeat(
            db_session, employee_no=assignment.employee_no, token=view["session_token"],
            position=position, page=None, settings=settings, moment=moment,
        )
        await db_session.flush()
    row = (
        await db_session.execute(
            select(LearnSession).where(LearnSession.session_token == view["session_token"])
        )
    ).scalar_one()
    assert row.recorded_seconds <= 3600
    capped = (
        await db_session.execute(
            select(LearnEvent).where(LearnEvent.event_type == "daily_cap_reached")
        )
    ).scalars().all()
    assert capped  # 留了「单日上限」事件


# ── 顺序解锁 / 完成 ──


async def test_sequence_unlock_and_completion(
    db_session: AsyncSession, shared_session_factory: SessionFactory
) -> None:
    """前一节学完才能学下一节；视频分界线到片尾判学完；课程学完任务完成。"""
    course, lessons = await _course_with_lessons(db_session, video_count=2, duration=20.0)
    assignment = await _assign(db_session, course)

    with pytest.raises(Exception) as exc_info:
        await _start(db_session, assignment, lessons[1])
    assert "先学完" in str(exc_info.value)

    view = await _start(db_session, assignment, lessons[0])
    settings = await load_settings(db_session)
    moment = _tick(START, 15)
    await learn_sessions.heartbeat(
        db_session, employee_no=assignment.employee_no, token=view["session_token"],
        position=15, page=None, settings=settings, moment=moment,  # 到片尾容差内（20 秒片）
    )
    await db_session.flush()
    progress1 = (
        await db_session.execute(
            select(LearnLessonProgress).where(
                LearnLessonProgress.lesson_id == lessons[0].id
            )
        )
    ).scalar_one()
    assert progress1.completed is True
    # 第一节完成 → 第二节解锁
    second = await _start(db_session, assignment, lessons[1], moment=_tick(moment, 15))
    assert second["review_mode"] is False
    await learn_sessions.heartbeat(
        db_session, employee_no=assignment.employee_no, token=second["session_token"],
        position=30, page=None, settings=settings, moment=_tick(moment, 45),  # 间隔 30 秒，推进 30 秒
    )
    await db_session.flush()
    refreshed = await learn_assignments.get_assignment(db_session, assignment.id)
    assert refreshed is not None and refreshed.status == ASSIGNMENT_COMPLETED
    events = (
        await db_session.execute(
            select(LearnEvent).where(LearnEvent.event_type == EVENT_COURSE_COMPLETED)
        )
    ).scalars().all()
    assert len(events) == 1


async def test_review_mode_no_credit(
    db_session: AsyncSession, shared_session_factory: SessionFactory
) -> None:
    """学完的小节回看：复习模式，不重复计时。"""
    course, lessons = await _course_with_lessons(db_session, video_count=1, duration=20.0)
    assignment = await _assign(db_session, course)
    view = await _start(db_session, assignment, lessons[0])
    settings = await load_settings(db_session)
    await learn_sessions.heartbeat(
        db_session, employee_no=assignment.employee_no, token=view["session_token"],
        position=15, page=None, settings=settings, moment=_tick(START, 15),
    )
    await db_session.flush()
    again = await _start(db_session, assignment, lessons[0], moment=_tick(START, 60))
    assert again["review_mode"] is True
    outcome = await learn_sessions.heartbeat(
        db_session, employee_no=assignment.employee_no, token=again["session_token"],
        position=30, page=None, settings=settings, moment=_tick(START, 75),
    )
    assert outcome.recorded_seconds == 0.0 and outcome.lesson_completed is True


async def test_overdue_still_learnable(
    db_session: AsyncSession, shared_session_factory: SessionFactory
) -> None:
    """过了截止时间还能学；完成时标「逾期完成」。"""
    course, lessons = await _course_with_lessons(db_session, video_count=1, duration=20.0)
    assignment = await _assign(db_session, course)
    assignment.deadline_at = START - timedelta(days=1)  # 昨天就到期了
    await db_session.flush()

    view = await _start(db_session, assignment, lessons[0])
    settings = await load_settings(db_session)
    await learn_sessions.heartbeat(
        db_session, employee_no=assignment.employee_no, token=view["session_token"],
        position=15, page=None, settings=settings, moment=_tick(START, 15),
    )
    await db_session.flush()
    refreshed = await learn_assignments.get_assignment(db_session, assignment.id)
    assert refreshed is not None and refreshed.status == ASSIGNMENT_COMPLETED
    late = (
        await db_session.execute(
            select(LearnEvent).where(LearnEvent.event_type == "late_completion")
        )
    ).scalars().all()
    assert len(late) == 1


# ── 随机验证（L2-05）──


async def test_challenge_flow(
    db_session: AsyncSession, shared_session_factory: SessionFactory
) -> None:
    """到点发出验证；等验证不计时；通过后继续；超时暂停、恢复不补记。"""
    course, lessons = await _course_with_lessons(db_session, video_count=1, duration=7200.0)
    assignment = await _assign(db_session, course)
    view = await _start(db_session, assignment, lessons[0])
    settings = await load_settings(db_session)
    row = (
        await db_session.execute(
            select(LearnSession).where(LearnSession.session_token == view["session_token"])
        )
    ).scalar_one()
    row.challenge_threshold_seconds = 30.0  # 30 秒有效时长就验证

    moment = _tick(START, 15)
    await learn_sessions.heartbeat(
        db_session, employee_no=assignment.employee_no, token=view["session_token"],
        position=15, page=None, settings=settings, moment=moment,
    )
    await db_session.flush()
    moment = _tick(moment, 15)
    outcome = await learn_sessions.heartbeat(
        db_session, employee_no=assignment.employee_no, token=view["session_token"],
        position=30, page=None, settings=settings, moment=moment,
    )
    await db_session.flush()
    assert outcome.challenge is not None  # 累计有效时长到阈值（30 秒）→ 到点发出
    assert outcome.session_status == "awaiting_challenge"
    assert outcome.recorded_seconds == 15.0  # 发出前的那段照记
    # 载荷带类型：前端据此分流点按/人脸遮罩（L4 验收 P1-1——缺了它两个遮罩都不渲染）
    assert outcome.challenge["challenge_type"] == "tap"
    assert set(outcome.challenge) == {"challenge_id", "remaining_seconds", "challenge_type"}

    # 等验证期间：不计时；409 里把当前验证带回去（漏掉发出那一拍时能补出遮罩）
    moment = _tick(moment, 15)
    outcome = await learn_sessions.heartbeat(
        db_session, employee_no=assignment.employee_no, token=view["session_token"],
        position=45, page=None, settings=settings, moment=moment,
    )
    assert outcome.status_code == 409 and outcome.recorded_seconds == 0.0
    assert outcome.challenge is not None and outcome.challenge["challenge_type"] == "tap"
    assert outcome.challenge["challenge_id"] == str(row.challenge_id)

    # 通过：回到进行中；等验证的时间不记（位置还是 30，分界线 15）
    pending = (
        await db_session.execute(
            select(LearnSession).where(LearnSession.session_token == view["session_token"])
        )
    ).scalar_one()
    assert pending.challenge_id is not None
    passed = await learn_sessions.pass_challenge(
        db_session, employee_no=assignment.employee_no,
        challenge_id=pending.challenge_id,
        settings=settings, moment=_tick(moment, 10),
    )
    assert passed.status_code == 200 and passed.status == "active"
    outcome = await learn_sessions.heartbeat(
        db_session, employee_no=assignment.employee_no, token=view["session_token"],
        position=45, page=None, settings=settings, moment=_tick(moment, 25),
    )
    assert outcome.recorded_seconds == 15.0  # 恢复后照常记，等待段没有补记


async def test_challenge_timeout_pauses_and_resume_no_backfill(
    db_session: AsyncSession, shared_session_factory: SessionFactory
) -> None:
    """验证超时转暂停；恢复不补记。"""
    course, lessons = await _course_with_lessons(db_session, video_count=1, duration=7200.0)
    assignment = await _assign(db_session, course)
    view = await _start(db_session, assignment, lessons[0])
    settings = await load_settings(db_session)
    session_row = (
        await db_session.execute(
            select(LearnSession).where(LearnSession.session_token == view["session_token"])
        )
    ).scalar_one()
    session_row.challenge_threshold_seconds = 1.0  # 下一次心跳就验证
    await db_session.flush()

    moment = _tick(START, 15)
    outcome = await learn_sessions.heartbeat(
        db_session, employee_no=assignment.employee_no, token=view["session_token"],
        position=15, page=None, settings=settings, moment=moment,
    )
    assert outcome.challenge is not None
    challenge_id = (
        await db_session.execute(
            select(LearnSession).where(LearnSession.session_token == view["session_token"])
        )
    ).scalar_one().challenge_id
    assert challenge_id is not None

    # 超时后才点通过：转暂停并以 409 返回——不抛异常（抛了生产事务会把暂停一起回滚，
    # L4 验收 P1-5），暂停要真的写在会话行上
    late_moment = moment + timedelta(seconds=91)
    late = await learn_sessions.pass_challenge(
        db_session, employee_no=assignment.employee_no,
        challenge_id=challenge_id, settings=settings, moment=late_moment,
    )
    assert late.status_code == 409 and "超时" in (late.message or "")
    await db_session.flush()
    paused_row = (
        await db_session.execute(
            select(LearnSession)
            .where(LearnSession.session_token == view["session_token"])
            .execution_options(populate_existing=True)
        )
    ).scalar_one()
    assert paused_row.status == "paused"
    assert paused_row.challenge_timeout == 1
    assert paused_row.challenge_id is None

    # 心跳看到超时也转暂停（409 提示继续学习）
    outcome = await learn_sessions.heartbeat(
        db_session, employee_no=assignment.employee_no, token=view["session_token"],
        position=30, page=None, settings=settings, moment=late_moment,
    )
    assert outcome.status_code == 409

    # 恢复：不补记；随后照常计
    resumed = await learn_sessions.resume_session(
        db_session, employee_no=assignment.employee_no, token=view["session_token"],
        settings=settings, moment=_tick(late_moment, 20),
    )
    assert resumed["status"] == "active"
    outcome = await learn_sessions.heartbeat(
        db_session, employee_no=assignment.employee_no, token=view["session_token"],
        position=30, page=None, settings=settings, moment=_tick(late_moment, 35),
    )
    assert outcome.recorded_seconds == 15.0  # 分界线 15 → 30，15 秒推进


# ── 教材阅读（L2-06）──


async def test_doc_page_cap_and_finish_reading(
    db_session: AsyncSession, shared_session_factory: SessionFactory
) -> None:
    """停在一页 10 分钟只记 3 分钟；翻到末页并点「我已读完」才学完。"""
    course, lessons = await _course_with_lessons(db_session, video_count=0, doc_count=1)
    assignment = await _assign(db_session, course)
    doc_lesson = lessons[0]
    view = await _start(db_session, assignment, doc_lesson)
    settings = await load_settings(db_session)

    moment = START
    for _ in range(40):  # 停在第 1 页 10 分钟
        moment = _tick(moment, 15)
        _outcome = await learn_sessions.heartbeat(
            db_session, employee_no=assignment.employee_no, token=view["session_token"],
            position=None, page=1, settings=settings, moment=moment,
        )
        await db_session.flush()
    row = (
        await db_session.execute(
            select(LearnSession).where(LearnSession.session_token == view["session_token"])
        )
    ).scalar_one()
    assert row.recorded_seconds == 180  # 每页 180 秒封顶

    # 未到末页就点「我已读完」：422
    with pytest.raises(Exception) as exc_info:
        await learn_sessions.finish_reading(
            db_session, employee_no=assignment.employee_no,
            assignment_id=assignment.id, lesson_id=doc_lesson.id,
        )
    assert "最后一页" in str(exc_info.value)

    # 翻到第 3 页（末页）再点：学完
    for page_no in (2, 3):
        moment = _tick(moment, 15)
        await learn_sessions.heartbeat(
            db_session, employee_no=assignment.employee_no, token=view["session_token"],
            position=None, page=page_no, settings=settings, moment=moment,
        )
        await db_session.flush()
    result = await learn_sessions.finish_reading(
        db_session, employee_no=assignment.employee_no,
        assignment_id=assignment.id, lesson_id=doc_lesson.id,
    )
    assert result["completed"] is True
    refreshed = await learn_assignments.get_assignment(db_session, assignment.id)
    assert refreshed is not None and refreshed.status == ASSIGNMENT_COMPLETED


# ── 工人端 API（权限与视图）──


async def test_worker_endpoints_auth(db_client: AsyncClient, db_session: AsyncSession) -> None:
    """没对上 HR 在职员工的账号 403。"""
    res = await db_client.get("/api/v1/safety/learn/me")
    assert res.status_code == 403  # db_client 的测试用户没有 HR 员工行


async def test_worker_flow_over_api(
    worker_client: AsyncClient,
    worker_user: object,
    db_session: AsyncSession,
) -> None:
    """工人端 API：我是谁 → 指派 → 任务列表 → 详情解锁态 → 开会话 → 心跳。"""
    from app.platform.identity.models import User as IdentityUser

    assert isinstance(worker_user, IdentityUser)
    assert worker_user.employee_no is not None
    course, lessons = await _course_with_lessons(db_session, video_count=2, duration=30.0)
    outcome = await learn_assignments.assign_course(
        db_session, course=course, employee_nos=[worker_user.employee_no],
        operator=Operator.system(),
    )
    assignment = outcome.created[0]

    res = await worker_client.get("/api/v1/safety/learn/me")
    assert res.status_code == 200, res.text
    assert res.json()["data"]["employee_no"] == worker_user.employee_no
    assert res.json()["data"]["pending_count"] == 1

    res = await worker_client.get("/api/v1/safety/learn/me/assignments")
    assert res.status_code == 200 and res.json()["meta"]["total"] == 1

    res = await worker_client.get(
        f"/api/v1/safety/learn/me/assignments/{assignment.id}"
    )
    lessons_view = res.json()["data"]["lessons"]
    assert lessons_view[0]["unlocked"] is True
    assert lessons_view[1]["unlocked"] is False  # 顺序解锁

    res = await worker_client.post(
        f"/api/v1/safety/learn/me/assignments/{assignment.id}"
        f"/lessons/{lessons[1].id}/sessions"
    )
    assert res.status_code == 409  # 第二节还没解锁

    res = await worker_client.post(
        f"/api/v1/safety/learn/me/assignments/{assignment.id}"
        f"/lessons/{lessons[0].id}/sessions"
    )
    assert res.status_code == 200, res.text
    token = res.json()["data"]["session_token"]

    res = await worker_client.post(
        f"/api/v1/safety/learn/me/sessions/{token}/heartbeat",
        json={"position": 0},  # 开播先对齐分界线
    )
    assert res.status_code == 200, res.text
    # 开会话后立刻报 position=15：位置推进比物理可看快太多 → 服务端判跳看（防作弊语义）
    res = await worker_client.post(
        f"/api/v1/safety/learn/me/sessions/{token}/heartbeat",
        json={"position": 15},
    )
    assert res.status_code == 200, res.text
    assert res.json()["data"]["abnormal"] is True
    assert res.json()["data"]["recorded_seconds"] == 0.0

    # 别人的任务 403：另一个员工的任务
    other = await _assign(db_session, course)
    res = await worker_client.get(
        f"/api/v1/safety/learn/me/assignments/{other.id}"
    )
    assert res.status_code == 403



# ── 第零节整改回归（L2 验收 P1-4 / P2-1 / P2-2 / P2-3）──


async def test_finish_reading_recalled_assignment_409(
    db_session: AsyncSession, shared_session_factory: SessionFactory
) -> None:
    """已撤回的任务不能被工人翻成「已完成」（P1-4）。"""
    course, lessons = await _course_with_lessons(db_session, video_count=0, doc_count=1)
    assignment = await _assign(db_session, course)
    doc_lesson = lessons[0]
    view = await _start(db_session, assignment, doc_lesson)
    settings = await load_settings(db_session)
    moment = START
    for page_no in (1, 2, 3):
        moment = _tick(moment, 15)
        await learn_sessions.heartbeat(
            db_session, employee_no=assignment.employee_no, token=view["session_token"],
            position=None, page=page_no, settings=settings, moment=moment,
        )
        await db_session.flush()

    await learn_assignments.recall_assignment(
        db_session, assignment.id, operator=Operator.system()
    )
    with pytest.raises(Exception) as exc_info:
        await learn_sessions.finish_reading(
            db_session, employee_no=assignment.employee_no,
            assignment_id=assignment.id, lesson_id=doc_lesson.id,
        )
    assert "撤回" in str(exc_info.value)
    refreshed = await learn_assignments.get_assignment(db_session, assignment.id)
    assert refreshed is not None and refreshed.status == "recalled"


async def test_decimal_positions_do_not_lose_seconds(
    db_session: AsyncSession, shared_session_factory: SessionFactory
) -> None:
    """位置每拍推进 15.4 秒：39 拍记 600.6 秒——每拍各取整只会记 585（P2-1）。"""
    await upsert_raw_settings(db_session, {"learn.challenge_interval_minutes": "60"})
    course, lessons = await _course_with_lessons(db_session, video_count=1, duration=1200.0)
    assignment = await _assign(db_session, course)
    view = await _start(db_session, assignment, lessons[0])
    settings = await load_settings(db_session)

    moment = START
    position = 0.0
    for _ in range(39):
        moment = _tick(moment, 15.4)
        position += 15.4
        outcome = await learn_sessions.heartbeat(
            db_session, employee_no=assignment.employee_no, token=view["session_token"],
            position=position, page=None, settings=settings, moment=moment,
        )
        assert outcome.status_code == 200
        await db_session.flush()

    row = (
        await db_session.execute(
            select(LearnSession).where(LearnSession.session_token == view["session_token"])
        )
    ).scalar_one()
    assert abs(row.recorded_seconds - 600.6) < 0.01
    progress = (
        await db_session.execute(select(LearnLessonProgress).where(
            LearnLessonProgress.assignment_id == assignment.id,
            LearnLessonProgress.lesson_id == lessons[0].id,
        ))
    ).scalar_one()
    assert abs(progress.studied_seconds - 600.6) < 0.01
    study_total = (
        await db_session.execute(
            select(func.sum(LearnStudyRecord.recorded_seconds)).where(
                LearnStudyRecord.assignment_id == assignment.id
            )
        )
    ).scalar_one()
    assert abs(float(study_total) - 600.6) < 0.01  # 三处口径一致


async def test_daily_cap_reports_reason_and_no_abnormal(
    db_session: AsyncSession, shared_session_factory: SessionFactory
) -> None:
    """单日上限打满：本拍没记入要带原因（daily_cap），不判跳看（P2-2）。"""
    await upsert_raw_settings(db_session, {"learn.daily_hour_cap": "1"})  # 3600 秒
    course, lessons = await _course_with_lessons(db_session, video_count=1, duration=72000.0)
    assignment = await _assign(db_session, course)
    view = await _start(db_session, assignment, lessons[0])
    settings = await load_settings(db_session)
    session_row = (
        await db_session.execute(
            select(LearnSession).where(LearnSession.session_token == view["session_token"])
        )
    ).scalar_one()
    session_row.challenge_threshold_seconds = None
    await db_session.flush()

    moment = START
    position = 0.0
    capped_outcome = None
    for _ in range(260):  # 65 分钟，超过 1 小时上限：第 241 拍起没得记
        moment = _tick(moment, 15)
        position += 15
        outcome = await learn_sessions.heartbeat(
            db_session, employee_no=assignment.employee_no, token=view["session_token"],
            position=position, page=None, settings=settings, moment=moment,
        )
        await db_session.flush()
        if outcome.not_recorded_reason is not None:
            capped_outcome = outcome
            break
    assert capped_outcome is not None
    assert capped_outcome.not_recorded_reason == "daily_cap"
    assert capped_outcome.recorded_seconds == 0.0
    assert capped_outcome.abnormal is False  # 打满上限的第一拍不被当成跳看（前端据此暂停并明说原因）
    row = (
        await db_session.execute(
            select(LearnSession).where(LearnSession.session_token == view["session_token"])
        )
    ).scalar_one()
    assert row.recorded_seconds <= 3600.0  # 上限 1 小时，只多记到打满那一拍为止


async def test_doc_page_flip_persists_page_budget(
    db_session: AsyncSession, shared_session_factory: SessionFactory
) -> None:
    """第 1、2 页来回翻：每页基数放在进度行持续累计，总记入 ≤ 2×180（P2-3）。"""
    await upsert_raw_settings(db_session, {"learn.challenge_interval_minutes": "60"})
    course, lessons = await _course_with_lessons(db_session, video_count=0, doc_count=1)
    assignment = await _assign(db_session, course)
    doc_lesson = lessons[0]
    view = await _start(db_session, assignment, doc_lesson)
    settings = await load_settings(db_session)

    moment = START
    for index in range(60):  # 60 拍 × 15 秒；页 1/2 各停 30 拍（各 450 秒需求）
        moment = _tick(moment, 15)
        await learn_sessions.heartbeat(
            db_session, employee_no=assignment.employee_no, token=view["session_token"],
            position=None, page=1 if index % 2 == 0 else 2, settings=settings, moment=moment,
        )
        await db_session.flush()

    row = (
        await db_session.execute(
            select(LearnSession).where(LearnSession.session_token == view["session_token"])
        )
    ).scalar_one()
    assert row.recorded_seconds <= 360.0  # 每页 180 封顶；旧实现翻页清零会记满 900
    progress = (
        await db_session.execute(select(LearnLessonProgress).where(
            LearnLessonProgress.assignment_id == assignment.id,
            LearnLessonProgress.lesson_id == doc_lesson.id,
        ))
    ).scalar_one()
    assert (progress.doc_page_seconds_map or {}).get("1", 0.0) <= 180.0


# ── L3 验收整改回归（第零节）──


async def test_heartbeat_409_messages_are_distinct(
    db_session: AsyncSession, shared_session_factory: SessionFactory
) -> None:
    """四种 409 文案分开后的回归（L3 验收 P3-8）：前端按文案区分终态。"""
    course, lessons = await _course_with_lessons(db_session, video_count=2, duration=7200.0)
    assignment = await _assign(db_session, course)
    settings = await load_settings(db_session)

    # 已结束
    view1 = await _start(db_session, assignment, lessons[0])
    await learn_sessions.end_session(
        db_session, employee_no=assignment.employee_no, token=view1["session_token"],
        moment=_tick(START, 5),
    )
    outcome = await learn_sessions.heartbeat(
        db_session, employee_no=assignment.employee_no, token=view1["session_token"],
        position=15, page=None, settings=settings, moment=_tick(START, 20),
    )
    assert outcome.status_code == 409
    assert outcome.message == "会话已结束，请重新进入"

    # 等验证
    view2 = await _start(db_session, assignment, lessons[0], moment=_tick(START, 30))
    session_row = (
        await db_session.execute(
            select(LearnSession).where(LearnSession.session_token == view2["session_token"])
        )
    ).scalar_one()
    session_row.challenge_threshold_seconds = 1.0
    await db_session.flush()
    outcome = await learn_sessions.heartbeat(
        db_session, employee_no=assignment.employee_no, token=view2["session_token"],
        position=15, page=None, settings=settings, moment=_tick(START, 45),
    )
    assert outcome.challenge is not None
    outcome = await learn_sessions.heartbeat(
        db_session, employee_no=assignment.employee_no, token=view2["session_token"],
        position=30, page=None, settings=settings, moment=_tick(START, 60),
    )
    assert outcome.status_code == 409
    assert outcome.message == "请先完成屏幕上的验证"

    # 验证超时暂停（等过时限后的下一拍）
    outcome = await learn_sessions.heartbeat(
        db_session, employee_no=assignment.employee_no, token=view2["session_token"],
        position=45, page=None, settings=settings, moment=_tick(START, 60 + 120),
    )
    assert outcome.status_code == 409
    assert outcome.message == "验证超时已暂停，点「继续学习」恢复"

    # 被顶掉：同一人再开一个会话（同节；时刻靠近，别让旧会话先被「过期结清」），旧会话的心跳 409
    _view3 = await _start(db_session, assignment, lessons[0], moment=_tick(START, 90))
    outcome = await learn_sessions.heartbeat(
        db_session, employee_no=assignment.employee_no, token=view2["session_token"],
        position=60, page=None, settings=settings, moment=_tick(START, 95),
    )
    assert outcome.status_code == 409
    assert outcome.message == "你在其它设备上开始了学习，这一台已暂停"


async def test_doc_heartbeat_clamps_page_and_skips_zero_keys(
    db_session: AsyncSession, shared_session_factory: SessionFactory
) -> None:
    """教材心跳：页码夹进 [1, 页数]；没记入的拍不往页计时 map 塞零键（L3 验收 P3-4）。"""
    course, lessons = await _course_with_lessons(db_session, video_count=0, doc_count=1)  # 3 页
    assignment = await _assign(db_session, course)
    view = await _start(db_session, assignment, lessons[0])
    settings = await load_settings(db_session)

    # 越界页码（99 > 页数 3）夹回末页
    moment = _tick(START, 15)
    outcome = await learn_sessions.heartbeat(
        db_session, employee_no=assignment.employee_no, token=view["session_token"],
        position=None, page=99, settings=settings, moment=moment,
    )
    await db_session.flush()
    assert outcome.status_code == 200 and outcome.page == 3
    progress = (
        await db_session.execute(
            select(LearnLessonProgress).where(
                LearnLessonProgress.assignment_id == assignment.id,
                LearnLessonProgress.lesson_id == lessons[0].id,
            )
        )
    ).scalar_one()
    assert progress.doc_last_page == 3
    assert progress.doc_page_seconds_map == {"3": 15.0}

    # 单日上限打满：本拍没记入 → 不写零键（把第一拍已生成的当日记录顶到上限）
    await upsert_raw_settings(db_session, {"learn.daily_hour_cap": "1"})
    study_row = (
        await db_session.execute(
            select(LearnStudyRecord).where(
                LearnStudyRecord.employee_no == assignment.employee_no,
                LearnStudyRecord.assignment_id == assignment.id,
                LearnStudyRecord.lesson_id == lessons[0].id,
                LearnStudyRecord.study_date == moment.astimezone(APP_TZ).date(),
            )
        )
    ).scalar_one()
    study_row.recorded_seconds = 3600.0
    await db_session.flush()
    settings = await load_settings(db_session)  # 重载：上限改成了 1 小时
    outcome = await learn_sessions.heartbeat(
        db_session, employee_no=assignment.employee_no, token=view["session_token"],
        position=None, page=2, settings=settings, moment=_tick(moment, 15),
    )
    await db_session.flush()
    assert outcome.status_code == 200 and outcome.recorded_seconds == 0.0
    refreshed = (
        await db_session.execute(
            select(LearnLessonProgress)
            .where(
                LearnLessonProgress.assignment_id == assignment.id,
                LearnLessonProgress.lesson_id == lessons[0].id,
            )
            .execution_options(populate_existing=True)
        )
    ).scalar_one()
    assert refreshed.doc_page_seconds_map == {"3": 15.0}  # 没有 "2": 0.0
    assert refreshed.doc_last_page == 2  # 页码记录保留（夹取后）


async def test_transit_touch_first_credit_per_day(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
) -> None:
    """跨零点继续学的会话第二天也置脏（L3 验收 P3-1）：按「档案当天首次有学习记录」判。"""
    from tests.modules.safety.conftest import add_identity_user

    archive = await archive_factory(tag="L3T", suffix=uuid.uuid4().hex[:6])
    await add_hr_employee(
        db_session, department=archive.department, number=archive.employee_number,
        name=archive.name,
    )
    await add_identity_user(
        db_session, name=f"L3TEST-{archive.employee_number}",
        employee_no=archive.employee_number, department=archive.department,
    )
    course, lessons = await _course_with_lessons(db_session, video_count=1, duration=7200.0)
    created = (
        await learn_assignments.assign_course(
            db_session, course=course, employee_nos=[archive.employee_number],
            operator=Operator.system(),
        )
    ).created
    assert len(created) == 1 and created[0].archive_id == archive.id
    assignment = created[0]
    view = await _start(db_session, assignment, lessons[0])
    settings = await load_settings(db_session)
    session_row = (
        await db_session.execute(
            select(LearnSession).where(LearnSession.session_token == view["session_token"])
        )
    ).scalar_one()
    session_row.challenge_threshold_seconds = None  # 不发验证，专注置脏
    await db_session.flush()

    # 第一天（START 当天）第一拍：置脏；同一天后续拍不再置
    moment = _tick(START, 15)
    await learn_sessions.heartbeat(
        db_session, employee_no=assignment.employee_no, token=view["session_token"],
        position=15, page=None, settings=settings, moment=moment,
    )
    await db_session.flush()
    first_dirty = archive.transit_dirty_at
    assert first_dirty is not None
    assert first_dirty.astimezone(APP_TZ).date() == moment.astimezone(APP_TZ).date()

    await learn_sessions.heartbeat(
        db_session, employee_no=assignment.employee_no, token=view["session_token"],
        position=30, page=None, settings=settings, moment=_tick(moment, 15),
    )
    await db_session.flush()
    assert archive.transit_dirty_at == first_dirty

    # 跨零点（第二天）第一拍：再置脏；同天后续拍不置
    next_day = moment + timedelta(hours=24)  # START 为 UTC，+24h 恰好跨 APP_TZ 的零点
    await learn_sessions.heartbeat(
        db_session, employee_no=assignment.employee_no, token=view["session_token"],
        position=45, page=None, settings=settings, moment=next_day,
    )
    await db_session.flush()
    assert archive.transit_dirty_at is not None
    assert archive.transit_dirty_at > first_dirty
    assert archive.transit_dirty_at.astimezone(APP_TZ).date() == next_day.astimezone(APP_TZ).date()

    await learn_sessions.heartbeat(
        db_session, employee_no=assignment.employee_no, token=view["session_token"],
        position=60, page=None, settings=settings, moment=_tick(next_day, 15),
    )
    await db_session.flush()
    assert archive.transit_dirty_at.astimezone(APP_TZ).date() == next_day.astimezone(APP_TZ).date()
    assert archive.transit_dirty_at < _tick(next_day, 15)  # 还是跨零点那一拍的时刻
