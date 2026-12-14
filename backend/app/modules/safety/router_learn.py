"""安全模块在线学习子域的 HTTP 路由（/safety/learn/*）。

只做 HTTP 层：入参、权限、调 service、统一响应。由模块 ``router.py`` include，
``app/api/router.py`` 不感知。读接口用 ``safety:learn:read``，写接口用
``safety:learn:manage``；取流接口只认 cookie 登录态（``<video>`` 带不了请求头）。
"""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.exceptions import NotFoundException
from app.core.response import paginated_response, success_response
from app.modules.safety.models import LearnCourse
from app.modules.safety.schemas import (
    CourseCreateIn,
    CourseOut,
    CourseUpdateIn,
    LearnMediaOut,
    LessonCreateIn,
    LessonOut,
    LessonReorderIn,
    LessonUpdateIn,
)
from app.modules.safety.service import (
    learn_courses,
    learn_media_process,
    learn_media_upload,
    learn_stream,
)
from app.modules.safety.service.change_log import Operator
from app.modules.safety.service.config import load_settings
from app.platform.identity.models import User
from app.platform.permission.deps import require_permission

router = APIRouter(prefix="/learn")

ReadLearn = Annotated[User, Depends(require_permission("safety:learn:read"))]
ManageLearn = Annotated[User, Depends(require_permission("safety:learn:manage"))]
DbSession = Annotated[AsyncSession, Depends(get_db)]


@router.post("/media", summary="上传媒体（请求体即文件内容；大小上限取设置 learn.max_upload_mb）")
async def upload_media(
    user: ManageLearn,
    request: Request,
    db: DbSession,
    filename: str = Query(description="原文件名（带扩展名）"),
) -> JSONResponse:
    settings = await load_settings(db)
    media = await learn_media_upload.upload_media(
        db,
        request,
        filename=filename,
        max_bytes=settings.learn_max_upload_mb * 1024 * 1024,
    )
    return success_response(
        data=LearnMediaOut.model_validate(media).model_dump(mode="json"),
        message="上传完成，等待处理",
    )


@router.get(
    "/media/status",
    summary="媒体处理状态汇总（转码工具可用性、六态计数、在跑任务数）",
)  # 固定路径要先于 /media/{media_id} 注册，否则 status 会被当 UUID
async def media_status(_user: ReadLearn, db: DbSession) -> JSONResponse:
    processor = learn_media_process.media_processor
    return success_response(
        data={
            "ffmpeg_available": await processor.transcoder.available(),
            "busy": processor.busy_count,
            "counts": await learn_media_process.media_status_counts(db),
        }
    )


@router.get("/media", summary="媒体列表（编辑页选已有媒体用；类型/状态/文件名筛选）")
async def list_media(
    _user: ReadLearn,
    db: DbSession,
    media_type: str | None = Query(default=None, description="video/doc"),
    status_: str | None = Query(default=None, alias="status", description="处理状态"),
    keyword: str | None = Query(default=None, description="文件名关键字"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=200),
) -> JSONResponse:
    medias, total = await learn_media_upload.list_media(
        db, media_type=media_type, status=status_, keyword=keyword, page=page, page_size=page_size
    )
    return paginated_response(
        data=[LearnMediaOut.model_validate(media).model_dump(mode="json") for media in medias],
        page=page,
        page_size=page_size,
        total=total,
    )


@router.get("/media/{media_id}", summary="媒体详情（处理状态、错误摘要）")
async def get_media(
    _user: ReadLearn, db: DbSession, media_id: uuid.UUID
) -> JSONResponse:
    media = await learn_media_upload.get_media(db, media_id)
    if media is None:
        raise NotFoundException("媒体", str(media_id))
    return success_response(data=LearnMediaOut.model_validate(media).model_dump(mode="json"))


