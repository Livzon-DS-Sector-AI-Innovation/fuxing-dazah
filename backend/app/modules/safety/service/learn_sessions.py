"""学习会话与计时（L2/L4）：开会话、心跳、验证（点按＋人脸）、暂停恢复、惰性结束。

时间只由服务器记（见 learn_timing）。会话状态全在数据库；心跳在行上
``FOR UPDATE`` 串行；一次只有一台设备在学（新会话顶掉旧会话）。已学完的
小节以「复习模式」开会话：不计时、可拖动。超过 2 分钟没有心跳的会话在被
读到时按「已结束」处理——不为此加定时任务。
L4 人脸核验（规则表见 spec-L4.md）：开课必核、之后按间隔随机；失败可重试
2 次，用尽转暂停并标任务异常；点按优先级低于人脸；人脸可用性/降级见
``learn_face``。服务层用例可注入假核验器（``face_verifier`` 参数，默认
None＝生产路径按凭证与降级窗口判定）。
"""

from __future__ import annotations

import logging
import random
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import Integer, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppException, NotFoundException
from app.core.time import APP_TZ, now
from app.modules.hr import public_api as hr
from app.modules.safety.constants import (
    ASSIGNMENT_COMPLETED,
    ASSIGNMENT_IN_PROGRESS,
    ASSIGNMENT_NOT_STARTED,
    ASSIGNMENT_RECALLED,
    AUDIENCE_SAFETY_OFFICE,
    CARD_CORRECTION,
    CHALLENGE_FACE,
    CHALLENGE_TAP,
    EVENT_ABNORMAL_SEEK,
    EVENT_CHALLENGE_ISSUED,
    EVENT_CHALLENGE_PASSED,
    EVENT_CHALLENGE_TIMEOUT,
    EVENT_COURSE_COMPLETED,
    EVENT_DAILY_CAP_REACHED,
    EVENT_FACE_FAILED,
    EVENT_FACE_ISSUED,
    EVENT_FACE_PASSED,
    EVENT_FACE_TIMEOUT,
    EVENT_LATE_COMPLETION,
    EVENT_LESSON_COMPLETED,
    EVENT_PREEMPTED,
    EVENT_SESSION_ENDED,
    EVENT_SESSION_STARTED,
    FACE_MAX_ATTEMPTS,
    FACE_PAUSE_FAILED,
    FACE_PAUSE_TIMEOUT,
    LESSON_DOC,
    LESSON_VIDEO,
    LEVEL_NAMES,
    MEDIA_PUBLISHABLE_STATUSES,
    SESSION_ACTIVE,
    SESSION_AWAITING_CHALLENGE,
    SESSION_END_NORMAL,
    SESSION_END_PREEMPTED,
    SESSION_ENDED,
    SESSION_PAUSED,
    SNAPSHOT_FAILED,
    SNAPSHOT_LIVENESS_FAILED,
    SNAPSHOT_PASSED,
)
from app.modules.safety.models import (
    LearnAssignment,
    LearnEvent,
    LearnLesson,
    LearnLessonProgress,
    LearnMedia,
    LearnSession,
    LearnStudyRecord,
    TrainingArchive,
)
from app.modules.safety.service import learn_timing
from app.modules.safety.service.learn_face import (
    FaceServiceError,
    FaceVerifier,
    face_availability,
)

logger = logging.getLogger(__name__)

#: 心跳停更多久后，会话在被读到时按「已结束」处理
STALE_SESSION_SECONDS = 120.0
#: 顺序解锁、完成判定的视频片尾容差（秒）
VIDEO_END_TOLERANCE_SECONDS = 5.0
VIDEO_COMPLETION = "video_completed"
DOC_COMPLETION = "doc_completed"


@dataclass(frozen=True, slots=True)
class WorkerIdentity:
    """工人端身份：登录账号对上的 HR 在职员工。"""

    employee_no: str
    name: str
    department: str | None


async def resolve_worker(db: AsyncSession, *, employee_no: str | None) -> WorkerIdentity:
    """登录账号必须是 HR 里的在职员工；对不上回 403（「你不是培训对象」）。"""
    if not employee_no:
        raise AppException(status_code=403, message="你不是培训对象，请联系安环科")
    brief = await hr.get_active_employee(db, employee_no)
    if brief is None:
        raise AppException(status_code=403, message="你不是培训对象，请联系安环科")
    return WorkerIdentity(
        employee_no=brief.employee_number,
        name=brief.name,
        department=brief.department or None,
    )


# ── 事件 ──


async def _record_event(
    db: AsyncSession,
    *,
    employee_no: str,
    assignment_id: uuid.UUID | None,
    lesson_id: uuid.UUID | None = None,
    session_id: uuid.UUID | None = None,
    event_type: str,
    detail: str | None = None,
    moment: datetime | None = None,
) -> None:
    db.add(
        LearnEvent(
            employee_no=employee_no,
            assignment_id=assignment_id,
            lesson_id=lesson_id,
            session_id=session_id,
            event_type=event_type,
            detail=detail,
            created_at=moment or now(),
        )
    )


# ── 惰性结束 ──


async def _expire_stale_sessions(db: AsyncSession, employee_no: str, moment: datetime) -> None:
    """超过 2 分钟没有心跳的「进行中」会话：被读到时按已结束处理（不加定时任务）。"""
    cutoff = moment - timedelta(seconds=STALE_SESSION_SECONDS)
    stale = (
        await db.execute(
            select(LearnSession)
            .where(
                LearnSession.employee_no == employee_no,
                LearnSession.is_deleted.is_(False),
                LearnSession.status.in_([SESSION_ACTIVE, SESSION_AWAITING_CHALLENGE, SESSION_PAUSED]),
                LearnSession.last_heartbeat_at.isnot(None),
                LearnSession.last_heartbeat_at < cutoff,
            )
        )
    ).scalars().all()
    for session in stale:
        session.status = SESSION_ENDED
        session.ended_at = moment
        session.end_reason = SESSION_END_NORMAL
        if session.challenge_id is not None:
            session.challenge_timeout += 1
        await _record_event(
            db,
            employee_no=employee_no,
            assignment_id=session.assignment_id,
            lesson_id=session.lesson_id,
            session_id=session.id,
            event_type=EVENT_SESSION_ENDED,
            detail="心跳超时，按已结束处理",
            moment=moment,
        )


# ── 开会话 ──


async def _ensure_progress_row(
    db: AsyncSession, assignment: LearnAssignment, lesson: LearnLesson
) -> LearnLessonProgress:
    stmt = select(LearnLessonProgress).where(
        LearnLessonProgress.assignment_id == assignment.id,
        LearnLessonProgress.lesson_id == lesson.id,
        LearnLessonProgress.lesson_version == lesson.version,
        LearnLessonProgress.is_deleted.is_(False),
    )
    row = (await db.execute(stmt)).scalar_one_or_none()
    if row is None:
        row = LearnLessonProgress(
            assignment_id=assignment.id,
            lesson_id=lesson.id,
            lesson_version=lesson.version,
        )
        db.add(row)
        await db.flush()
    return row


