"""L1-07：课程与小节管理——CRUD、发布校验、下架、删除、版本规则、留痕、媒体释放。

版本规则直指 L2 的用法：同一个小节改标题十次，版本号不变；换一次媒体版本 +1；
同一门课的其它小节不受影响。媒体释放（Q7B）：旧媒体软删记录，文件由处理轮
兜底删除（文件删除必须发生在 DB 提交之后）。
"""

from __future__ import annotations

import uuid
from pathlib import Path

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.safety.constants import (
    COURSE_DRAFT,
    COURSE_PUBLISHED,
    COURSE_UNPUBLISHED,
    MEDIA_PENDING,
    MEDIA_READY,
)
from app.modules.safety.models import (
    ArchiveChangeLog,
    LearnCourse,
    LearnLesson,
    LearnMedia,
)
from app.modules.safety.service import learn_courses
from app.modules.safety.service.fakes_learn import FakeTranscoder
from app.modules.safety.service.learn_media_process import MediaProcessor
from app.modules.safety.service.learn_transcode import ProbeResult
from tests.modules.safety.conftest import SessionFactory, log_window

HD_PROBE = ProbeResult(codec_name="h264", audio_codec="aac", width=1280, height=720, duration_seconds=120.0)

READY_MP4 = b"\x00\x00\x00\x18ftypisom" + b"a" * 56
SECOND_MP4 = b"\x00\x00\x00\x18ftypisom" + b"b" * 56


async def _seed_media(
    db: AsyncSession,
    storage_root: Path,
    *,
    media_type: str = "video",
    extension: str = "mp4",
    content_type: str = "video/mp4",
    status: str = MEDIA_READY,
    payload: bytes = READY_MP4,
) -> LearnMedia:
    media_id = uuid.uuid4()
    original_key = f"learn/{media_id}/original.{extension}"
    media = LearnMedia(
        id=media_id,
        media_type=media_type,
        original_filename=f"L1TEST-{media_id.hex[:6]}.{extension}",
        extension=extension,
        content_type=content_type,
        size_bytes=len(payload),
        sha256="f" * 64,
        original_key=original_key,
        processed_key=original_key,
        processed_sha256="f" * 64,
        duration_seconds=120.0 if media_type == "video" else None,
        status=status,
    )
    db.add(media)
    await db.flush()
    path = storage_root / "safety" / original_key
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(payload)
    return media


async def _logs(db: AsyncSession, course_id: uuid.UUID) -> list[ArchiveChangeLog]:
    stmt = (
        select(ArchiveChangeLog)
        .where(
            ArchiveChangeLog.entity == "learn_course",
            ArchiveChangeLog.entity_id == str(course_id),
            ArchiveChangeLog.changed_at >= log_window.since,
        )
        .order_by(ArchiveChangeLog.changed_at, ArchiveChangeLog.field_name)
    )
    return list((await db.execute(stmt)).scalars().all())


async def _fetch_course(db: AsyncSession, course_id: uuid.UUID) -> LearnCourse:
    return (
        await db.execute(
            select(LearnCourse)
            .where(LearnCourse.id == course_id)
            .execution_options(populate_existing=True)
        )
    ).scalar_one()


async def _fetch_lesson(db: AsyncSession, lesson_id: uuid.UUID) -> LearnLesson:
    return (
        await db.execute(
            select(LearnLesson)
            .where(LearnLesson.id == lesson_id)
            .execution_options(populate_existing=True)
        )
    ).scalar_one()


async def _full_course(
    db: AsyncSession,
    storage_root: Path,
    *,
    lesson_count: int = 1,
    operator: object | None = None,
) -> tuple[LearnCourse, list[LearnLesson], list[LearnMedia]]:
    """一门有 n 个小节、全部挂就绪视频媒体的课程。"""
    course = LearnCourse(
        title="L1TEST-入厂安全须知", level_tag="company", is_required=True
    )
    db.add(course)
    await db.flush()
    medias: list[LearnMedia] = []
    lessons: list[LearnLesson] = []
    for index in range(lesson_count):
        media = await _seed_media(db, storage_root, payload=READY_MP4 + bytes([index]))
        lesson = LearnLesson(
            course_id=course.id,
            title=f"L1TEST-第{index + 1}节",
            lesson_type="video",
            media_id=media.id,
            position=index + 1,
        )
        db.add(lesson)
        await db.flush()
        medias.append(media)
        lessons.append(lesson)
    return course, lessons, medias