@router.post(
    "/media/{media_id}/reprocess",
    summary="重新处理媒体（失败/未转码/就绪 → 待处理；次数清零并马上认领）",
)
async def reprocess_media(
    _user: ManageLearn, db: DbSession, media_id: uuid.UUID
) -> JSONResponse:
    media = await learn_media_process.reprocess_media(db, media_id)
    # 不等 30 秒一轮的定时任务，马上认领
    await learn_media_process.media_processor.run_round()
    return success_response(
        data=LearnMediaOut.model_validate(media).model_dump(mode="json"),
        message="已安排重新处理",
    )


# ── 取流（GET+HEAD；<video> 只认 cookie 登录态）──


async def _stream_response(
    request: Request,
    db: AsyncSession,
    media_id: uuid.UUID,
    variant: str,
) -> Response:
    media = await learn_media_upload.get_media(db, media_id)
    if media is None:
        raise NotFoundException("媒体", str(media_id))
    return await learn_stream.serve_media_stream(
        media,
        variant=variant,
        range_header=request.headers.get("range"),
        if_none_match=request.headers.get("if-none-match"),
        if_range=request.headers.get("if-range"),
        head_only=request.method == "HEAD",
        db=db,
    )


@router.api_route(
    "/media/{media_id}/video",
    methods=["GET", "HEAD"],
    summary="视频取流（成品；未转码给原片。Range/HEAD/ETag/304）",
)
async def stream_video(
    _user: ReadLearn, request: Request, db: DbSession, media_id: uuid.UUID
) -> Response:
    return await _stream_response(request, db, media_id, "video")


@router.api_route(
    "/media/{media_id}/file",
    methods=["GET", "HEAD"],
    summary="教材取流（PDF/图片原文件，内联显示）",
)
async def stream_file(
    _user: ReadLearn, request: Request, db: DbSession, media_id: uuid.UUID
) -> Response:
    return await _stream_response(request, db, media_id, "file")


@router.api_route(
    "/media/{media_id}/cover",
    methods=["GET", "HEAD"],
    summary="媒体封面",
)
async def stream_cover(
    _user: ReadLearn, request: Request, db: DbSession, media_id: uuid.UUID
) -> Response:
    return await _stream_response(request, db, media_id, "cover")


# ── 课程与小节 ──


def _course_out(course: LearnCourse, stats: dict[str, object]) -> CourseOut:
    """课程行＋聚合（小节数、总时长、各状态小节数）。"""
    data = CourseOut.model_validate(course).model_dump(mode="json")
    data.update(
        lesson_count=int(stats.get("lesson_count", 0)),
        total_duration_seconds=stats.get("total_duration_seconds"),
        lesson_status_counts=stats.get("lesson_status_counts", {}),
    )
    return CourseOut.model_validate(data)


@router.get("/courses", summary="课程列表（分页；按级次/状态/名称筛选；带小节数与状态聚合）")
async def list_courses(
    _user: ReadLearn,
    db: DbSession,
    level: str | None = Query(default=None, description="级次：company/department/team/common"),
    status_: str | None = Query(default=None, alias="status", description="课程状态"),
    keyword: str | None = Query(default=None, description="课程名称关键字"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=200),
) -> JSONResponse:
    courses, total = await learn_courses.list_courses(
        db, level=level, status=status_, keyword=keyword, page=page, page_size=page_size
    )
    stats = await learn_courses.course_lesson_stats(db, [course.id for course in courses])
    return paginated_response(
        data=[
            _course_out(course, stats.get(course.id, {})).model_dump(mode="json")
            for course in courses
        ],
        page=page,
        page_size=page_size,
        total=total,
    )


@router.post("/courses", summary="新建课程（落成草稿）")
async def create_course(
    user: ManageLearn, db: DbSession, payload: CourseCreateIn
) -> JSONResponse:
    course = await learn_courses.create_course(db, payload, operator=Operator.from_user(user))
    return success_response(data=CourseOut.model_validate(course).model_dump(mode="json"))