async def lesson_sequence_state(
    db: AsyncSession, assignment: LearnAssignment
) -> list[dict[str, Any]]:
    """课程的小节列表＋每个小节的进度与解锁态（任务详情与开会话校验共用）。"""
    lessons = (
        await db.execute(
            select(LearnLesson)
            .where(
                LearnLesson.course_id == assignment.course_id,
                LearnLesson.is_deleted.is_(False),
            )
            .order_by(LearnLesson.position)
        )
    ).scalars().all()
    progress_rows = (
        await db.execute(
            select(LearnLessonProgress).where(
                LearnLessonProgress.assignment_id == assignment.id,
                LearnLessonProgress.is_deleted.is_(False),
            )
        )
    ).scalars().all()
    by_key = {(row.lesson_id, row.lesson_version): row for row in progress_rows}
    view: list[dict[str, Any]] = []
    unlocked = True  # 第一节直接解锁；后面的小节要前面学完
    for lesson in lessons:
        progress = by_key.get((lesson.id, lesson.version))
        completed = bool(progress and progress.completed)
        view.append(
            {
                "lesson_id": str(lesson.id),
                "title": lesson.title,
                "lesson_type": lesson.lesson_type,
                "position": lesson.position,
                "version": lesson.version,
                "studied_seconds": progress.studied_seconds if progress else 0,
                "completed": completed,
                "unlocked": unlocked,
                "review_mode": completed,
            }
        )
        unlocked = completed
    return view


async def start_session(
    db: AsyncSession,
    *,
    employee_no: str,
    assignment_id: uuid.UUID,
    lesson_id: uuid.UUID,
    settings: Any,
    moment: datetime | None = None,
    face_verifier: FaceVerifier | None = None,
) -> dict[str, Any]:
    """开会话：校验归属/顺序/媒体可学 → 顶掉旧会话 → 建会话与进度行。

    返回会话视图（token、状态、复习模式、待验证等）。复习模式（已学完的小节）
    不计时也不发验证。
    """
    moment = moment or now()
    await _expire_stale_sessions(db, employee_no, moment)
    assignment = (
        await db.execute(
            select(LearnAssignment).where(
                LearnAssignment.id == assignment_id,
                LearnAssignment.is_deleted.is_(False),
            )
        )
    ).scalar_one_or_none()
    if assignment is None or assignment.employee_no != employee_no:
        raise AppException(status_code=403, message="这不是你的学习任务")
    if assignment.status == ASSIGNMENT_RECALLED:
        raise AppException(status_code=409, message="任务已撤回，不能开始学习")
    # 已完成的任务可以进「复习模式」回看（不计时），不拦

    sequence = await lesson_sequence_state(db, assignment)
    entry = next((item for item in sequence if item["lesson_id"] == str(lesson_id)), None)
    if entry is None:
        raise NotFoundException("小节", str(lesson_id))
    if not entry["unlocked"]:
        raise AppException(status_code=409, message="先学完前面的小节，再学这一节")

    lesson = (
        await db.execute(
            select(LearnLesson).where(
                LearnLesson.id == lesson_id, LearnLesson.is_deleted.is_(False)
            )
        )
    ).scalar_one()
    media_ok = False
    if lesson.media_id is not None:
        media = (
            await db.execute(
                select(LearnMedia).where(
                    LearnMedia.id == lesson.media_id,
                    LearnMedia.is_deleted.is_(False),
                )
            )
        ).scalar_one_or_none()
        media_ok = media is not None and media.status in MEDIA_PUBLISHABLE_STATUSES
    if not media_ok:
        raise AppException(status_code=409, message="这一节的内容还没准备好，稍后再来")

    # 顶掉本人其它进行中的会话（一次只有一台设备在学）
    active = (
        await db.execute(
            select(LearnSession).where(
                LearnSession.employee_no == employee_no,
                LearnSession.is_deleted.is_(False),
                LearnSession.status.in_([SESSION_ACTIVE, SESSION_AWAITING_CHALLENGE, SESSION_PAUSED]),
            )
        )
    ).scalars().all()
    for old in active:
        old.status = SESSION_ENDED
        old.ended_at = moment
        old.end_reason = SESSION_END_PREEMPTED
        await _record_event(
            db,
            employee_no=employee_no,
            assignment_id=old.assignment_id,
            lesson_id=old.lesson_id,
            session_id=old.id,
            event_type=EVENT_PREEMPTED,
            moment=moment,
        )

    progress = await _ensure_progress_row(db, assignment, lesson)
    review_mode = progress.completed
    threshold = (
        learn_timing.challenge_threshold(
            settings.learn_challenge_interval_minutes,
            roll=random.uniform(-0.25, 0.25),
        )
        if not review_mode
        else None
    )
    # L4-02/03 + 照片库：人脸核验可用性——有底照（照片库或自拍注册）才发人脸；
    # 底照没建档时照片库里有照片就自动接管（photo_source=library）；
    # 都没有（照片库未上传）则退为点按，不拦学习。
    face = await _face_context(db, settings, employee_no=employee_no, verifier=face_verifier)
    face_ready = not review_mode and face.usable
    session = LearnSession(
        assignment_id=assignment.id,
        lesson_id=lesson.id,
        lesson_version=lesson.version,
        employee_no=employee_no,
        session_token=uuid.uuid4().hex,
        started_at=moment,
        last_heartbeat_at=moment,
        status=SESSION_ACTIVE,
        challenge_threshold_seconds=threshold,
        face_threshold_seconds=_roll_face_threshold(settings) if face_ready else None,
    )
    db.add(session)
    await db.flush()
    if assignment.started_at is None:
        assignment.started_at = moment
        if assignment.status == ASSIGNMENT_NOT_STARTED:
            assignment.status = ASSIGNMENT_IN_PROGRESS
    await _record_event(
        db,
        employee_no=employee_no,
        assignment_id=assignment.id,
        lesson_id=lesson.id,
        session_id=session.id,
        event_type=EVENT_SESSION_STARTED,
        detail="复习模式" if review_mode else None,
        moment=moment,
    )
    if face_ready:
        await _issue_face_challenge(
            db, session=session, assignment=assignment, lesson=lesson,
            settings=settings, moment=moment,
        )
    return {
        "session_token": session.session_token,
        "status": session.status,
        "review_mode": review_mode,
        "challenge": _challenge_view(session, settings),
        "boundary": progress.video_boundary_seconds,
        "page": progress.doc_last_page,
    }


# ── 心跳 ──


@dataclass(frozen=True, slots=True)
class HeartbeatOutcome:
    """心跳的处理结果（路由层转成响应）。"""

    status_code: int  # 200 正常；409 要暂停/被顶掉
    message: str | None
    session_status: str
    recorded_seconds: float
    boundary: float | None
    page: int | None
    challenge: dict[str, Any] | None
    lesson_completed: bool
    abnormal: bool
    #: 本拍为什么没记入（daily_cap 单日上限 / wall_cap 会话墙钟余额用完）；
    #: 有值时前端应暂停并明说原因，不按跳看处理
    not_recorded_reason: str | None = None


@dataclass(frozen=True, slots=True)
class ChallengeOutcome:
    """点按验证的处理结果（路由层转成响应）。

    业务结果（超时→已转暂停）走返回值而不是异常：生产的 ``get_db`` 遇到异常
    会整段回滚，抛异常会把刚写的暂停一起撤掉（L4 验收 P1-5）。
    """

    status_code: int  # 200 通过；409 验证已超时，会话已转暂停
    message: str | None
    session_token: str
    status: str


