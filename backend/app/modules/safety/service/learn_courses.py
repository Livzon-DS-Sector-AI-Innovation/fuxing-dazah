"""课程与小节管理：CRUD、发布校验、下架、删除、换媒体（版本 +1）、留痕。

发布校验（拍板 Q5A，收紧版）：课程至少 1 个小节；每个小节（不分必修选修）都
挂了媒体且媒体状态为「就绪/未转码」；不满足逐个列出卡住的小节。
已发布课程（拍板 Q6A）：改标题/简介/级次/必修选修直接生效；删小节直接生效；
换媒体要小节版本 +1（学员重学，留痕）；不能删，先下架。
旧媒体（拍板 Q7B）：不再被任何小节引用的媒体软删记录；文件删除必须发生在
DB 提交之后——由处理轮的「软删媒体对象清理」兜底（≤30 秒，幂等），所以本
服务只软删记录、不碰存储文件。
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass, field

from sqlalchemy import Select, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppException, NotFoundException
from app.core.time import now
from app.modules.safety.constants import (
    COURSE_DRAFT,
    COURSE_PUBLISHED,
    COURSE_UNPUBLISHED,
    LESSON_VIDEO,
    MEDIA_IN_FLIGHT_STATUSES,
    MEDIA_PUBLISHABLE_STATUSES,
)
from app.modules.safety.models import LearnCourse, LearnLesson, LearnMedia
from app.modules.safety.schemas import (
    CourseCreateIn,
    CourseDetailOut,
    CourseUpdateIn,
    LessonCreateIn,
    LessonOut,
    LessonUpdateIn,
)
from app.modules.safety.service.change_log import Operator, record_change

logger = logging.getLogger(__name__)

#: 留痕的实体名（拍板 Q8A）
ENTITY_LEARN_COURSE = "learn_course"
COURSE_MAINTENANCE_REASON = "课程库维护"


# ── 课程 ──


async def create_course(
    db: AsyncSession, payload: CourseCreateIn, *, operator: Operator
) -> LearnCourse:
    """新建课程（落成草稿）。新建与改信息不留痕——留痕只限 Q8A 的四类操作。"""
    course = LearnCourse(
        title=payload.title.strip(),
        level_tag=payload.level_tag,
        is_required=payload.is_required,
        description=payload.description,
        status=COURSE_DRAFT,
    )
    db.add(course)
    await db.flush()
    return course


async def get_course(db: AsyncSession, course_id: uuid.UUID) -> LearnCourse | None:
    stmt = select(LearnCourse).where(
        LearnCourse.id == course_id,
        LearnCourse.is_deleted.is_(False),
    )
    return (await db.execute(stmt)).scalar_one_or_none()


async def update_course(
    db: AsyncSession, course_id: uuid.UUID, payload: CourseUpdateIn, *, operator: Operator
) -> LearnCourse:
    """改课程信息（已发布课程直接生效，拍板 Q6A）；不留痕（Q8A 四类之外）。"""
    course = await get_course(db, course_id)
    if course is None:
        raise NotFoundException("课程", str(course_id))
    if payload.title is not None:
        course.title = payload.title.strip()
    if payload.level_tag is not None:
        course.level_tag = payload.level_tag
    if payload.is_required is not None:
        course.is_required = payload.is_required
    if payload.description is not None:
        course.description = payload.description
    await db.flush()
    return (
        await db.execute(
            select(LearnCourse)
            .where(LearnCourse.id == course_id)
            .execution_options(populate_existing=True)
        )
    ).scalar_one()


async def publish_course(
    db: AsyncSession, course_id: uuid.UUID, *, operator: Operator
) -> LearnCourse:
    """发布：过不了发布校验就 422，消息逐个列出卡住的小节；已发布再发布回 409。"""
    course = await get_course(db, course_id)
    if course is None:
        raise NotFoundException("课程", str(course_id))
    if course.status == COURSE_PUBLISHED:
        raise AppException(status_code=409, message="课程已是发布状态，无需重复发布")
    blockers = await _publish_blockers(db, course_id)
    if blockers:
        raise AppException(
            status_code=422,
            message="还不能发布：" + "；".join(blockers),
        )
    old_status = course.status
    course.status = COURSE_PUBLISHED
    course.published_at = now()
    await db.flush()
    await record_change(
        db,
        archive_id=None,
        entity=ENTITY_LEARN_COURSE,
        entity_id=str(course.id),
        field_name="publish",
        old_value=old_status,
        new_value=COURSE_PUBLISHED,
        operator=operator,
        reason=COURSE_MAINTENANCE_REASON,
    )
    await db.flush()
    return (
        await db.execute(
            select(LearnCourse)
            .where(LearnCourse.id == course_id)
            .execution_options(populate_existing=True)
        )
    ).scalar_one()


async def unpublish_course(
    db: AsyncSession, course_id: uuid.UUID, *, operator: Operator
) -> LearnCourse:
    course = await get_course(db, course_id)
    if course is None:
        raise NotFoundException("课程", str(course_id))
    if course.status != COURSE_PUBLISHED:
        raise AppException(status_code=409, message="只有已发布的课程能下架")
    course.status = COURSE_UNPUBLISHED
    await db.flush()
    await record_change(
        db,
        archive_id=None,
        entity=ENTITY_LEARN_COURSE,
        entity_id=str(course.id),
        field_name="unpublish",
        old_value=COURSE_PUBLISHED,
        new_value=COURSE_UNPUBLISHED,
        operator=operator,
        reason=COURSE_MAINTENANCE_REASON,
    )
    await db.flush()
    return (
        await db.execute(
            select(LearnCourse)
            .where(LearnCourse.id == course_id)
            .execution_options(populate_existing=True)
        )
    ).scalar_one()


async def delete_course(
    db: AsyncSession, course_id: uuid.UUID, *, operator: Operator
) -> None:
    """删除（仅草稿/已下架）：连带小节软删、释放媒体；课程本体软删并留痕。"""
    course = await get_course(db, course_id)
    if course is None:
        raise NotFoundException("课程", str(course_id))
    if course.status == COURSE_PUBLISHED:
        raise AppException(status_code=409, message="已发布的课程不能删除，请先下架")
    lessons = (await db.execute(_lessons_stmt(course_id))).scalars().all()
    for lesson in lessons:
        lesson.is_deleted = True
        if lesson.media_id is not None:
            await _release_media(db, lesson.media_id)
    course.is_deleted = True
    await db.flush()
    await record_change(
        db,
        archive_id=None,
        entity=ENTITY_LEARN_COURSE,
        entity_id=str(course.id),
        field_name="delete",
        old_value=course.title,
        new_value=None,
        operator=operator,
        reason=COURSE_MAINTENANCE_REASON,
    )
    await db.flush()


async def _publish_blockers(db: AsyncSession, course_id: uuid.UUID) -> list[str]:
    """发布校验的拒绝原因列表（空列表＝可发布）；带小节序号，照规格示例文案。"""
    lessons = (await db.execute(_lessons_stmt(course_id).order_by(LearnLesson.position))).scalars().all()
    if not lessons:
        return ["课程还没有小节"]
    media_map = await fetch_media_map(
        db, [lesson.media_id for lesson in lessons if lesson.media_id is not None]
    )
    blockers: list[str] = []
    for lesson in lessons:
        if lesson.media_id is None:
            blockers.append(f"小节 {lesson.position}《{lesson.title}》还没有挂媒体")
            continue
        media = media_map.get(lesson.media_id)
        if media is None:
            blockers.append(f"小节 {lesson.position}《{lesson.title}》挂的媒体已不存在")
        elif media.status not in MEDIA_PUBLISHABLE_STATUSES:
            label = "还在转码中" if media.status in MEDIA_IN_FLIGHT_STATUSES else "处理失败"
            blockers.append(f"小节 {lesson.position}《{lesson.title}》的媒体{label}")
    return blockers


async def list_courses(
    db: AsyncSession,
    *,
    level: str | None = None,
    status: str | None = None,
    keyword: str | None = None,
    page: int = 1,
    page_size: int = 20,
) -> tuple[list[LearnCourse], int]:
    stmt = select(LearnCourse).where(LearnCourse.is_deleted.is_(False))
    if level:
        stmt = stmt.where(LearnCourse.level_tag == level)
    if status:
        stmt = stmt.where(LearnCourse.status == status)
    if keyword:
        stmt = stmt.where(LearnCourse.title.ilike(f"%{keyword}%"))
    total = int(
        (await db.execute(select(func.count()).select_from(stmt.subquery()))).scalar_one()
    )
    rows = (
        await db.execute(
            stmt.order_by(LearnCourse.updated_at.desc(), LearnCourse.id)
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
    ).scalars()
    return list(rows), total


# ── 小节 ──


def _lessons_stmt(course_id: uuid.UUID) -> Select[tuple[LearnLesson]]:
    return select(LearnLesson).where(
        LearnLesson.course_id == course_id,
        LearnLesson.is_deleted.is_(False),
    )


async def list_lessons(db: AsyncSession, course_id: uuid.UUID) -> list[LearnLesson]:
    rows = (
        await db.execute(_lessons_stmt(course_id).order_by(LearnLesson.position))
    ).scalars()
    return list(rows)


async def _require_media(db: AsyncSession, media_id: uuid.UUID) -> LearnMedia:
    media = (
        await db.execute(
            select(LearnMedia).where(
                LearnMedia.id == media_id,
                LearnMedia.is_deleted.is_(False),
            )
        )
    ).scalar_one_or_none()
    if media is None:
        raise NotFoundException("媒体", str(media_id))
    return media


def _type_matches(lesson_type: str, media: LearnMedia) -> bool:
    return (lesson_type == LESSON_VIDEO) == (media.media_type == LESSON_VIDEO)


async def add_lesson(
    db: AsyncSession, course_id: uuid.UUID, payload: LessonCreateIn, *, operator: Operator
) -> LearnLesson:
    course = await get_course(db, course_id)
    if course is None:
        raise NotFoundException("课程", str(course_id))
    media: LearnMedia | None = None
    if payload.media_id is not None:
        media = await _require_media(db, payload.media_id)
        if not _type_matches(payload.lesson_type, media):
            raise AppException(status_code=422, message="媒体类型与小节类型不匹配")
        if course.status == COURSE_PUBLISHED and media.status not in MEDIA_PUBLISHABLE_STATUSES:
            raise AppException(
                status_code=422,
                message="已发布课程的新小节必须挂「就绪/未转码」的媒体",
            )
    position = await _next_position(db, course_id)
    lesson = LearnLesson(
        course_id=course_id,
        title=payload.title.strip(),
        lesson_type=payload.lesson_type,
        media_id=payload.media_id,
        position=position,
    )
    db.add(lesson)
    await db.flush()
    return lesson


async def _next_position(db: AsyncSession, course_id: uuid.UUID) -> int:
    current = (
        await db.execute(
            select(func.max(LearnLesson.position)).where(
                LearnLesson.course_id == course_id,
                LearnLesson.is_deleted.is_(False),
            )
        )
    ).scalar_one()
    return int(current or 0) + 1


async def get_lesson(db: AsyncSession, lesson_id: uuid.UUID) -> LearnLesson | None:
    stmt = select(LearnLesson).where(
        LearnLesson.id == lesson_id,
        LearnLesson.is_deleted.is_(False),
    )
    return (await db.execute(stmt)).scalar_one_or_none()


async def update_lesson(
    db: AsyncSession, lesson_id: uuid.UUID, payload: LessonUpdateIn, *, operator: Operator
) -> LearnLesson:
    """改标题（版本不变）；带 media_id 即换媒体（版本 +1、留痕、旧媒体释放）。"""
    lesson = await get_lesson(db, lesson_id)
    if lesson is None:
        raise NotFoundException("小节", str(lesson_id))
    course = await get_course(db, lesson.course_id)
    if course is None:
        raise NotFoundException("课程", str(lesson.course_id))

    if payload.media_id is not None and payload.media_id != lesson.media_id:
        new_media = await _require_media(db, payload.media_id)
        if not _type_matches(lesson.lesson_type, new_media):
            raise AppException(status_code=422, message="媒体类型与小节类型不匹配")
        if course.status == COURSE_PUBLISHED and new_media.status not in MEDIA_PUBLISHABLE_STATUSES:
            raise AppException(
                status_code=422,
                message="已发布课程的换媒体必须挂「就绪/未转码」的媒体（先等转码完成）",
            )
        old_media_id = lesson.media_id
        lesson.media_id = new_media.id
        lesson.version += 1
        await db.flush()
        await record_change(
            db,
            archive_id=None,
            entity=ENTITY_LEARN_COURSE,
            entity_id=str(course.id),
            field_name="lesson_media",
            old_value=str(old_media_id) if old_media_id else None,
            new_value=str(new_media.id),
            operator=operator,
            reason=COURSE_MAINTENANCE_REASON,
        )
        await db.flush()
        if old_media_id is not None:
            await _release_media(db, old_media_id)

    if payload.title is not None and payload.title.strip() != lesson.title:
        lesson.title = payload.title.strip()  # 改标题不加版本（进度不丢）

    await db.flush()
    return (
        await db.execute(
            select(LearnLesson)
            .where(LearnLesson.id == lesson_id)
            .execution_options(populate_existing=True)
        )
    ).scalar_one()


async def delete_lesson(
    db: AsyncSession, lesson_id: uuid.UUID, *, operator: Operator
) -> None:
    """删小节直接生效（已发布课程也如此，拍板 Q6A）；媒体释放；课程上留痕。"""
    lesson = await get_lesson(db, lesson_id)
    if lesson is None:
        raise NotFoundException("小节", str(lesson_id))
    course = await get_course(db, lesson.course_id)
    if course is None:
        raise NotFoundException("课程", str(lesson.course_id))
    lesson.is_deleted = True
    media_id = lesson.media_id
    await _renumber(db, lesson.course_id)
    await db.flush()
    await record_change(
        db,
        archive_id=None,
        entity=ENTITY_LEARN_COURSE,
        entity_id=str(course.id),
        field_name="lesson_delete",
        old_value=lesson.title,
        new_value=None,
        operator=operator,
        reason=COURSE_MAINTENANCE_REASON,
    )
    await db.flush()
    if media_id is not None:
        await _release_media(db, media_id)


async def reorder_lessons(
    db: AsyncSession, course_id: uuid.UUID, lesson_ids: list[uuid.UUID], *, operator: Operator
) -> list[LearnLesson]:
    """全量重排：传入的 id 序列必须是本课程全部未删小节（不多不少）。"""
    course = await get_course(db, course_id)
    if course is None:
        raise NotFoundException("课程", str(course_id))
    lessons = (await db.execute(_lessons_stmt(course_id))).scalars().all()
    by_id = {lesson.id: lesson for lesson in lessons}
    if sorted(lesson_ids) != sorted(by_id):
        raise AppException(
            status_code=422,
            message="重排列表必须恰好包含本课程的全部小节",
        )
    for position, lesson_id in enumerate(lesson_ids, 1):
        by_id[lesson_id].position = position
    await db.flush()
    return await list_lessons(db, course_id)


async def _renumber(db: AsyncSession, course_id: uuid.UUID) -> None:
    """删小节后把剩余小节的 position 重排成 1..n。"""
    lessons = await list_lessons(db, course_id)
    for position, lesson in enumerate(lessons, 1):
        lesson.position = position


# ── 媒体释放（Q7B：只软删记录，文件由处理轮兜底）──


async def _release_media(db: AsyncSession, media_id: uuid.UUID) -> None:
    """媒体不再被任何未删小节引用：软删记录；文件由处理轮兜底删除。"""
    ref_count = int(
        (
            await db.execute(
                select(func.count())
                .select_from(LearnLesson)
                .where(
                    LearnLesson.media_id == media_id,
                    LearnLesson.is_deleted.is_(False),
                )
            )
        ).scalar_one()
    )
    if ref_count > 0:
        return  # 还有别的小节在用（同一媒体可挂多节）
    media = (
        await db.execute(
            select(LearnMedia).where(
                LearnMedia.id == media_id,
                LearnMedia.is_deleted.is_(False),
            )
        )
    ).scalar_one_or_none()
    if media is None:
        return
    media.is_deleted = True
    await db.flush()


# ── 聚合（列表页与详情页）──


@dataclass(slots=True)
class CourseLessonStats:
    """一个课程的聚合：小节数、总时长（就绪/未转码）、各处理状态小节数。"""

    lesson_count: int = 0
    total_duration_seconds: float | None = None
    lesson_status_counts: dict[str, int] = field(default_factory=dict)


async def course_lesson_stats(
    db: AsyncSession, course_ids: list[uuid.UUID]
) -> dict[uuid.UUID, CourseLessonStats]:
    """每个课程的小节数、总时长（就绪/未转码）、各状态小节数。"""
    if not course_ids:
        return {}
    stmt = (
        select(
            LearnLesson.course_id,
            LearnMedia.status,
            func.count(),
            func.sum(LearnMedia.duration_seconds),
        )
        .select_from(LearnLesson)
        .join(LearnMedia, LearnMedia.id == LearnLesson.media_id, isouter=True)
        .where(
            LearnLesson.is_deleted.is_(False),
            LearnLesson.course_id.in_(course_ids),
        )
        .group_by(LearnLesson.course_id, LearnMedia.status)
    )
    stats: dict[uuid.UUID, CourseLessonStats] = {}
    for course_id, media_status, count, total_duration in (await db.execute(stmt)).all():
        bucket = stats.setdefault(course_id, CourseLessonStats())
        bucket.lesson_count += int(count)
        key = media_status if media_status is not None else "unassigned"
        bucket.lesson_status_counts[key] = bucket.lesson_status_counts.get(key, 0) + int(count)
        if media_status in MEDIA_PUBLISHABLE_STATUSES and total_duration is not None:
            bucket.total_duration_seconds = (bucket.total_duration_seconds or 0.0) + float(
                total_duration
            )
    return stats


async def course_detail(db: AsyncSession, course_id: uuid.UUID) -> tuple[LearnCourse, list[LearnLesson]] | None:
    course = await get_course(db, course_id)
    if course is None:
        return None
    return course, await list_lessons(db, course_id)


async def course_detail_view(db: AsyncSession, course_id: uuid.UUID) -> dict[str, object] | None:
    """课程详情的完整对外视图（含小节与聚合）；router 直接返回这个 dict。"""
    detail = await course_detail(db, course_id)
    if detail is None:
        return None
    course, lessons = detail
    media_map = await fetch_media_map(
        db, [lesson.media_id for lesson in lessons if lesson.media_id is not None]
    )
    lesson_views = [
        LessonOut(
            id=lesson.id,
            course_id=lesson.course_id,
            title=lesson.title,
            lesson_type=lesson.lesson_type,
            media_id=lesson.media_id,
            media_status=media_map[lesson.media_id].status if lesson.media_id in media_map else None,
            media_filename=(
                media_map[lesson.media_id].original_filename if lesson.media_id in media_map else None
            ),
            version=lesson.version,
            position=lesson.position,
        )
        for lesson in lessons
    ]
    stats = (await course_lesson_stats(db, [course.id])).get(course.id) or CourseLessonStats()
    data = CourseDetailOut.model_validate(course).model_dump(mode="json")
    data.update(
        lessons=[view.model_dump(mode="json") for view in lesson_views],
        lesson_count=len(lesson_views),
        lesson_status_counts=stats.lesson_status_counts,
        total_duration_seconds=stats.total_duration_seconds,
    )
    return data


async def fetch_media_map(db: AsyncSession, media_ids: list[uuid.UUID]) -> dict[uuid.UUID, LearnMedia]:
    """按 id 批量取媒体（已过滤软删）；发布校验与详情页装配共用。"""
    if not media_ids:
        return {}
    rows = (
        await db.execute(
            select(LearnMedia).where(
                LearnMedia.id.in_(media_ids),
                LearnMedia.is_deleted.is_(False),
            )
        )
    ).scalars()
    return {media.id: media for media in rows}