@router.get("/courses/{course_id}", summary="课程详情（含按顺序的小节与媒体状态）")
async def get_course(_user: ReadLearn, db: DbSession, course_id: uuid.UUID) -> JSONResponse:
    data = await learn_courses.course_detail_view(db, course_id)
    if data is None:
        raise NotFoundException("课程", str(course_id))
    return success_response(data=data)


@router.put("/courses/{course_id}", summary="改课程信息（已发布课程直接生效）")
async def update_course(
    user: ManageLearn, db: DbSession, course_id: uuid.UUID, payload: CourseUpdateIn
) -> JSONResponse:
    course = await learn_courses.update_course(db, course_id, payload, operator=Operator.from_user(user))
    return success_response(data=CourseOut.model_validate(course).model_dump(mode="json"))


@router.post("/courses/{course_id}/publish", summary="发布课程（每个小节的媒体就绪/未转码才能发）")
async def publish_course(
    user: ManageLearn, db: DbSession, course_id: uuid.UUID
) -> JSONResponse:
    course = await learn_courses.publish_course(db, course_id, operator=Operator.from_user(user))
    return success_response(data=CourseOut.model_validate(course).model_dump(mode="json"), message="已发布")


@router.post("/courses/{course_id}/unpublish", summary="下架课程")
async def unpublish_course(
    user: ManageLearn, db: DbSession, course_id: uuid.UUID
) -> JSONResponse:
    course = await learn_courses.unpublish_course(db, course_id, operator=Operator.from_user(user))
    return success_response(data=CourseOut.model_validate(course).model_dump(mode="json"), message="已下架")


@router.delete("/courses/{course_id}", summary="删除课程（仅草稿/已下架；连带小节与媒体释放）")
async def delete_course(
    user: ManageLearn, db: DbSession, course_id: uuid.UUID
) -> JSONResponse:
    await learn_courses.delete_course(db, course_id, operator=Operator.from_user(user))
    return success_response(data=None, message="已删除")


@router.post("/courses/{course_id}/lessons", summary="新增小节（可先建节后挂媒体）")
async def add_lesson(
    user: ManageLearn, db: DbSession, course_id: uuid.UUID, payload: LessonCreateIn
) -> JSONResponse:
    lesson = await learn_courses.add_lesson(db, course_id, payload, operator=Operator.from_user(user))
    data = LessonOut.model_validate(lesson).model_dump(mode="json")
    if lesson.media_id is not None:
        media_map = await learn_courses.fetch_media_map(db, [lesson.media_id])
        if lesson.media_id in media_map:
            data["media_status"] = media_map[lesson.media_id].status
            data["media_filename"] = media_map[lesson.media_id].original_filename
    return success_response(data=data)


@router.post(
    "/courses/{course_id}/lessons/reorder",
    summary="小节全量重排（按传入顺序写 position）",
)
async def reorder_lessons(
    user: ManageLearn, db: DbSession, course_id: uuid.UUID, payload: LessonReorderIn
) -> JSONResponse:
    lessons = await learn_courses.reorder_lessons(
        db, course_id, payload.lesson_ids, operator=Operator.from_user(user)
    )
    return success_response(
        data=[LessonOut.model_validate(lesson).model_dump(mode="json") for lesson in lessons]
    )


@router.put("/lessons/{lesson_id}", summary="改小节标题；带 media_id 即换媒体（小节版本 +1）")
async def update_lesson(
    user: ManageLearn, db: DbSession, lesson_id: uuid.UUID, payload: LessonUpdateIn
) -> JSONResponse:
    lesson = await learn_courses.update_lesson(db, lesson_id, payload, operator=Operator.from_user(user))
    return success_response(data=LessonOut.model_validate(lesson).model_dump(mode="json"))


@router.delete("/lessons/{lesson_id}", summary="删除小节（直接生效；媒体释放）")
async def delete_lesson(
    user: ManageLearn, db: DbSession, lesson_id: uuid.UUID
) -> JSONResponse:
    await learn_courses.delete_lesson(db, lesson_id, operator=Operator.from_user(user))
    return success_response(data=None, message="已删除")