async def _today_recorded_seconds(db: AsyncSession, employee_no: str, moment: datetime) -> float:
    """这个人今天（APP_TZ 自然日）已记入的总秒数（单日上限的基数）。"""
    today = moment.astimezone(APP_TZ).date()
    total = (
        await db.execute(
            select(func.sum(LearnStudyRecord.recorded_seconds)).where(
                LearnStudyRecord.employee_no == employee_no,
                LearnStudyRecord.study_date == today,
                LearnStudyRecord.is_deleted.is_(False),
            )
        )
    ).scalar_one()
    return float(total or 0)


async def _accumulate_study_record(
    db: AsyncSession,
    *,
    assignment: LearnAssignment,
    lesson: LearnLesson,
    lesson_type: str,
    seconds: float,
    moment: datetime,
) -> None:
    if seconds <= 0:
        return
    today = moment.astimezone(APP_TZ).date()
    stmt = select(LearnStudyRecord).where(
        LearnStudyRecord.employee_no == assignment.employee_no,
        LearnStudyRecord.assignment_id == assignment.id,
        LearnStudyRecord.lesson_id == lesson.id,
        LearnStudyRecord.lesson_version == lesson.version,
        LearnStudyRecord.study_date == today,
        LearnStudyRecord.record_type == lesson_type,
        LearnStudyRecord.is_deleted.is_(False),
    )
    row = (await db.execute(stmt)).scalar_one_or_none()
    if row is None:
        row = LearnStudyRecord(
            employee_no=assignment.employee_no,
            assignment_id=assignment.id,
            lesson_id=lesson.id,
            lesson_version=lesson.version,
            study_date=today,
            record_type=lesson_type,
            recorded_seconds=0.0,
        )
        db.add(row)
    # 计秒列存浮点：每拍不取整（看了 600.6 秒就记 600.6 秒），展示层再取整
    row.recorded_seconds += seconds


async def _touch_transit_for_learn(
    db: AsyncSession, archive_id: uuid.UUID, moment: datetime
) -> None:
    """学习导致的中转表置脏：当天已因任何原因置过就不再置（每天最多同步一次）。"""
    from app.modules.safety.service.progress import touch_transit  # noqa: PLC0415

    archive = (
        await db.execute(
            select(TrainingArchive).where(TrainingArchive.id == archive_id)
        )
    ).scalar_one_or_none()
    if archive is None:
        return
    today = moment.astimezone(APP_TZ).date()
    dirty_day = (
        archive.transit_dirty_at.astimezone(APP_TZ).date()
        if archive.transit_dirty_at is not None
        else None
    )
    if dirty_day != today:
        touch_transit(archive, moment)


async def _load_heartbeat_context(
    db: AsyncSession, *, employee_no: str, token: str
) -> tuple[LearnSession, LearnAssignment, LearnLesson, LearnLessonProgress]:
    session = (
        await db.execute(
            select(LearnSession)
            .where(
                LearnSession.session_token == token,
                LearnSession.is_deleted.is_(False),
            )
            .with_for_update()
        )
    ).scalar_one_or_none()
    if session is None or session.employee_no != employee_no:
        raise NotFoundException("学习会话", token[:8])
    assignment = (
        await db.execute(
            select(LearnAssignment)
            .where(LearnAssignment.id == session.assignment_id)
            .execution_options(populate_existing=True)
        )
    ).scalar_one()
    lesson = (
        await db.execute(
            select(LearnLesson)
            .where(LearnLesson.id == session.lesson_id)
            .execution_options(populate_existing=True)
        )
    ).scalar_one()
    progress = await _ensure_progress_row(db, assignment, lesson)
    return session, assignment, lesson, progress


async def _doc_page_count(db: AsyncSession, lesson: LearnLesson) -> int | None:
    """教材的页数（媒体还没就绪或页数没取到时 None——心跳不夹上界）。"""
    if lesson.media_id is None:
        return None
    row = (
        await db.execute(
            select(LearnMedia.page_count).where(
                LearnMedia.id == lesson.media_id,
                LearnMedia.is_deleted.is_(False),
            )
        )
    ).scalar_one_or_none()
    return int(row) if row is not None else None


# ── 人脸核验（L4-03；规则表见 spec-L4.md）──


def _roll_face_threshold(settings: Any) -> float:
    """下次人脸核验的有效时长阈值：face_interval_minutes ±25% 随机。"""
    return learn_timing.challenge_threshold(
        settings.learn_face_interval_minutes, roll=random.uniform(-0.25, 0.25)
    )


@dataclass(frozen=True, slots=True)
class FaceContext:
    """一次人脸可用性判定的结果；``usable``＝可以发起人脸核验。"""

    verifier: FaceVerifier | None
    reason: str | None
    profile: Any  # LearnFaceProfile | None

    @property
    def usable(self) -> bool:
        return self.verifier is not None and self.reason is None and self.profile is not None


async def _face_context(
    db: AsyncSession, settings: Any, *, employee_no: str, verifier: FaceVerifier | None = None
) -> FaceContext:
    """人脸可用性判定（核验器 None／reason 非空／无底照都算不可用）。

    ``verifier`` 显式传入（测试/注入假实现）时跳过凭证检查、只看失败窗口。
    底照没建档但照片库里有这个人的照片时，自动从照片库接管（photo_source=library）。
    """
    from app.modules.safety.service import learn_enroll, learn_face  # noqa: PLC0415

    if settings.learn_face_mode == "off":
        return FaceContext(verifier=None, reason=None, profile=None)
    resolved, reason = await learn_face.face_state(db, settings, verifier=verifier)
    profile = await learn_enroll.get_profile(db, employee_no)
    if profile is None:
        from app.modules.safety.service import learn_face_library  # noqa: PLC0415

        profile = await learn_face_library.ensure_profile_from_library(
            db, employee_no=employee_no
        )
    return FaceContext(verifier=resolved, reason=reason, profile=profile)


def _challenge_view(session: LearnSession, settings: Any) -> dict[str, Any] | None:
    """等验证状态对外的一条视图（前端据此渲染点按/人脸遮罩）。"""
    if session.status != SESSION_AWAITING_CHALLENGE or session.challenge_id is None:
        return None
    return {
        "challenge_id": str(session.challenge_id),
        "remaining_seconds": settings.learn_challenge_timeout_seconds,
        "challenge_type": session.challenge_type or CHALLENGE_TAP,
    }


async def _issue_face_challenge(
    db: AsyncSession,
    *,
    session: LearnSession,
    assignment: LearnAssignment,
    lesson: LearnLesson,
    settings: Any,
    moment: datetime,
) -> None:
    """发一次人脸核验：会话进等验证，人脸阈值重掷、本次提交计数清零。"""
    session.status = SESSION_AWAITING_CHALLENGE
    session.challenge_type = CHALLENGE_FACE
    session.challenge_id = uuid.uuid4()
    session.challenge_issued_at = moment
    session.challenge_deadline_at = moment + timedelta(
        seconds=settings.learn_challenge_timeout_seconds
    )
    session.face_threshold_seconds = _roll_face_threshold(settings)
    session.face_attempts = 0
    session.face_issued += 1
    await _record_event(
        db,
        employee_no=assignment.employee_no,
        assignment_id=assignment.id,
        lesson_id=lesson.id,
        session_id=session.id,
        event_type=EVENT_FACE_ISSUED,
        moment=moment,
    )