# ── CRUD ──


async def test_create_course_defaults_to_draft(db_client: AsyncClient, db_session: AsyncSession) -> None:
    res = await db_client.post(
        "/api/v1/safety/learn/courses",
        json={
            "title": "L1TEST-消防设施",
            "level_tag": "department",
            "is_required": False,
            "description": "L1TEST 用例",
        },
    )
    assert res.status_code == 200, res.text
    data = res.json()["data"]
    assert data["status"] == COURSE_DRAFT
    assert data["level_tag"] == "department"
    assert data["lesson_count"] == 0

    res = await db_client.get(f"/api/v1/safety/learn/courses/{data['id']}")
    assert res.status_code == 200
    assert res.json()["data"]["lessons"] == []


async def test_course_list_filters_and_aggregates(
    db_client: AsyncClient, db_session: AsyncSession, storage_root: Path
) -> None:
    course, lessons, medias = await _full_course(db_session, storage_root, lesson_count=2)
    # 第一节就绪 120 秒，第二节挂转码中的媒体（时长不计）
    medias[1].status = MEDIA_PENDING
    medias[1].duration_seconds = None
    await db_session.flush()

    res = await db_client.get("/api/v1/safety/learn/courses", params={"keyword": "L1TEST-入厂"})
    assert res.status_code == 200, res.text
    body = res.json()
    rows = [row for row in body["data"] if row["id"] == str(course.id)]
    assert len(rows) == 1
    row = rows[0]
    assert row["lesson_count"] == 2
    assert row["total_duration_seconds"] == pytest.approx(120.0)  # 只算就绪媒体
    assert row["lesson_status_counts"]["ready"] == 1
    assert row["lesson_status_counts"]["pending"] == 1

    res = await db_client.get(
        "/api/v1/safety/learn/courses", params={"level": "team"}
    )
    assert res.json()["meta"]["total"] == 0  # 级次筛掉


async def test_update_course_fields(
    db_client: AsyncClient, db_session: AsyncSession, storage_root: Path
) -> None:
    course, _lessons, _medias = await _full_course(db_session, storage_root)

    res = await db_client.put(
        f"/api/v1/safety/learn/courses/{course.id}",
        json={"title": "L1TEST-改名后", "is_required": False},
    )
    assert res.status_code == 200, res.text
    data = res.json()["data"]
    assert data["title"] == "L1TEST-改名后"
    assert data["is_required"] is False


# ── 发布校验（Q5A）──


async def test_publish_rejects_course_without_lessons(
    db_client: AsyncClient, db_session: AsyncSession
) -> None:
    course = LearnCourse(title="L1TEST-空课程", level_tag="common")
    db_session.add(course)
    await db_session.flush()

    res = await db_client.post(f"/api/v1/safety/learn/courses/{course.id}/publish")
    assert res.status_code == 422
    assert "还没有小节" in res.json()["message"]


async def test_publish_rejects_unattached_lesson(
    db_client: AsyncClient, db_session: AsyncSession, storage_root: Path
) -> None:
    course, _lessons, _medias = await _full_course(db_session, storage_root, lesson_count=1)
    orphan = LearnLesson(course_id=course.id, title="L1TEST-空节", lesson_type="doc", position=2)
    db_session.add(orphan)
    await db_session.flush()

    res = await db_client.post(f"/api/v1/safety/learn/courses/{course.id}/publish")
    assert res.status_code == 422
    assert "还没有挂媒体" in res.json()["message"]


async def test_publish_rejects_media_in_progress(
    db_client: AsyncClient, db_session: AsyncSession, storage_root: Path
) -> None:
    course, lessons, medias = await _full_course(db_session, storage_root, lesson_count=1)
    medias[0].status = "processing"
    await db_session.flush()

    res = await db_client.post(f"/api/v1/safety/learn/courses/{course.id}/publish")
    assert res.status_code == 422
    message = res.json()["message"]
    assert "还在转码中" in message
    assert lessons[0].title in message  # 提示卡在哪个小节


