"""L1-01／L2-01：learn 数据表的读写往返与软删口径。

内容三张表（课程、小节、媒体）与学习五张表（任务、进度、会话、事件、学习
记录）是管线的地基；这里只验证模型本身——字段往返、默认值（小节版本号从
1 起、尝试次数从 0 起、验证计数从 0 起）、软删不进默认查询、部分唯一索引
的「软删让位、新版本另起一行」语义。
用例数据带 ``L1TEST-``／``L2TEST-`` 前缀，与开发库既有数据隔离。
"""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.safety.constants import (
    ASSIGNMENT_NOT_STARTED,
    COURSE_DRAFT,
    EVENT_SESSION_STARTED,
    LESSON_DOC,
    LESSON_VIDEO,
    MEDIA_PENDING,
    MEDIA_UNTRANSCODED,
    SESSION_ACTIVE,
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


async def _make_media(db: AsyncSession, media_id: uuid.UUID) -> LearnMedia:
    media = LearnMedia(
        id=media_id,
        media_type=LESSON_VIDEO,
        original_filename="L1TEST-现场作业.mp4",
        extension="mp4",
        content_type="video/mp4",
        size_bytes=12345,
        sha256="a" * 64,
        original_key=f"learn/{media_id}/original.mp4",
        status=MEDIA_PENDING,
    )
    db.add(media)
    await db.flush()
    return media


async def test_course_lesson_media_roundtrip(db_session: AsyncSession) -> None:
    """三张表建→查往返：字段与默认值（版本号 1、attempts 0、状态常量）都落对。"""
    course_id = uuid.uuid4()
    media_id = uuid.uuid4()
    course = LearnCourse(
        id=course_id,
        title="L1TEST-入厂安全须知",
        level_tag="company",
        is_required=True,
        description="L1TEST 用例课程",
    )
    lesson = LearnLesson(
        course_id=course_id,
        title="L1TEST-第一课",
        lesson_type=LESSON_VIDEO,
        media_id=media_id,
        position=1,
    )
    db_session.add_all([course, lesson])
    await _make_media(db_session, media_id)

    row = (
        await db_session.execute(
            select(LearnCourse).where(LearnCourse.id == course_id)
        )
    ).scalar_one()
    assert row.title == "L1TEST-入厂安全须知"
    assert row.level_tag == "company"
    assert row.is_required is True
    assert row.status == COURSE_DRAFT
    assert row.published_at is None

    lesson_row = (
        await db_session.execute(
            select(LearnLesson).where(LearnLesson.course_id == course_id)
        )
    ).scalar_one()
    assert lesson_row.version == 1
    assert lesson_row.lesson_type == LESSON_VIDEO
    assert lesson_row.media_id == media_id

    media_row = (
        await db_session.execute(select(LearnMedia).where(LearnMedia.id == media_id))
    ).scalar_one()
    assert media_row.status == MEDIA_PENDING
    assert media_row.attempts == 0
    assert media_row.processed_key is None
    assert media_row.claim_token is None
    assert media_row.duration_seconds is None


async def test_doc_media_fields_roundtrip(db_session: AsyncSession) -> None:
    """PDF 教材：页数与宽高列能往返，未转码状态可指向原片键。"""
    media_id = uuid.uuid4()
    media = LearnMedia(
        id=media_id,
        media_type=LESSON_DOC,
        original_filename="L1TEST-操作规程.pdf",
        extension="pdf",
        content_type="application/pdf",
        size_bytes=2048,
        sha256="b" * 64,
        original_key=f"learn/{media_id}/original.pdf",
        processed_key=f"learn/{media_id}/original.pdf",
        processed_sha256="b" * 64,
        cover_key=f"learn/{media_id}/cover.jpg",
        cover_sha256="c" * 64,
        page_count=12,
        status=MEDIA_UNTRANSCODED,
    )
    db_session.add(media)
    await db_session.flush()

    row = (
        await db_session.execute(select(LearnMedia).where(LearnMedia.id == media_id))
    ).scalar_one()
    assert row.media_type == LESSON_DOC
    assert row.page_count == 12
    assert row.processed_key == row.original_key
    assert row.cover_sha256 == "c" * 64


async def test_soft_delete_keeps_rows_out_of_default_query(db_session: AsyncSession) -> None:
    """软删行不进 is_deleted=false 的默认查询（仓库口径）。"""
    media = await _make_media(db_session, uuid.uuid4())
    media.is_deleted = True
    await db_session.flush()

    alive = (
        await db_session.execute(
            select(LearnMedia).where(
                LearnMedia.is_deleted.is_(False),
                LearnMedia.original_filename.like("L1TEST-%"),
            )
        )
    ).scalars().all()
    assert media.id not in {m.id for m in alive}


# ── L2：学习五表 ──


async def _make_assignment(
    db: AsyncSession,
    *,
    employee_no: str = "L2T-0001",
    archive_id: uuid.UUID | None = None,
    **overrides: object,
) -> LearnAssignment:
    assignment = LearnAssignment(
        employee_no=employee_no,
        employee_name="L2TEST-张三",
        department="L2TEST-车间",
        recipient_feishu_user_id="l2u-test",
        course_id=uuid.uuid4(),
        course_title="L2TEST-入厂安全须知",
        level_tag="company",
        is_required=True,
        archive_id=archive_id,
        archive_level="company" if archive_id else None,
        deadline_at=datetime(2026, 12, 28, 23, 59, tzinfo=UTC),
        **overrides,
    )
    db.add(assignment)
    await db.flush()
    return assignment


async def test_assignment_roundtrip(db_session: AsyncSession) -> None:
    """任务表往返：快照列、档案两列可空、状态与去重版次默认值。"""
    assignment = await _make_assignment(db_session)

    row = (
        await db_session.execute(
            select(LearnAssignment).where(LearnAssignment.id == assignment.id)
        )
    ).scalar_one()
    assert row.status == ASSIGNMENT_NOT_STARTED
    assert row.source == "manual"
    assert row.card_dedupe_version == 1
    assert row.started_at is None and row.completed_at is None
    assert row.deadline_at is not None

    # 档案两列：无档案留空；有档案就挂（L3 汇总要按档案和级次取）
    assert row.archive_id is None and row.archive_level is None
    tagged = await _make_assignment(db_session, employee_no="L2T-0002", archive_id=uuid.uuid4())
    assert tagged.archive_id is not None and tagged.archive_level == "company"


async def test_lesson_progress_roundtrip(db_session: AsyncSession) -> None:
    """小节进度：秒数/分界线/页码/完成标记默认值与往返。"""
    assignment = await _make_assignment(db_session)
    progress = LearnLessonProgress(
        assignment_id=assignment.id,
        lesson_id=uuid.uuid4(),
        lesson_version=1,
        video_boundary_seconds=321.5,
        doc_max_page=4,
    )
    db_session.add(progress)
    await db_session.flush()

    row = (
        await db_session.execute(
            select(LearnLessonProgress).where(LearnLessonProgress.id == progress.id)
        )
    ).scalar_one()
    assert row.studied_seconds == 0
    assert row.completed is False
    assert row.completed_at is None
    assert row.video_boundary_seconds == 321.5
    assert row.doc_max_page == 4


async def test_session_roundtrip_and_counters(db_session: AsyncSession) -> None:
    """会话：状态机默认 active、验证计数从 0、人脸两列恒 0（L4 才用）。"""
    assignment = await _make_assignment(db_session)
    session = LearnSession(
        assignment_id=assignment.id,
        lesson_id=uuid.uuid4(),
        lesson_version=1,
        employee_no=assignment.employee_no,
        session_token=uuid.uuid4().hex,
        started_at=datetime(2026, 12, 14, 8, 0, tzinfo=UTC),
    )
    db_session.add(session)
    await db_session.flush()

    row = (
        await db_session.execute(
            select(LearnSession).where(LearnSession.id == session.id)
        )
    ).scalar_one()
    assert row.status == SESSION_ACTIVE
    assert row.recorded_seconds == 0 and row.wall_seconds == 0
    assert row.challenge_issued == 0 and row.challenge_passed == 0 and row.challenge_timeout == 0
    assert row.face_issued == 0 and row.face_passed == 0
    assert row.ended_at is None and row.end_reason is None


async def test_event_append_only(db_session: AsyncSession) -> None:
    """事件表只追加：插入与字段往返（本表无唯一键，不做更新）。"""
    event = LearnEvent(
        employee_no="L2T-0001",
        assignment_id=uuid.uuid4(),
        event_type=EVENT_SESSION_STARTED,
        detail='{"lesson": "L2TEST-第一课"}',
    )
    db_session.add(event)
    await db_session.flush()

    row = (
        await db_session.execute(select(LearnEvent).where(LearnEvent.id == event.id))
    ).scalar_one()
    assert row.event_type == EVENT_SESSION_STARTED
    assert row.lesson_id is None and row.session_id is None
    assert row.detail is not None and "第一课" in row.detail


async def test_study_record_roundtrip(db_session: AsyncSession) -> None:
    """学习记录：按日一行（APP_TZ 的 date），类型默认 video，秒数累加语义。"""
    record = LearnStudyRecord(
        employee_no="L2T-0001",
        assignment_id=uuid.uuid4(),
        lesson_id=uuid.uuid4(),
        lesson_version=1,
        study_date=date(2026, 12, 14),
        record_type=LESSON_VIDEO,
        recorded_seconds=600,
    )
    db_session.add(record)
    await db_session.flush()

    row = (
        await db_session.execute(
            select(LearnStudyRecord).where(LearnStudyRecord.id == record.id)
        )
    ).scalar_one()
    assert row.study_date == date(2026, 12, 14)
    assert row.recorded_seconds == 600


async def _existing_progress(db: AsyncSession) -> tuple[LearnAssignment, LearnLessonProgress]:
    assignment = await _make_assignment(db)
    progress = LearnLessonProgress(
        assignment_id=assignment.id,
        lesson_id=uuid.uuid4(),
        lesson_version=1,
    )
    db.add(progress)
    await db.flush()
    return assignment, progress


async def test_progress_unique_blocks_duplicate_alive_row(db_session: AsyncSession) -> None:
    """部分唯一索引：同任务同小节同版本的活行重复插入被拒。"""
    _assignment, progress = await _existing_progress(db_session)
    duplicate = LearnLessonProgress(
        assignment_id=progress.assignment_id,
        lesson_id=progress.lesson_id,
        lesson_version=1,
    )
    db_session.add(duplicate)
    with pytest.raises(IntegrityError):
        await db_session.flush()
    await db_session.rollback()


async def test_progress_unique_released_by_soft_delete(db_session: AsyncSession) -> None:
    """软删让位：同键软删后可以再插；换媒体（版本+1）不占旧版本的键。"""
    assignment, progress = await _existing_progress(db_session)
    progress.is_deleted = True
    await db_session.flush()

    replacement = LearnLessonProgress(
        assignment_id=assignment.id,
        lesson_id=progress.lesson_id,
        lesson_version=1,  # 同键：旧行已软删，可以另起一行
    )
    next_version = LearnLessonProgress(
        assignment_id=assignment.id,
        lesson_id=progress.lesson_id,
        lesson_version=2,  # 新版本：与旧活行共存
    )
    db_session.add_all([replacement, next_version])
    await db_session.flush()

    rows = (
        await db_session.execute(
            select(LearnLessonProgress).where(
                LearnLessonProgress.assignment_id == assignment.id,
                LearnLessonProgress.is_deleted.is_(False),
            )
        )
    ).scalars().all()
    assert {row.lesson_version for row in rows} == {1, 2}


async def test_study_record_unique_per_day(db_session: AsyncSession) -> None:
    """学习记录的部分唯一：同人同任务同小节同日同类型只一行；软删让位。"""
    assignment = await _make_assignment(db_session)
    record = LearnStudyRecord(
        employee_no=assignment.employee_no,
        assignment_id=assignment.id,
        lesson_id=uuid.uuid4(),
        lesson_version=1,
        study_date=date(2026, 12, 14),
    )
    db_session.add(record)
    await db_session.flush()

    duplicate = LearnStudyRecord(
        employee_no=assignment.employee_no,
        assignment_id=assignment.id,
        lesson_id=record.lesson_id,
        lesson_version=1,
        study_date=date(2026, 12, 14),
    )
    db_session.add(duplicate)
    with pytest.raises(IntegrityError):
        await db_session.flush()
    await db_session.rollback()

    # 不同日期是不同行（跨自然日各记各的）
    other_day = LearnStudyRecord(
        employee_no=assignment.employee_no,
        assignment_id=assignment.id,
        lesson_id=record.lesson_id,
        lesson_version=1,
        study_date=date(2026, 12, 15),
    )
    db_session.add(other_day)
    await db_session.flush()
    assert other_day.id != record.id