async def _pause_for_face(
    db: AsyncSession,
    *,
    session: LearnSession,
    assignment: LearnAssignment,
    lesson: LearnLesson,
    reason: str,
    settings: Any,
    moment: datetime,
    with_card: bool,
) -> None:
    """人脸核验失败/超时的暂停：留事件、标任务异常；（仅最终失败）给安环科发提醒卡。"""
    session.status = SESSION_PAUSED
    session.challenge_id = None
    session.challenge_deadline_at = None
    session.challenge_issued_at = None
    # challenge_type 保留 face：resume 据此重新发起人脸核验（等价重新开课）
    if assignment.abnormal_at is None or assignment.resolved_at is not None:
        # 已处理过的旧异常不覆盖时间；未处理过（或处理过又出）按这次记
        assignment.abnormal_at = moment
    assignment.abnormal_reason = reason
    assignment.resolved_at = None
    # 失败暂停不再重复记 face_failed 事件——第 3 次尝试已记过一条（台账的
    # 「N 次未通过」按事件计数，暂停不另计）；超时没有尝试事件，这里记一条
    if reason != FACE_PAUSE_FAILED:
        await _record_event(
            db,
            employee_no=assignment.employee_no,
            assignment_id=assignment.id,
            lesson_id=lesson.id,
            session_id=session.id,
            event_type=EVENT_FACE_TIMEOUT,
            detail=reason,
            moment=moment,
        )
    if not with_card:
        return
    from app.modules.safety.service.correction_cards import (
        office_recipient,  # noqa: PLC0415
    )
    from app.modules.safety.service.outbox import enqueue_card  # noqa: PLC0415

    recipient = await office_recipient(db, settings, session_factory=None)
    if recipient is None:
        logger.warning(
            "safety 人脸核验提醒卡未发（安环科收件人解析不到）：assignment=%s", assignment.id
        )
        return
    level_label = {level.value: name for level, name in LEVEL_NAMES.items()}.get(
        assignment.archive_level or "", assignment.level_tag
    )
    await enqueue_card(
        db,
        archive_id=assignment.archive_id,
        card_type=CARD_CORRECTION,
        audience=AUDIENCE_SAFETY_OFFICE,
        dedupe_key=f"face_alert:{session.id}",  # 出口表去重：每个会话最多一张
        payload={
            "title": "人脸核验异常提醒",
            "lines": [
                f"{assignment.employee_name}（{assignment.employee_no} · {assignment.department or '—'}）"
                "在在线学习中人脸核验未通过，已暂停计时。",
                f"课程《{assignment.course_title}》（{level_label}），"
                f"原因：{'连续 3 次未通过' if reason == FACE_PAUSE_FAILED else '核验超时'}。",
                "请到「学习台账」查看记录并处理。",
            ],
            "recipient": recipient,
        },
    )


async def _save_face_snapshot(
    db: AsyncSession,
    *,
    session: LearnSession,
    assignment: LearnAssignment,
    image: bytes | None,
    result: str,
    score: float | None,
    moment: datetime,
) -> None:
    """核验提交的抓拍留档（失败与通过都留；超时没图不建行）。"""
    from app.modules.safety.service import learn_snapshots  # noqa: PLC0415

    await learn_snapshots.record_snapshot(
        db,
        employee_no=assignment.employee_no,
        kind=learn_snapshots.SNAPSHOT_VERIFY,
        result=result,
        assignment_id=assignment.id,
        lesson_id=session.lesson_id,
        session_id=session.id,
        challenge_id=session.challenge_id,
        score=score,
        image=image,
        moment=moment,
    )