async def test_publish_rejects_failed_media(db_client: AsyncClient, db_session: AsyncSession, storage_root: Path) -> None:
    course, _lessons, medias = await _full_course(db_session, storage_root, lesson_count=1)
    medias[0].status = "failed"
    await db_session.flush()

    res = await db_client.post(f"/api/v1/safety/learn/courses/{course.id}/publish")
    assert res.status_code == 422
    assert "处理失败" in res.json()["message"]


async def test_publish_and_unpublish_flow_with_logs(
    db_client: AsyncClient, db_session: AsyncSession, storage_root: Path
) -> None:
    course, _lessons, _medias = await _full_course(db_session, storage_root, lesson_count=1)

    res = await db_client.post(f"/api/v1/safety/learn/courses/{course.id}/publish")
    assert res.status_code == 200, res.text
    assert res.json()["data"]["status"] == COURSE_PUBLISHED

    # 已发布不能删
    res = await db_client.delete(f"/api/v1/safety/learn/courses/{course.id}")
    assert res.status_code == 409

    # 下架 → 再发布
    res = await db_client.post(f"/api/v1/safety/learn/courses/{course.id}/unpublish")
    assert res.status_code == 200
    assert res.json()["data"]["status"] == COURSE_UNPUBLISHED

    res = await db_client.post(f"/api/v1/safety/learn/courses/{course.id}/publish")
    assert res.status_code == 200
    assert res.json()["data"]["status"] == COURSE_PUBLISHED

    fields = [row.field_name for row in await _logs(db_session, course.id)]
    assert fields == ["publish", "unpublish", "publish"]


# ── 删除 ──


async def test_delete_course_releases_media(
    db_client: AsyncClient,
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    storage_root: Path,
) -> None:
    course, lessons, medias = await _full_course(db_session, storage_root, lesson_count=1)

    res = await db_client.delete(f"/api/v1/safety/learn/courses/{course.id}")
    assert res.status_code == 200, res.text

    course_row = await _fetch_course(db_session, course.id)
    assert course_row.is_deleted is True
    lesson_row = await _fetch_lesson(db_session, lessons[0].id)
    assert lesson_row.is_deleted is True
    media_row = (
        await db_session.execute(
            select(LearnMedia).where(LearnMedia.id == medias[0].id)
        )
    ).scalar_one()
    assert media_row.is_deleted is True  # 软删记录

    # 处理轮兜底：软删媒体的对象文件被删（Q7B）
    proc = MediaProcessor(
        transcoder=FakeTranscoder(is_available=False), sessions=shared_session_factory
    )
    await proc.run_round()
    source = storage_root / "safety" / medias[0].original_key
    assert not source.exists()
    fields = [row.field_name for row in await _logs(db_session, course.id)]
    assert fields == ["delete"]
    await proc.stop()


# ── 小节：版本规则直指 L2 ──


async def test_retitle_does_not_bump_version(db_client: AsyncClient, db_session: AsyncSession, storage_root: Path) -> None:
    course, lessons, _medias = await _full_course(db_session, storage_root, lesson_count=1)
    lesson_id = lessons[0].id

    for round_no in range(10):
        res = await db_client.put(
            f"/api/v1/safety/learn/lessons/{lesson_id}",
            json={"title": f"L1TEST-改标题{round_no}"},
        )
        assert res.status_code == 200, res.text

    row = await _fetch_lesson(db_session, lesson_id)
    assert row.version == 1  # 改标题十次，版本号不变（进度不丢）
    assert row.title == "L1TEST-改标题9"


