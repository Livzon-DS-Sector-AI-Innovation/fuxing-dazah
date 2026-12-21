"""安全模块在线学习子域的 HTTP 路由（/safety/learn/*）。

只做 HTTP 层：入参、权限、调 service、统一响应。由模块 ``router.py`` include，
``app/api/router.py`` 不感知。读接口用 ``safety:learn:read``，写接口用
``safety:learn:manage``；取流接口只认 cookie 登录态（``<video>`` 带不了请求头）。
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.exceptions import AppException, NotFoundException
from app.core.response import paginated_response, success_response
from app.core.time import APP_TZ
from app.modules.safety.constants import COURSE_PUBLISHED
from app.modules.safety.models import LearnAssignment, LearnCourse
from app.modules.safety.schemas import (
    AssignmentCreateIn,
    AssignmentCreateOut,
    AssignmentDeadlineIn,
    AssignmentDetailOut,
    AssignmentOut,
    CourseCreateIn,
    CourseOut,
    CourseUpdateIn,
    FaceLibraryPhotoOut,
    FaceLibraryUploadOut,
    FaceProfileResetIn,
    LearnMediaOut,
    LessonCreateIn,
    LessonOut,
    LessonReorderIn,
    LessonUpdateIn,
)
from app.modules.safety.service import (
    learn_assignments,
    learn_courses,
    learn_enroll,
    learn_face_library,
    learn_ledger,
    learn_media_process,
    learn_media_upload,
    learn_sessions,
    learn_snapshots,
    learn_stream,
    learn_xlsx,
)
from app.modules.safety.service.change_log import Operator
from app.modules.safety.service.config import load_settings
from app.modules.safety.service.learn_courses import CourseLessonStats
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


def _course_out(course: LearnCourse, stats: CourseLessonStats | None) -> CourseOut:
    """课程行＋聚合（小节数、总时长、各状态小节数）。"""
    bucket = stats or CourseLessonStats()
    data = CourseOut.model_validate(course).model_dump(mode="json")
    data.update(
        lesson_count=bucket.lesson_count,
        total_duration_seconds=bucket.total_duration_seconds,
        lesson_status_counts=bucket.lesson_status_counts,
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
    assignment_counts = await learn_sessions.worker_assignment_counts(db, [course.id for course in courses])
    return paginated_response(
        data=[
            _course_out(course, stats.get(course.id)).model_dump(mode="json")
            | {
                "assigned_count": assignment_counts.get(course.id, {}).get("assigned", 0),
                "assignment_completed_count": assignment_counts.get(course.id, {}).get("completed", 0),
            }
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
    data = LessonOut.model_validate(lesson).model_dump(mode="json")
    if lesson.media_id is not None:
        media_map = await learn_courses.fetch_media_map(db, [lesson.media_id])
        if lesson.media_id in media_map:
            data["media_status"] = media_map[lesson.media_id].status
            data["media_filename"] = media_map[lesson.media_id].original_filename
    return success_response(data=data)


@router.delete("/lessons/{lesson_id}", summary="删除小节（直接生效；媒体释放）")
async def delete_lesson(
    user: ManageLearn, db: DbSession, lesson_id: uuid.UUID
) -> JSONResponse:
    await learn_courses.delete_lesson(db, lesson_id, operator=Operator.from_user(user))
    return success_response(data=None, message="已删除")


# ── 学习任务（L2 指派）──


def _assignment_out(
    assignment: LearnAssignment, *, studied_seconds: int = 0, card_status: str | None = None
) -> AssignmentOut:
    data = AssignmentOut.model_validate(assignment).model_dump(mode="json")
    data["studied_seconds"] = studied_seconds
    data["card_status"] = card_status
    return AssignmentOut.model_validate(data)


async def _assignment_out_full(db: DbSession, assignment: LearnAssignment) -> AssignmentOut:
    """单个任务行带聚合（改截止／撤回／重发的响应与列表同一口径）。"""
    studied = await learn_assignments.studied_seconds_by_assignment(db, [assignment.id])
    cards = await learn_assignments.card_status_by_assignment(db, [assignment.id])
    return _assignment_out(
        assignment,
        studied_seconds=studied.get(assignment.id, 0),
        card_status=cards.get(assignment.id),
    )


@router.post("/assignments", summary="批量指派学习任务（一门课＋若干工号／部门；重复指派跳过未完成的人）")
async def create_assignments(
    user: ManageLearn, db: DbSession, payload: AssignmentCreateIn
) -> JSONResponse:
    course = await learn_courses.get_course(db, payload.course_id)
    if course is None:
        raise NotFoundException("课程", str(payload.course_id))
    if course.status != COURSE_PUBLISHED:
        raise AppException(status_code=422, message="只有已发布的课程能指派学习")
    outcome = await learn_assignments.assign_course(
        db,
        course=course,
        employee_nos=payload.employee_nos,
        departments=payload.departments,
        deadline_at=payload.deadline_at,
        operator=Operator.from_user(user),
    )
    await db.commit()
    return success_response(
        data=AssignmentCreateOut(
            created=len(outcome.created),
            skipped=outcome.skipped,
            no_account=outcome.no_account,
            unknown_targets=outcome.unknown_targets,
        ).model_dump(mode="json"),
        message=outcome.as_summary(),
    )


@router.get("/assignments", summary="任务列表（课程/状态/关键字筛选；带有效时长与发卡状态）")
async def list_assignments(
    _user: ReadLearn,
    db: DbSession,
    course_id: uuid.UUID | None = Query(default=None),
    status_: str | None = Query(default=None, alias="status"),
    keyword: str | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=200),
) -> JSONResponse:
    assignments, total = await learn_assignments.list_assignments(
        db, course_id=course_id, status=status_, keyword=keyword, page=page, page_size=page_size
    )
    studied = await learn_assignments.studied_seconds_by_assignment(
        db, [assignment.id for assignment in assignments]
    )
    cards = await learn_assignments.card_status_by_assignment(
        db, [assignment.id for assignment in assignments]
    )
    return paginated_response(
        data=[
            _assignment_out(
                assignment,
                studied_seconds=studied.get(assignment.id, 0),
                card_status=cards.get(assignment.id),
            ).model_dump(mode="json")
            for assignment in assignments
        ],
        page=page,
        page_size=page_size,
        total=total,
    )


@router.get("/assignments/{assignment_id}", summary="任务详情（每个小节的进度＋发卡状态）")
async def get_assignment(
    _user: ReadLearn, db: DbSession, assignment_id: uuid.UUID
) -> JSONResponse:
    detail = await learn_assignments.assignment_detail(db, assignment_id)
    if detail is None:
        raise NotFoundException("学习任务", str(assignment_id))
    return success_response(data=AssignmentDetailOut.model_validate(detail).model_dump(mode="json"))


@router.put("/assignments/{assignment_id}/deadline", summary="改任务的截止时间（传 null 取消限制）")
async def update_assignment_deadline(
    user: ManageLearn, db: DbSession, assignment_id: uuid.UUID, payload: AssignmentDeadlineIn
) -> JSONResponse:
    assignment = await learn_assignments.set_deadline(
        db, assignment_id, payload.deadline_at, operator=Operator.from_user(user)
    )
    out = await _assignment_out_full(db, assignment)
    await db.commit()
    return success_response(data=out.model_dump(mode="json"), message="截止时间已更新")


@router.post("/assignments/{assignment_id}/recall", summary="撤回任务（作废；进行中的会话结束；学习记录保留）")
async def recall_assignment(
    user: ManageLearn, db: DbSession, assignment_id: uuid.UUID
) -> JSONResponse:
    assignment = await learn_assignments.recall_assignment(
        db, assignment_id, operator=Operator.from_user(user)
    )
    out = await _assignment_out_full(db, assignment)
    await db.commit()
    return success_response(data=out.model_dump(mode="json"), message="已撤回")


@router.post("/assignments/{assignment_id}/reset", summary="重置任务（进度清零回到未开始；学习记录保留）")
async def reset_assignment(
    user: ManageLearn, db: DbSession, assignment_id: uuid.UUID
) -> JSONResponse:
    await learn_assignments.reset_assignment(db, assignment_id, operator=Operator.from_user(user))
    await db.commit()
    return success_response(data=None, message="已重置")


@router.post("/assignments/{assignment_id}/resend-card", summary="重发学习任务卡（去重键版次 +1）")
async def resend_assignment_card(
    user: ManageLearn, db: DbSession, assignment_id: uuid.UUID
) -> JSONResponse:
    assignment = await learn_assignments.resend_card(
        db, assignment_id, operator=Operator.from_user(user)
    )
    out = await _assignment_out_full(db, assignment)
    await db.commit()
    return success_response(data=out.model_dump(mode="json"), message="已重发任务卡")


# ── 学习台账（L4-05）──


def _parse_iso(value: str | None, message: str) -> datetime | None:
    """ISO 8601 查询参数 → datetime；空值 None，坏值 422。

    不带时区的值按应用时区（Asia/Shanghai）补——查询参数「2026-12-15T00:00:00」
    语义上是北京时间，不能落成 naive 与库里的 aware 值比较。
    """
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as error:
        raise AppException(status_code=422, message=message) from error
    return parsed.replace(tzinfo=APP_TZ) if parsed.tzinfo is None else parsed


@router.get("/ledger", summary="学习台账（按人看进度/有效时长/核验结果；异常在这里处理）")
async def ledger_list(
    _user: ReadLearn,
    db: DbSession,
    department: str | None = Query(default=None),
    course_id: uuid.UUID | None = Query(default=None),
    status_: str | None = Query(default=None, alias="status"),
    keyword: str | None = Query(default=None),
    study_from: str | None = Query(default=None, description="最后学习时间起（ISO，含）"),
    study_to: str | None = Query(default=None, description="最后学习时间止（ISO，不含）"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
) -> JSONResponse:
    filters = learn_ledger.LedgerFilters(
        department=department,
        course_id=course_id,
        status=status_,
        keyword=keyword,
        study_from=_parse_iso(study_from, "日期格式不对（ISO 8601）"),
        study_to=_parse_iso(study_to, "日期格式不对（ISO 8601）"),
    )
    rows, total = await learn_ledger.ledger_rows(db, filters, page=page, page_size=page_size)
    return paginated_response(
        data=rows,
        page=page,
        page_size=page_size,
        total=total,
    )


#: 一次导出最多带出的行数；超过就要求收窄筛选，不做静默截断
LEDGER_EXPORT_ROW_LIMIT = 10_000


@router.get("/ledger/export", summary="导出台账 Excel（与列表同一套筛选）")
async def ledger_export(
    _user: ReadLearn,
    db: DbSession,
    department: str | None = Query(default=None),
    course_id: uuid.UUID | None = Query(default=None),
    status_: str | None = Query(default=None, alias="status"),
    keyword: str | None = Query(default=None),
    study_from: str | None = Query(default=None, description="最后学习时间起（ISO，含）"),
    study_to: str | None = Query(default=None, description="最后学习时间止（ISO，不含）"),
) -> Response:
    filters = learn_ledger.LedgerFilters(
        department=department,
        course_id=course_id,
        status=status_,
        keyword=keyword,
        study_from=_parse_iso(study_from, "日期格式不对（ISO 8601）"),
        study_to=_parse_iso(study_to, "日期格式不对（ISO 8601）"),
    )
    rows, total = await learn_ledger.ledger_rows(
        db, filters, page=1, page_size=LEDGER_EXPORT_ROW_LIMIT
    )
    if total > LEDGER_EXPORT_ROW_LIMIT:
        raise AppException(
            status_code=422,
            message=(
                f"符合条件的记录共 {total} 行，超过单次导出上限 {LEDGER_EXPORT_ROW_LIMIT} 行，"
                "请收窄筛选条件后再导出"
            ),
        )
    wb = learn_ledger.export_workbook(rows)
    return learn_xlsx.xlsx_response(wb, "学习台账.xlsx")


@router.get(
    "/ledger/filters",
    summary="台账筛选选项（出现过的部门与课程全量；不含已撤回任务）",
)  # 固定路径要先于 /ledger/{assignment_id} 注册，否则 filters 会被当 UUID
async def ledger_filter_options(_user: ReadLearn, db: DbSession) -> JSONResponse:
    data = await learn_ledger.ledger_filter_options(db)
    return success_response(data=data)


@router.get("/ledger/{assignment_id}", summary="台账记录详情（每节进度＋事件时间线＋抓拍引用）")
async def ledger_detail(_user: ReadLearn, db: DbSession, assignment_id: uuid.UUID) -> JSONResponse:
    detail = await learn_ledger.ledger_detail(db, assignment_id)
    if detail is None:
        raise NotFoundException("学习任务", str(assignment_id))
    return success_response(data=detail)


@router.post("/assignments/{assignment_id}/remind", summary="催办（立刻给员工发学习提醒）")
async def remind_assignment(
    user: ManageLearn, db: DbSession, assignment_id: uuid.UUID
) -> JSONResponse:
    from app.core.time import now  # noqa: PLC0415

    created = await learn_ledger.remind_assignment(
        db, assignment_id, operator=Operator.from_user(user), moment=now()
    )
    await db.commit()
    return success_response(data={"queued": created}, message="已发送学习提醒")


@router.post("/assignments/{assignment_id}/resolve", summary="处理异常（清掉异常待处理标记，留痕）")
async def resolve_assignment_abnormal(
    user: ManageLearn, db: DbSession, assignment_id: uuid.UUID
) -> JSONResponse:
    from app.core.time import now  # noqa: PLC0415

    result = await learn_ledger.resolve_abnormal(
        db, assignment_id, operator=Operator.from_user(user), moment=now()
    )
    await db.commit()
    return success_response(data=result, message="已处理")


# ── 底照管理（L4-02/04）──


@router.post("/face-profiles/{employee_no}/reset", summary="重置底照（软删＋删对象；之后工人可重注册）")
async def reset_face_profile(
    user: ManageLearn, db: DbSession, employee_no: str, payload: FaceProfileResetIn
) -> JSONResponse:
    from app.core.time import now  # noqa: PLC0415

    await learn_enroll.reset_face_profile(
        db,
        employee_no=employee_no,
        reason=payload.reason,
        operator=Operator.from_user(user),
        moment=now(),
    )
    await db.commit()
    return success_response(data=None, message="已重置底照")


# ── 员工人脸照片库（底照的公司来源；照片字节存数据库）──


@router.put(
    "/face-library/{employee_no}",
    summary="照片库上传（开放接口：X-API-Key 鉴权；按工号登记/替换照片，上传即生效）",
)
async def upload_face_library_photo(
    request: Request,
    db: DbSession,
    employee_no: str,
    source: str | None = Query(default=None, max_length=64, description="来源标识（上传方自报，如 hr_sync）"),
    note: str | None = Query(default=None, max_length=255, description="备注"),
) -> JSONResponse:
    from app.core.time import now  # noqa: PLC0415

    learn_face_library.require_open_api_key(request.headers.get("X-API-Key"))
    image = await request.body()
    photo, replaced = await learn_face_library.upload_photo(
        db,
        employee_no=employee_no,
        image=image,
        source=source,
        note=note,
        moment=now(),
    )
    await db.commit()
    return success_response(
        data=FaceLibraryUploadOut(
            photo=FaceLibraryPhotoOut.model_validate(photo),
            replaced=replaced,
        ).model_dump(mode="json"),
        message="照片已更新" if replaced else "照片已登记",
    )


@router.get(
    "/face-library",
    summary="照片库列表（元数据，不含图片内容；关键字搜工号/姓名；分页）",
)
async def list_face_library_photos(
    _user: ReadLearn,
    db: DbSession,
    keyword: str | None = Query(default=None, max_length=64, description="工号或姓名关键字"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
) -> JSONResponse:
    items, total = await learn_face_library.list_photos(
        db, keyword=keyword, page=page, page_size=page_size
    )
    return paginated_response(data=items, page=page, page_size=page_size, total=total)


@router.get(
    "/face-library/{employee_no}/photo",
    summary="查看照片库照片原图（manage 权限；no-store）",
)
async def face_library_photo_image(
    _user: ManageLearn, db: DbSession, employee_no: str
) -> Response:
    photo = await learn_face_library.get_live_photo(db, employee_no)
    if photo is None:
        raise NotFoundException("照片库照片", employee_no)
    return Response(
        content=photo.photo_data,
        media_type=photo.content_type,
        headers={"Cache-Control": "no-store"},
    )


@router.delete(
    "/face-library/{employee_no}",
    summary="删除照片库照片（软删；同步移除该员工的核验底照，回落点按/自拍注册）",
)
async def delete_face_library_photo(
    user: ManageLearn,
    db: DbSession,
    employee_no: str,
    reason: str | None = Query(default=None, max_length=200, description="删除原因（进变更记录）"),
) -> JSONResponse:
    from app.core.time import now  # noqa: PLC0415

    removed = await learn_face_library.delete_photo(
        db,
        employee_no=employee_no,
        operator=Operator.from_user(user),
        moment=now(),
        reason=reason,
    )
    if not removed:
        raise NotFoundException("照片库照片", employee_no)
    await db.commit()
    return success_response(data=None, message="照片已删除，核验底照已同步移除")


@router.get("/snapshots", summary="抓拍审计列表（姓名/工号、结果、日期范围筛选；分页）")
async def snapshot_list(
    _user: ReadLearn,
    db: DbSession,
    keyword: str | None = Query(default=None, description="姓名或工号"),
    result: str | None = Query(default=None),
    date_from: str | None = Query(default=None),
    date_to: str | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
) -> JSONResponse:
    data, total = await learn_snapshots.list_snapshots_for_admin(
        db,
        keyword=keyword,
        result=result,
        date_from=_parse_iso(date_from, "日期格式不对（ISO 8601）"),
        date_to=_parse_iso(date_to, "日期格式不对（ISO 8601）"),
        page=page,
        page_size=page_size,
    )
    return paginated_response(data=data, page=page, page_size=page_size, total=total)


@router.get("/snapshots/{snapshot_id}/image", summary="抓拍图片（manage 权限；每次查看留痕）")
async def snapshot_image(
    user: ManageLearn, db: DbSession, snapshot_id: uuid.UUID
) -> Response:
    from fastapi.responses import Response as FastResponse  # noqa: PLC0415

    snapshot = await learn_snapshots.get_snapshot(db, snapshot_id)
    if snapshot is None:
        raise NotFoundException("抓拍记录", str(snapshot_id))
    stored = await learn_snapshots.read_snapshot_image(db, snapshot)
    if stored is None:
        raise AppException(status_code=404, message="图片已被清理或没有留图")
    image, content_type = stored
    await learn_snapshots.record_view_event(
        db, snapshot, viewer=user.employee_no or user.name or ""
    )
    await db.commit()
    return FastResponse(
        content=image,
        media_type=content_type,
        headers={"Cache-Control": "no-store"},
    )