async def heartbeat(
    db: AsyncSession,
    *,
    employee_no: str,
    token: str,
    position: float | None,
    page: int | None,
    settings: Any,
    moment: datetime | None = None,
    face_verifier: FaceVerifier | None = None,
) -> HeartbeatOutcome:
    """处理一次心跳：行锁 → 状态检查 → 计时 → 进度/记录/验证调度。

    等验证、暂停、被顶掉（本人已有别的活跃会话）一律不计时。
    """
    moment = moment or now()
    session, assignment, lesson, progress = await _load_heartbeat_context(
        db, employee_no=employee_no, token=token
    )
    elapsed = (
        (moment - (session.last_heartbeat_at or session.started_at)).total_seconds()
        if session.last_heartbeat_at is not None or session.started_at is not None
        else 0.0
    )

    # 验证超时：转暂停（本卡 05 的语义在这里一并处理，路由层无感）；
    # 人脸超时按 L4 规则走（计超时、标任务异常、不发提醒卡、没有照片不建抓拍行）
    if session.status == SESSION_AWAITING_CHALLENGE and session.challenge_deadline_at is not None:
        if moment > session.challenge_deadline_at:
            if session.challenge_type == CHALLENGE_FACE:
                await _pause_for_face(
                    db,
                    session=session,
                    assignment=assignment,
                    lesson=lesson,
                    reason=FACE_PAUSE_TIMEOUT,
                    settings=settings,
                    moment=moment,
                    with_card=False,
                )
            else:
                session.status = SESSION_PAUSED
                session.challenge_timeout += 1
                session.challenge_id = None
                session.challenge_deadline_at = None
                await _record_event(
                    db,
                    employee_no=employee_no,
                    assignment_id=assignment.id,
                    lesson_id=lesson.id,
                    session_id=session.id,
                    event_type=EVENT_CHALLENGE_TIMEOUT,
                    moment=moment,
                )

    if session.status != SESSION_ACTIVE:
        # 四种 409 文案分开：等验证 / 验证超时暂停 / 被顶掉 / 已结束（离开后重发心跳等）
        if session.status == SESSION_AWAITING_CHALLENGE:
            message_409 = (
                "请拍照完成人脸核验"
                if session.challenge_type == CHALLENGE_FACE
                else "请先完成屏幕上的验证"
            )
        elif session.status == SESSION_PAUSED:
            message_409 = (
                "人脸核验没有完成已暂停，点「继续学习」重新核验"
                if session.challenge_type == CHALLENGE_FACE
                else "验证超时已暂停，点「继续学习」恢复"
            )
        elif session.end_reason == SESSION_END_PREEMPTED:
            message_409 = "你在其它设备上开始了学习，这一台已暂停"
        else:
            message_409 = "会话已结束，请重新进入"
        return HeartbeatOutcome(
            status_code=409,
            message=message_409,
            session_status=session.status,
            recorded_seconds=0.0,
            boundary=progress.video_boundary_seconds,
            page=progress.doc_last_page,
            # 等验证时把当前验证带回去：页面刷新/漏掉发出那一拍的响应后还能把遮罩补出来
            challenge=_challenge_view(session, settings),
            lesson_completed=progress.completed,
            abnormal=False,
        )

    # 被顶掉：本人有别的活跃会话（新设备开了新会话）
    other_active = (
        await db.execute(
            select(func.count())
            .select_from(LearnSession)
            .where(
                LearnSession.employee_no == employee_no,
                LearnSession.id != session.id,
                LearnSession.is_deleted.is_(False),
                LearnSession.status.in_([SESSION_ACTIVE, SESSION_AWAITING_CHALLENGE]),
            )
        )
    ).scalar_one()
    if int(other_active) > 0:
        session.status = SESSION_ENDED
        session.ended_at = moment
        session.end_reason = SESSION_END_PREEMPTED
        await _record_event(
            db,
            employee_no=employee_no,
            assignment_id=assignment.id,
            lesson_id=lesson.id,
            session_id=session.id,
            event_type=EVENT_PREEMPTED,
            moment=moment,
        )
        return HeartbeatOutcome(
            status_code=409,
            message="你在其它设备上开始了学习，这一台已暂停",
            session_status=SESSION_ENDED,
            recorded_seconds=0.0,
            boundary=progress.video_boundary_seconds,
            page=progress.doc_last_page,
            challenge=None,
            lesson_completed=progress.completed,
            abnormal=False,
        )

    # 复习模式（已学完的小节重开）：不计时
    if progress.completed:
        session.last_heartbeat_at = moment
        return HeartbeatOutcome(
            status_code=200,
            message=None,
            session_status=SESSION_ACTIVE,
            recorded_seconds=0.0,
            boundary=progress.video_boundary_seconds,
            page=progress.doc_last_page,
            challenge=None,
            lesson_completed=True,
            abnormal=False,
        )

    # ── 计时 ──
    lesson_type = lesson.lesson_type
    wall_total = session.wall_seconds + max(elapsed, 0.0)
    daily_remaining = (
        settings.learn_daily_hour_cap * 3600
        - await _today_recorded_seconds(db, employee_no, moment)
    )
    daily_capped = daily_remaining <= 0
    wall_exhausted = learn_timing.wall_remaining(
        wall_total, float(session.recorded_seconds)
    ) <= 0
    abnormal = False
    rewatch = False

    if lesson_type == LESSON_VIDEO:
        position_now = position if position is not None else (progress.video_boundary_seconds or 0.0)
        boundary = progress.video_boundary_seconds or 0.0
        tick = learn_timing.video_tick(
            boundary=boundary,
            position=position_now,
            elapsed_seconds=max(elapsed, 0.0),
            wall_total=wall_total,
            recorded_total=float(session.recorded_seconds),
            daily_remaining=daily_remaining,
        )
        recorded = tick.recorded_seconds
        abnormal = tick.abnormal
        rewatch = tick.rewatch
        if tick.abnormal:
            await _record_event(
                db,
                employee_no=employee_no,
                assignment_id=assignment.id,
                lesson_id=lesson.id,
                session_id=session.id,
                event_type=EVENT_ABNORMAL_SEEK,
                detail=f"位置 {position_now:.1f} 越过分界线 {boundary:.1f}",
                moment=moment,
            )
        progress.video_boundary_seconds = tick.new_position
        session.video_boundary_seconds = tick.new_position
        new_boundary: float | None = tick.new_position
        new_page: int | None = None
    else:
        page_now = page if page is not None else (progress.doc_last_page or 1)
        # 客户端上报的页码不信任：夹在 [1, 页数] 里（页数未知就不夹上界）
        if page_now < 1:
            page_now = 1
        if page is not None:
            page_count = await _doc_page_count(db, lesson)
            if page_count is not None:
                page_now = min(page_now, page_count)
        # 每页 180 秒的基数放在进度行（按小节版本＋页码累计）：
        # 来回翻页、关掉重开都回到同一页的累计值，不能多记
        page_map: dict[str, float] = dict(progress.doc_page_seconds_map or {})
        doc = learn_timing.doc_tick(
            page_recorded=float(page_map.get(str(page_now), 0.0)),
            elapsed_seconds=max(elapsed, 0.0),
            wall_total=wall_total,
            recorded_total=float(session.recorded_seconds),
            daily_remaining=daily_remaining,
        )
        recorded = doc.recorded_seconds
        session.doc_page = page_now
        progress.doc_last_page = page_now
        progress.doc_max_page = max(progress.doc_max_page or 0, page_now)
        if doc.new_page_recorded > 0 or str(page_now) in page_map:
            # 本拍没记入的页不往 map 里塞零键（map 只随真实累计增长）
            page_map[str(page_now)] = doc.new_page_recorded
            progress.doc_page_seconds_map = page_map
        new_boundary = None
        new_page = page_now

    # 本拍为什么没记（前端据此暂停并明说原因，不按跳看弹回）；回看不算
    not_recorded_reason: str | None = None
    if recorded <= 0 and not abnormal and not rewatch:
        if daily_capped:
            not_recorded_reason = "daily_cap"
        elif wall_exhausted:
            not_recorded_reason = "wall_cap"

    session.recorded_seconds += recorded
    session.wall_seconds = wall_total
    session.last_heartbeat_at = moment
    progress.studied_seconds += recorded
    session.challenge_progress_seconds += recorded
    session.face_progress_seconds += recorded  # 人脸间隔的进度（L4）
    await _accumulate_study_record(
        db,
        assignment=assignment,
        lesson=lesson,
        lesson_type=lesson_type,
        seconds=recorded,
        moment=moment,
    )
    if recorded > 0 and assignment.archive_id is not None:
        # L3-04 置脏节流：当天第一次产生学习记录才标记中转表待更新（每个档案每天
        # 最多因学习同步一次；线上培训内容因此不是实时的）。按「档案当天首次有
        # 学习记录」判定而不是按会话首次记入——跨零点继续学的会话第二天也要置脏
        # （L3 验收 P3-1），是否真的置脏由 _touch_transit_for_learn 按天节流
        await _touch_transit_for_learn(db, assignment.archive_id, moment)
    if daily_capped:
        day_start = moment.astimezone(APP_TZ).replace(hour=0, minute=0, second=0, microsecond=0)
        already = int(
            (
                await db.execute(
                    select(func.count())
                    .select_from(LearnEvent)
                    .where(
                        LearnEvent.employee_no == employee_no,
                        LearnEvent.event_type == EVENT_DAILY_CAP_REACHED,
                        LearnEvent.created_at >= day_start,
                        LearnEvent.is_deleted.is_(False),
                    )
                )
            ).scalar_one()
        )
        if already == 0:  # 规格口径：当天留一条，不按心跳刷屏
            await _record_event(
                db,
                employee_no=employee_no,
                assignment_id=assignment.id,
                lesson_id=lesson.id,
                session_id=session.id,
                event_type=EVENT_DAILY_CAP_REACHED,
                moment=moment,
            )

    # ── 验证调度（人脸优先：两者都到点只发人脸；点按进度在人脸通过后清零）──
    challenge: dict[str, Any] | None = None
    if learn_timing.should_challenge(
        session.face_progress_seconds, session.face_threshold_seconds
    ):
        face = await _face_context(db, settings, employee_no=employee_no, verifier=face_verifier)
        if face.usable:
            await _issue_face_challenge(
                db, session=session, assignment=assignment, lesson=lesson,
                settings=settings, moment=moment,
            )
            challenge = _challenge_view(session, settings)
    if challenge is None and learn_timing.should_challenge(
        session.challenge_progress_seconds, session.challenge_threshold_seconds
    ):
        session.status = SESSION_AWAITING_CHALLENGE
        session.challenge_type = CHALLENGE_TAP
        session.challenge_id = uuid.uuid4()
        session.challenge_issued_at = moment
        session.challenge_deadline_at = moment + timedelta(
            seconds=settings.learn_challenge_timeout_seconds
        )
        session.challenge_issued += 1
        await _record_event(
            db,
            employee_no=employee_no,
            assignment_id=assignment.id,
            lesson_id=lesson.id,
            session_id=session.id,
            event_type=EVENT_CHALLENGE_ISSUED,
            moment=moment,
        )
        # 和开课/恢复/人脸同一条视图（带 challenge_type——前端据此分流遮罩）
        challenge = _challenge_view(session, settings)

    lesson_completed = await _check_lesson_completed(
        db, assignment=assignment, lesson=lesson, progress=progress, moment=moment
    )
    if lesson_completed:
        await _check_assignment_completed(db, assignment=assignment, moment=moment)

    return HeartbeatOutcome(
        status_code=200,
        message=None,
        session_status=session.status,
        recorded_seconds=recorded,
        boundary=new_boundary,
        page=new_page,
        challenge=challenge,
        lesson_completed=lesson_completed,
        abnormal=abnormal,
        not_recorded_reason=not_recorded_reason,
    )