async def test_media_swap_bumps_version_and_other_lessons_unaffected(
    db_client: AsyncClient, db_session: AsyncSession, storage_root: Path
) -> None:
    course, lessons, _medias = await _full_course(db_session, storage_root, lesson_count=2)
    new_media = await _seed_media(db_session, storage_root, payload=SECOND_MP4)
    old_media_id = lessons[0].media_id  # 先存住：populate_existing 会刷新 lessons[0]

    res = await db_client.put(
        f"/api/v1/safety/learn/lessons/{lessons[0].id}",
        json={"media_id": str(new_media.id)},
    )
    assert res.status_code == 200, res.text
    assert res.json()["data"]["version"] == 2  # 换一次媒体，版本 +1

    row = await _fetch_lesson(db_session, lessons[0].id)
    assert row.version == 2 and row.media_id == new_media.id
    other = await _fetch_lesson(db_session, lessons[1].id)
    assert other.version == 1  # 其它小节不受影响

    # 旧媒体被释放：软删记录（文件由处理轮兜底）
    old_media = (
        await db_session.execute(
            select(LearnMedia).where(LearnMedia.id == old_media_id)
        )
    ).scalar_one()
    assert old_media.is_deleted is True

    fields = [row.field_name for row in await _logs(db_session, course.id)]
    assert fields == ["lesson_media"]


async def test_media_swap_type_mismatch_rejected(
    db_client: AsyncClient, db_session: AsyncSession, storage_root: Path
) -> None:
    course, lessons, _medias = await _full_course(db_session, storage_root, lesson_count=1)
    pdf = await _seed_media(
        db_session, storage_root, media_type="doc", extension="pdf", content_type="application/pdf"
    )

    res = await db_client.put(
        f"/api/v1/safety/learn/lessons/{lessons[0].id}",
        json={"media_id": str(pdf.id)},
    )
    assert res.status_code == 422
    assert "类型不匹配" in res.json()["message"]


async def test_media_swap_on_published_course_requires_ready_media(
    db_client: AsyncClient, db_session: AsyncSession, storage_root: Path
) -> None:
    course, lessons, _medias = await _full_course(db_session, storage_root, lesson_count=1)
    await db_client.post(f"/api/v1/safety/learn/courses/{course.id}/publish")

    processing = await _seed_media(db_session, storage_root, payload=SECOND_MP4)
    processing.status = "processing"
    await db_session.flush()

    res = await db_client.put(
        f"/api/v1/safety/learn/lessons/{lessons[0].id}",
        json={"media_id": str(processing.id)},
    )
    assert res.status_code == 422
    assert "已发布" in res.json()["message"]

    ready = await _seed_media(db_session, storage_root, payload=SECOND_MP4)
    res = await db_client.put(
        f"/api/v1/safety/learn/lessons/{lessons[0].id}",
        json={"media_id": str(ready.id)},
    )
    assert res.status_code == 200  # 就绪的可以换


async def test_media_can_be_attached_after_upload(
    db_client: AsyncClient, db_session: AsyncSession, storage_root: Path
) -> None:
    """媒体可以先上传、后挂到小节上。"""
    course = LearnCourse(title="L1TEST-先传后挂", level_tag="team")
    db_session.add(course)
    await db_session.flush()
    media = await _seed_media(db_session, storage_root, status=MEDIA_PENDING)

    res = await db_client.post(
        f"/api/v1/safety/learn/courses/{course.id}/lessons",
        json={"title": "L1TEST-节", "lesson_type": "video", "media_id": str(media.id)},
    )
    assert res.status_code == 200, res.text
    data = res.json()["data"]
    assert data["media_status"] == MEDIA_PENDING  # 草稿课允许挂处理中的媒体
    assert data["position"] == 1


# ── 删小节与重排 ──


async def test_delete_lesson_renumbers_and_traces(
    db_client: AsyncClient,
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    storage_root: Path,
) -> None:
    course, lessons, medias = await _full_course(db_session, storage_root, lesson_count=3)

    res = await db_client.delete(f"/api/v1/safety/learn/lessons/{lessons[1].id}")
    assert res.status_code == 200, res.text

    remaining = await learn_courses.list_lessons(db_session, course.id)
    assert [lesson.position for lesson in remaining] == [1, 2]
    assert {lesson.title for lesson in remaining} == {"L1TEST-第1节", "L1TEST-第3节"}

    # 被删小节的媒体释放，处理轮兜底删文件
    proc = MediaProcessor(transcoder=FakeTranscoder(is_available=False), sessions=shared_session_factory)
    await proc.run_round()
    assert not (storage_root / "safety" / medias[1].original_key).exists()

    fields = [row.field_name for row in await _logs(db_session, course.id)]
    assert fields == ["lesson_delete"]
    await proc.stop()


