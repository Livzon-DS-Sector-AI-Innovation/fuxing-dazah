"""L1-01：learn 三张表的读写往返与软删口径。

课程、小节、媒体三张表是 L1 管线的地基；这里只验证模型本身——
字段往返、默认值（小节版本号从 1 起、尝试次数从 0 起）、软删不进默认查询。
用例数据带 ``L1TEST-`` 前缀，与开发库既有数据隔离。
"""

from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.safety.constants import (
    COURSE_DRAFT,
    LESSON_DOC,
    LESSON_VIDEO,
    MEDIA_PENDING,
    MEDIA_UNTRANSCODED,
)
from app.modules.safety.models import LearnCourse, LearnLesson, LearnMedia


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