async def _check_lesson_completed(
    db: AsyncSession,
    *,
    assignment: LearnAssignment,
    lesson: LearnLesson,
    progress: LearnLessonProgress,
    moment: datetime,
) -> bool:
    """学完判定：视频＝分界线到片尾（容差 5 秒）；教材＝由 finish-reading 显式触发。"""
    if progress.completed:
        return True
    if lesson.lesson_type != LESSON_VIDEO:
        return False
    duration = None
    if lesson.media_id is not None:
        media = (
            await db.execute(
                select(LearnMedia).where(
                    LearnMedia.id == lesson.media_id,
                    LearnMedia.is_deleted.is_(False),
                )
            )
        ).scalar_one_or_none()
        duration = media.duration_seconds if media else None
    boundary = progress.video_boundary_seconds or 0.0
    if duration is None or boundary <= 0:
        return False
    if boundary >= duration - VIDEO_END_TOLERANCE_SECONDS:
        progress.completed = True
        progress.completed_at = moment
        await _record_event(
            db,
            employee_no=assignment.employee_no,
            assignment_id=assignment.id,
            lesson_id=lesson.id,
            event_type=EVENT_LESSON_COMPLETED,
            moment=moment,
        )
        return True
    return False


async def _check_assignment_completed(
    db: AsyncSession, *, assignment: LearnAssignment, moment: datetime
) -> None:
    """课程当前版本的小节全部学完 → 任务完成；晚于截止标「逾期完成」事件。"""
    rows = (
        await db.execute(
            select(LearnLesson.id, LearnLesson.version).where(
                LearnLesson.course_id == assignment.course_id,
                LearnLesson.is_deleted.is_(False),
            )
        )
    ).all()
    progress_rows = (
        await db.execute(
            select(LearnLessonProgress).where(
                LearnLessonProgress.assignment_id == assignment.id,
                LearnLessonProgress.is_deleted.is_(False),
                LearnLessonProgress.completed.is_(True),
            )
        )
    ).scalars().all()
    done_keys = {(row.lesson_id, row.lesson_version) for row in progress_rows}
    if not all((lesson_id, version) in done_keys for lesson_id, version in rows):
        return
    assignment.status = ASSIGNMENT_COMPLETED
    assignment.completed_at = moment
    await _record_event(
        db,
        employee_no=assignment.employee_no,
        assignment_id=assignment.id,
        event_type=EVENT_COURSE_COMPLETED,
        moment=moment,
    )
    if assignment.archive_id is not None:
        # L3-04：任务完成置脏（中转表的「线上培训」列要更新）
        await _touch_transit_for_learn(db, assignment.archive_id, moment)
    if assignment.deadline_at is not None and moment > assignment.deadline_at:
        await _record_event(
            db,
            employee_no=assignment.employee_no,
            assignment_id=assignment.id,
            event_type=EVENT_LATE_COMPLETION,
            moment=moment,
        )


# ── 验证 / 恢复 / 结束 / 读完 ──


async def pass_challenge(
    db: AsyncSession, *, employee_no: str, challenge_id: uuid.UUID, settings: Any,
    moment: datetime | None = None,
) -> ChallengeOutcome:
    """点按验证通过：回到进行中，last_heartbeat 设为现在（等验证的时间不计）。

    只接受点按验证——人脸挑战走 ``pass_face_challenge``，不能拿点按接口绕过
    （L4 验收 P1-4）。超时转暂停是业务结果，走返回值不抛异常（见 ``ChallengeOutcome``）。
    """
    moment = moment or now()
    session = (
        await db.execute(
            select(LearnSession)
            .where(
                LearnSession.challenge_id == challenge_id,
                LearnSession.employee_no == employee_no,
                LearnSession.is_deleted.is_(False),
            )
            .with_for_update()
        )
    ).scalar_one_or_none()
    if session is None:
        raise NotFoundException("验证", str(challenge_id))
    if session.status != SESSION_AWAITING_CHALLENGE:
        raise AppException(status_code=409, message="这个验证已经处理过了")
    if session.challenge_type != CHALLENGE_TAP:
        raise AppException(status_code=409, message="这个验证不是点按验证，请完成人脸核验")
    if session.challenge_deadline_at is not None and moment > session.challenge_deadline_at:
        # 与心跳里的超时处理同口径：转暂停、计一次超时、清验证
        session.status = SESSION_PAUSED
        session.challenge_timeout += 1
        session.challenge_id = None
        session.challenge_deadline_at = None
        await _record_event(
            db,
            employee_no=employee_no,
            assignment_id=session.assignment_id,
            lesson_id=session.lesson_id,
            session_id=session.id,
            event_type=EVENT_CHALLENGE_TIMEOUT,
            moment=moment,
        )
        return ChallengeOutcome(
            status_code=409,
            message="验证已超时，点「继续学习」恢复",
            session_token=session.session_token,
            status=session.status,
        )
    session.status = SESSION_ACTIVE
    session.challenge_passed += 1
    session.challenge_id = None
    session.challenge_deadline_at = None
    session.challenge_issued_at = None
    session.challenge_progress_seconds = 0.0
    session.challenge_threshold_seconds = learn_timing.challenge_threshold(
        settings.learn_challenge_interval_minutes, roll=random.uniform(-0.25, 0.25)
    )
    session.last_heartbeat_at = moment
    await _record_event(
        db,
        employee_no=employee_no,
        assignment_id=session.assignment_id,
        lesson_id=session.lesson_id,
        session_id=session.id,
        event_type=EVENT_CHALLENGE_PASSED,
        moment=moment,
    )
    return ChallengeOutcome(
        status_code=200,
        message=None,
        session_token=session.session_token,
        status=session.status,
    )