async def test_reorder_lessons(db_client: AsyncClient, db_session: AsyncSession, storage_root: Path) -> None:
    course, lessons, _medias = await _full_course(db_session, storage_root, lesson_count=3)
    ordered = [lessons[2].id, lessons[0].id, lessons[1].id]

    res = await db_client.post(
        f"/api/v1/safety/learn/courses/{course.id}/lessons/reorder",
        json={"lesson_ids": [str(lesson_id) for lesson_id in ordered]},
    )
    assert res.status_code == 200, res.text
    positions = {item["id"]: item["position"] for item in res.json()["data"]}
    assert positions == {str(lessons[2].id): 1, str(lessons[0].id): 2, str(lessons[1].id): 3}

    # 传不完整的列表被拒
    res = await db_client.post(
        f"/api/v1/safety/learn/courses/{course.id}/lessons/reorder",
        json={"lesson_ids": [str(lessons[0].id)]},
    )
    assert res.status_code == 422


# ── 权限 ──


async def test_course_write_requires_manage_permission(
    db_client: AsyncClient, read_only_permissions: None
) -> None:
    res = await db_client.post(
        "/api/v1/safety/learn/courses",
        json={"title": "L1TEST-x", "level_tag": "common"},
    )
    assert res.status_code == 403

    res = await db_client.get("/api/v1/safety/learn/courses")
    assert res.status_code == 403  # read_only_permissions 里没有 learn:read


# ── L1 整改回归（验收 P3 小项）──


async def test_publish_twice_returns_409(
    db_client: AsyncClient, db_session: AsyncSession, storage_root: Path
) -> None:
    """已发布的课程再点发布回 409，不再重复落发布留痕。"""
    course, _lessons, _medias = await _full_course(db_session, storage_root, lesson_count=1)

    res = await db_client.post(f"/api/v1/safety/learn/courses/{course.id}/publish")
    assert res.status_code == 200, res.text
    res = await db_client.post(f"/api/v1/safety/learn/courses/{course.id}/publish")
    assert res.status_code == 409
    assert len(await _logs(db_session, course.id)) == 1  # 只有一条发布留痕


async def test_reorder_missing_course_returns_404(db_client: AsyncClient) -> None:
    """重排不存在的课程回 404，不是 422。"""
    res = await db_client.post(
        f"/api/v1/safety/learn/courses/{uuid.uuid4()}/lessons/reorder",
        json={"lesson_ids": [str(uuid.uuid4())]},
    )
    assert res.status_code == 404


async def test_blank_title_is_rejected(db_client: AsyncClient) -> None:
    """全空格标题先剥后校验：剥成空串被 min_length 拦下。"""
    res = await db_client.post(
        "/api/v1/safety/learn/courses",
        json={"title": "   ", "level_tag": "common"},
    )
    assert res.status_code == 422

    res = await db_client.post(
        "/api/v1/safety/learn/courses",
        json={"title": "  L1TEST-带空格  ", "level_tag": "common"},
    )
    assert res.status_code == 200, res.text
    assert res.json()["data"]["title"] == "L1TEST-带空格"


async def test_update_lesson_returns_media_status(
    db_client: AsyncClient, db_session: AsyncSession, storage_root: Path
) -> None:
    """PUT /lessons 的响应带 media_status（与 POST /lessons 一致）。"""
    course, lessons, _medias = await _full_course(db_session, storage_root, lesson_count=1)

    res = await db_client.put(
        f"/api/v1/safety/learn/lessons/{lessons[0].id}",
        json={"title": "L1TEST-改标题"},
    )
    assert res.status_code == 200, res.text
    data = res.json()["data"]
    assert data["media_status"] == MEDIA_READY
    assert data["media_filename"] is not None