async def pass_face_challenge(
    db: AsyncSession,
    *,
    employee_no: str,
    challenge_id: uuid.UUID,
    image: bytes,
    settings: Any,
    moment: datetime | None = None,
    face_verifier: FaceVerifier | None = None,
) -> dict[str, Any]:
    """提交人脸核验照（L4-03）：活体（可选）→ 与底照比对 → 过线通过。

    - 通过：回进行中；人脸进度清零＋阈值重掷；点按进度清零（人脸优先规则）；
      记 passed 抓拍；服务失败计数清零。
    - 活体不过/相似度不够：记抓拍、``face_attempts += 1``，还有机会就留在
      等验证（同一挑战可重试 2 次）；第 3 次失败转暂停＋标任务异常＋提醒卡。
    - 服务故障：不计入 attempts（不罚工人），记入降级窗口；提示稍后再试。
    """
    moment = moment or now()
    session = (
        await db.execute(
            select(LearnSession)
            .where(
                LearnSession.challenge_id == challenge_id,
                LearnSession.employee_no == employee_no,
                LearnSession.is_deleted.is_(False),
            )
            .with_for_update()
        )
    ).scalar_one_or_none()
    if session is None:
        raise NotFoundException("验证", str(challenge_id))
    if session.status != SESSION_AWAITING_CHALLENGE or session.challenge_type != CHALLENGE_FACE:
        raise AppException(status_code=409, message="这个验证已经处理过了")
    assignment = await _assignment_of(db, session)
    lesson = await _lesson_of(db, session)
    if session.challenge_deadline_at is not None and moment > session.challenge_deadline_at:
        await _pause_for_face(
            db,
            session=session,
            assignment=assignment,
            lesson=lesson,
            reason=FACE_PAUSE_TIMEOUT,
            settings=settings,
            moment=moment,
            with_card=False,
        )
        raise AppException(status_code=409, message="人脸核验已超时，点「继续学习」重新核验")

    face = await _face_context(db, settings, employee_no=employee_no, verifier=face_verifier)
    verifier = face.verifier
    profile = face.profile
    if not face.usable or verifier is None or profile is None:
        # 等待期间降级/底照被重置：不放行也不罚，回退点按节奏
        session.status = SESSION_ACTIVE
        session.challenge_id = None
        session.challenge_deadline_at = None
        session.challenge_issued_at = None
        session.challenge_type = None
        session.last_heartbeat_at = moment
        logger.info("safety 人脸核验等待期间不可用（%s），会话回点按：%s", face.reason, session.id)
        return {"session_token": session.session_token, "status": session.status}

    from app.modules.safety.service import learn_enroll  # noqa: PLC0415

    base_image = await learn_enroll.read_base_photo(profile)
    if base_image is None:
        # 底照对象丢了：按服务故障处理（不罚工人）
        face_availability.availability.record_failure()
        raise AppException(status_code=502, message="底照读取失败，请稍后再试或联系管理员")

    threshold = float(settings.learn_face_threshold)
    try:
        if settings.learn_face_liveness:
            liveness = await verifier.check_liveness(image)
            if not liveness.passed:
                await _fail_face_attempt(
                    db, session=session, assignment=assignment, lesson=lesson,
                    settings=settings, moment=moment,
                    result=SNAPSHOT_LIVENESS_FAILED, score=None, image=None,
                    message="活体检测没有通过，请在光线好的地方重拍",
                )
        compare = await verifier.compare(base_image, image, threshold=threshold)
        if compare.score < threshold:
            await _fail_face_attempt(
                db, session=session, assignment=assignment, lesson=lesson,
                settings=settings, moment=moment,
                result=SNAPSHOT_FAILED, score=compare.score, image=image,
                message="人脸比对没有通过，请正对镜头重试",
            )
    except FaceServiceError as error:
        face_availability.availability.record_failure()
        await learn_face_settings_sync(db, settings)
        raise AppException(status_code=502, message="人脸核验服务暂时不可用，请稍后再试") from error

    # ── 通过 ──
    face_availability.availability.record_success()
    await learn_face_settings_sync(db, settings)
    session.status = SESSION_ACTIVE
    session.face_passed += 1
    session.face_attempts = 0
    session.face_progress_seconds = 0.0
    session.face_threshold_seconds = _roll_face_threshold(settings)
    session.challenge_id = None
    session.challenge_deadline_at = None
    session.challenge_issued_at = None
    session.challenge_type = None
    session.challenge_progress_seconds = 0.0  # 人脸优先：通过后点按进度清零
    session.challenge_threshold_seconds = learn_timing.challenge_threshold(
        settings.learn_challenge_interval_minutes, roll=random.uniform(-0.25, 0.25)
    )
    session.last_heartbeat_at = moment
    await _save_face_snapshot(
        db, session=session, assignment=assignment,
        image=image, result=SNAPSHOT_PASSED, score=compare.score, moment=moment,
    )
    await _record_event(
        db,
        employee_no=employee_no,
        assignment_id=assignment.id,
        lesson_id=lesson.id,
        session_id=session.id,
        event_type=EVENT_FACE_PASSED,
        detail=f"score={compare.score:.1f}",
        moment=moment,
    )
    return {"session_token": session.session_token, "status": session.status}


async def _fail_face_attempt(
    db: AsyncSession,
    *,
    session: LearnSession,
    assignment: LearnAssignment,
    lesson: LearnLesson,
    settings: Any,
    moment: datetime,
    result: str,
    score: float | None,
    image: bytes | None,
    message: str,
) -> None:
    """一次失败尝试：留抓拍＋事件；用尽 3 次转暂停（标异常＋提醒卡）。"""
    session.face_attempts += 1
    await _save_face_snapshot(
        db, session=session, assignment=assignment,
        image=image, result=result, score=score, moment=moment,
    )
    await _record_event(
        db,
        employee_no=assignment.employee_no,
        assignment_id=assignment.id,
        lesson_id=lesson.id,
        session_id=session.id,
        event_type=EVENT_FACE_FAILED,
        detail=f"attempt={session.face_attempts}/{FACE_MAX_ATTEMPTS} result={result}"
        + (f" score={score:.1f}" if score is not None else ""),
        moment=moment,
    )
    if session.face_attempts >= FACE_MAX_ATTEMPTS:
        await _pause_for_face(
            db,
            session=session,
            assignment=assignment,
            lesson=lesson,
            reason=FACE_PAUSE_FAILED,
            settings=settings,
            moment=moment,
            with_card=True,
        )
        raise AppException(
            status_code=409,
            message="人脸核验多次未通过，已暂停学习；管理员处理前可点「继续学习」重新核验",
        )
    raise AppException(status_code=422, message=message)


async def _assignment_of(db: AsyncSession, session: LearnSession) -> LearnAssignment:
    return (
        await db.execute(
            select(LearnAssignment).where(LearnAssignment.id == session.assignment_id)
        )
    ).scalar_one()


async def _lesson_of(db: AsyncSession, session: LearnSession) -> LearnLesson:
    return (
        await db.execute(
            select(LearnLesson).where(LearnLesson.id == session.lesson_id)
        )
    ).scalar_one()


async def learn_face_settings_sync(db: AsyncSession, settings: Any) -> None:
    """把降级窗口状态同步进 learn.face_warning（核验调用后统一走这里）。"""
    from app.modules.safety.service import learn_face  # noqa: PLC0415

    reason = face_availability.availability.failure_reason()
    await learn_face.face_availability.sync_face_warning(db, settings, reason)


async def resume_session(
    db: AsyncSession, *, employee_no: str, token: str, settings: Any,
    moment: datetime | None = None,
    face_verifier: FaceVerifier | None = None,
) -> dict[str, Any]:
    """暂停（验证超时/人脸未通过）后继续：恢复不补记。

    人脸暂停（challenge_type 仍是 face）：等价重新开课——人脸可用就立刻
    重发一次核验；期间已降级则退回点按节奏。
    """
    moment = moment or now()
    session, assignment, lesson, _progress = await _load_heartbeat_context(
        db, employee_no=employee_no, token=token
    )
    if session.status != SESSION_PAUSED:
        raise AppException(status_code=409, message="会话不在暂停状态")
    face_pause = session.challenge_type == CHALLENGE_FACE
    session.status = SESSION_ACTIVE
    session.challenge_progress_seconds = 0.0
    session.challenge_threshold_seconds = learn_timing.challenge_threshold(
        settings.learn_challenge_interval_minutes, roll=random.uniform(-0.25, 0.25)
    )
    session.last_heartbeat_at = moment
    if face_pause:
        session.challenge_type = None
        face = await _face_context(db, settings, employee_no=employee_no, verifier=face_verifier)
        if face.usable:
            await _issue_face_challenge(
                db, session=session, assignment=assignment, lesson=lesson,
                settings=settings, moment=moment,
            )
    return {
        "session_token": session.session_token,
        "status": session.status,
        "challenge": _challenge_view(session, settings),
    }


async def end_session(
    db: AsyncSession, *, employee_no: str, token: str, moment: datetime | None = None
) -> dict[str, Any]:
    """结束会话（离开页面时带 keepalive 发一次；没发到也不要紧——惰性判定兜底）。"""
    moment = moment or now()
    session, assignment, lesson, _progress = await _load_heartbeat_context(
        db, employee_no=employee_no, token=token
    )
    if session.status == SESSION_ENDED:
        return {"session_token": session.session_token, "status": SESSION_ENDED}
    session.status = SESSION_ENDED
    session.ended_at = moment
    session.end_reason = SESSION_END_NORMAL
    await _record_event(
        db,
        employee_no=employee_no,
        assignment_id=assignment.id,
        lesson_id=lesson.id,
        session_id=session.id,
        event_type=EVENT_SESSION_ENDED,
        moment=moment,
    )
    return {"session_token": session.session_token, "status": SESSION_ENDED}


async def finish_reading(
    db: AsyncSession,
    *,
    employee_no: str,
    assignment_id: uuid.UUID,
    lesson_id: uuid.UUID,
    moment: datetime | None = None,
) -> dict[str, Any]:
    """教材「我已读完」：到过末页才生效；学完判定接完成链。"""
    moment = moment or now()
    assignment = (
        await db.execute(
            select(LearnAssignment).where(
                LearnAssignment.id == assignment_id,
                LearnAssignment.is_deleted.is_(False),
            )
        )
    ).scalar_one_or_none()
    if assignment is None or assignment.employee_no != employee_no:
        raise AppException(status_code=403, message="这不是你的学习任务")
    if assignment.status == ASSIGNMENT_RECALLED:
        raise AppException(status_code=409, message="任务已撤回，不能继续学习")
    lesson = (
        await db.execute(
            select(LearnLesson).where(
                LearnLesson.id == lesson_id, LearnLesson.is_deleted.is_(False)
            )
        )
    ).scalar_one_or_none()
    if lesson is None or lesson.course_id != assignment.course_id:
        raise NotFoundException("小节", str(lesson_id))
    progress = await _ensure_progress_row(db, assignment, lesson)
    if lesson.lesson_type != LESSON_DOC:
        raise AppException(status_code=422, message="只有教材需要点「我已读完」")
    media = (
        (
            await db.execute(
                select(LearnMedia).where(
                    LearnMedia.id == lesson.media_id, LearnMedia.is_deleted.is_(False)
                )
            )
        ).scalar_one_or_none()
        if lesson.media_id is not None
        else None
    )
    page_count = media.page_count if media is not None else None
    max_page = progress.doc_max_page or 0
    if page_count is None:
        # 页数未知＝媒体缺失或还没取到页数：要求当前媒体可学才允许「读完」
        if media is None or media.status not in MEDIA_PUBLISHABLE_STATUSES:
            raise AppException(status_code=409, message="这一节的内容还没准备好，稍后再来")
    elif max_page < page_count:
        raise AppException(status_code=422, message="还没有读到最后一页")
    if not progress.completed:
        progress.completed = True
        progress.completed_at = moment
        await _record_event(
            db,
            employee_no=employee_no,
            assignment_id=assignment.id,
            lesson_id=lesson.id,
            event_type=EVENT_LESSON_COMPLETED,
            moment=moment,
        )
        await _check_assignment_completed(db, assignment=assignment, moment=moment)
    return {"completed": True}


async def worker_challenge_stats(db: AsyncSession, employee_no: str) -> dict[str, int]:
    """这个人的验证汇总（学习记录页「随机验证 N 次 · 全部响应／M 次超时」）。"""
    row = (
        await db.execute(
            select(
                func.sum(LearnSession.challenge_issued),
                func.sum(LearnSession.challenge_passed),
                func.sum(LearnSession.challenge_timeout),
            ).where(
                LearnSession.employee_no == employee_no,
                LearnSession.is_deleted.is_(False),
            )
        )
    ).one()
    issued = int(row[0] or 0)
    timeout = int(row[2] or 0)
    return {"issued": issued, "passed": int(row[1] or 0), "timeout": timeout, "all_responded": issued > 0 and timeout == 0}


async def worker_media_for_lesson(
    db: AsyncSession, employee_no: str, lesson_id: uuid.UUID
) -> LearnMedia:
    """工人要取的小节媒体：必须在他的任务里、属于任务课程、当前可学。"""
    assignment_rows = (
        await db.execute(
            select(LearnAssignment).where(
                LearnAssignment.employee_no == employee_no,
                LearnAssignment.is_deleted.is_(False),
                LearnAssignment.status != ASSIGNMENT_RECALLED,
            )
        )
    ).scalars().all()
    course_ids = {row.course_id for row in assignment_rows}
    lesson = (
        await db.execute(
            select(LearnLesson).where(
                LearnLesson.id == lesson_id,
                LearnLesson.is_deleted.is_(False),
            )
        )
    ).scalar_one_or_none()
    if lesson is None or lesson.course_id not in course_ids:
        raise AppException(status_code=403, message="这一节不在你的学习任务里")
    if lesson.media_id is None:
        raise NotFoundException("媒体", str(lesson_id))
    media = (
        await db.execute(
            select(LearnMedia).where(
                LearnMedia.id == lesson.media_id,
                LearnMedia.is_deleted.is_(False),
            )
        )
    ).scalar_one_or_none()
    if media is None or media.status not in MEDIA_PUBLISHABLE_STATUSES:
        raise AppException(status_code=409, message="这一节的内容还没准备好")
    return media


async def worker_assignment_counts(db: AsyncSession, course_ids: list[uuid.UUID]) -> dict[uuid.UUID, dict[str, int]]:
    """课程维度指派聚合（课程库列表的「已指派 n 人 / 完成 m」）。"""
    if not course_ids:
        return {}
    rows = (
        await db.execute(
            select(
                LearnAssignment.course_id,
                func.count(),
                func.sum(func.cast(LearnAssignment.status == ASSIGNMENT_COMPLETED, Integer)),
            )
            .where(
                LearnAssignment.course_id.in_(course_ids),
                LearnAssignment.is_deleted.is_(False),
                LearnAssignment.status != ASSIGNMENT_RECALLED,
            )
            .group_by(LearnAssignment.course_id)
        )
    ).all()
    return {
        row[0]: {"assigned": int(row[1]), "completed": int(row[2] or 0)} for row in rows
    }
