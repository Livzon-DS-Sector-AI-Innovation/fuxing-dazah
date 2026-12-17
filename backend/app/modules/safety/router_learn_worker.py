"""工人端路由（/safety/learn/me/*，L2）：只要求登录＋是 HR 在职员工。

不复用后台的 ``safety:learn:read/manage`` 权限码；校验走 ``require_worker``
（cookie 登录 → 按工号对 HR 在职员工，对不上 403）。取流只认 cookie，
先校验「这个人的任务里有这一节＋媒体可学」，再调 learn_stream。
"""

from __future__ import annotations

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.exceptions import AppException
from app.core.response import paginated_response, success_response
from app.core.time import APP_TZ, now
from app.modules.safety.constants import (
    ASSIGNMENT_IN_PROGRESS,
    ASSIGNMENT_NOT_STARTED,
    LESSON_DOC,
)
from app.modules.safety.models import (
    LearnAssignment,
    LearnLesson,
    LearnLessonProgress,
    LearnStudyRecord,
)
from app.modules.safety.service import (
    learn_assignments,
    learn_enroll,
    learn_face,
    learn_sessions,
    learn_stream,
)
from app.platform.identity.models import User
from app.platform.permission.deps import require_user

router = APIRouter(prefix="/learn/me", tags=["在线学习·工人端"])

DbSession = Annotated[AsyncSession, Depends(get_db)]
WorkerUser = Annotated[User, Depends(require_user)]


async def require_worker(db: DbSession, user: WorkerUser) -> learn_sessions.WorkerIdentity:
    """工人身份：登录账号按工号对上 HR 在职员工；对不上 403。"""
    return await learn_sessions.resolve_worker(db, employee_no=user.employee_no)


Worker = Annotated[learn_sessions.WorkerIdentity, Depends(require_worker)]


def get_face_verifier() -> learn_face.FaceVerifier | None:
    """人脸核验器的注入点（L4）：默认 None＝生产路径（按凭证与降级窗口选实现）。

    HTTP 用例经 ``app.dependency_overrides[get_face_verifier]`` 注入假实现，
    服务层用例直接传 ``face_verifier`` 参数——两条路都不碰真实腾讯云。
    """
    return None


FaceVerifierDep = Annotated[learn_face.FaceVerifier | None, Depends(get_face_verifier)]


# ── 请求/响应 ──


class HeartbeatIn(BaseModel):
    """心跳：视频带位置，教材带页码；都没带时按服务端已记的边界/页处理。"""

    model_config = ConfigDict(extra="forbid")

    position: float | None = Field(default=None, ge=0)
    page: int | None = Field(default=None, ge=1)


class FacePassIn(BaseModel):
    """人脸核验提交：核验照（JPEG/PNG 字节的 Base64；前端已压缩到 ≤2MB）。"""

    model_config = ConfigDict(extra="forbid")

    image_base64: str = Field(max_length=8 * 1024 * 1024)  # 5MB 图 ≈ 6.83MB Base64


def _decode_image(raw: str) -> bytes:
    """请求里的照片 Base64 → 字节；坏码 422（两个照片入口共用）。"""
    import base64  # noqa: PLC0415
    import binascii  # noqa: PLC0415

    try:
        return base64.b64decode(raw, validate=True)
    except (binascii.Error, ValueError) as error:
        raise AppException(status_code=422, message="照片数据不是合法的 Base64") from error


class FaceConsentIn(BaseModel):
    """同意授权（版本与哈希由服务端按当前文本定，防止前端伪造口径）。"""

    model_config = ConfigDict(extra="forbid")


class FaceEnrollIn(BaseModel):
    """注册底照：照片（Base64）＋二要素（可选，开着时必填；号码不落库不写日志）。"""

    model_config = ConfigDict(extra="forbid")

    image_base64: str = Field(max_length=8 * 1024 * 1024)
    content_type: str = Field(default="image/jpeg")
    id_name: str | None = Field(default=None, max_length=64)
    id_number: str | None = Field(default=None, max_length=32)


def _worker_assignment_out(
    assignment: LearnAssignment, studied: int, last_lesson_position: int = 0
) -> dict[str, Any]:
    return {
        "id": str(assignment.id),
        "course_id": str(assignment.course_id),
        "course_title": assignment.course_title,
        "level_tag": assignment.level_tag,
        "is_required": assignment.is_required,
        "status": assignment.status,
        "deadline_at": assignment.deadline_at.isoformat() if assignment.deadline_at else None,
        "completed_at": assignment.completed_at.isoformat() if assignment.completed_at else None,
        "studied_seconds": studied,
        "last_lesson_position": last_lesson_position,
    }


async def _last_lesson_positions(
    db: AsyncSession, assignment_ids: list[uuid.UUID]
) -> dict[uuid.UUID, int]:
    """每个任务「学到第几节」：当前版本进度行里的最大小节序号（没开始为 0）。"""
    if not assignment_ids:
        return {}
    rows = (
        await db.execute(
            select(
                LearnLessonProgress.assignment_id,
                func.max(LearnLesson.position),
            )
            .join(
                LearnLesson,
                (LearnLesson.id == LearnLessonProgress.lesson_id)
                & (LearnLesson.version == LearnLessonProgress.lesson_version)
                & (LearnLesson.is_deleted.is_(False)),
            )
            .where(
                LearnLessonProgress.is_deleted.is_(False),
                LearnLessonProgress.assignment_id.in_(assignment_ids),
            )
            .group_by(LearnLessonProgress.assignment_id)
        )
    ).all()
    return {row[0]: int(row[1] or 0) for row in rows}


# ── 我是谁 / 任务 ──


@router.get("", summary="我是谁＋今日/累计/待学完")
async def me(worker: Worker, db: DbSession) -> JSONResponse:
    moment = now()
    today = moment.astimezone(APP_TZ).date()
    today_seconds = (
        await db.execute(
            select(func.sum(LearnStudyRecord.recorded_seconds)).where(
                LearnStudyRecord.employee_no == worker.employee_no,
                LearnStudyRecord.study_date == today,
                LearnStudyRecord.is_deleted.is_(False),
            )
        )
    ).scalar_one()
    total_seconds = (
        await db.execute(
            select(func.sum(LearnStudyRecord.recorded_seconds)).where(
                LearnStudyRecord.employee_no == worker.employee_no,
                LearnStudyRecord.is_deleted.is_(False),
            )
        )
    ).scalar_one()
    pending = int(
        (
            await db.execute(
                select(func.count())
                .select_from(LearnAssignment)
                .where(
                    LearnAssignment.employee_no == worker.employee_no,
                    LearnAssignment.is_deleted.is_(False),
                    LearnAssignment.status.in_(
                        [ASSIGNMENT_NOT_STARTED, ASSIGNMENT_IN_PROGRESS]
                    ),
                )
            )
        ).scalar_one()
    )
    return success_response(
        data={
            "name": worker.name,
            "department": worker.department,
            "employee_no": worker.employee_no,
            "today_seconds": int(today_seconds or 0),
            "total_seconds": int(total_seconds or 0),
            "pending_count": pending,
        }
    )


@router.get("/assignments", summary="我的任务列表（status 筛选：进行中/待开始/已完成）")
async def my_assignments(
    worker: Worker,
    db: DbSession,
    status_: str | None = Query(default=None, alias="status"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
) -> JSONResponse:
    stmt = select(LearnAssignment).where(
        LearnAssignment.employee_no == worker.employee_no,
        LearnAssignment.is_deleted.is_(False),
    )
    if status_:
        stmt = stmt.where(LearnAssignment.status == status_)
    total = int(
        (await db.execute(select(func.count()).select_from(stmt.subquery()))).scalar_one()
    )
    rows = (
        await db.execute(
            stmt.order_by(LearnAssignment.deadline_at.desc().nullslast(), LearnAssignment.id)
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
    ).scalars()
    assignments = list(rows)
    # 有效时长与任务详情同一口径：只算「小节当前版本」上的进度行
    studied = await learn_assignments.studied_seconds_by_assignment(db, [a.id for a in assignments])
    positions = await _last_lesson_positions(db, [a.id for a in assignments])
    return paginated_response(
        data=[
            _worker_assignment_out(a, studied.get(a.id, 0), positions.get(a.id, 0))
            for a in assignments
        ],
        page=page,
        page_size=page_size,
        total=total,
    )


@router.get("/assignments/{assignment_id}", summary="任务详情（小节进度与解锁态）")
async def assignment_detail(worker: Worker, db: DbSession, assignment_id: uuid.UUID) -> JSONResponse:
    assignment = (
        await db.execute(
            select(LearnAssignment).where(
                LearnAssignment.id == assignment_id,
                LearnAssignment.is_deleted.is_(False),
            )
        )
    ).scalar_one_or_none()
    if assignment is None or assignment.employee_no != worker.employee_no:
        raise AppException(status_code=403, message="这不是你的学习任务")
    sequence = await learn_sessions.lesson_sequence_state(db, assignment)
    studied = await learn_assignments.studied_seconds_by_assignment(db, [assignment.id])
    positions = await _last_lesson_positions(db, [assignment.id])
    return success_response(
        data={
            **_worker_assignment_out(
                assignment, studied.get(assignment.id, 0), positions.get(assignment.id, 0)
            ),
            "lessons": sequence,
        }
    )


# ── 会话 ──


@router.post(
    "/assignments/{assignment_id}/lessons/{lesson_id}/sessions",
    summary="开会话（顶掉其它设备；顺序未解锁 409；媒体没准备好 409；必做未注册 409 face_not_enrolled）",
)
async def start_session(
    worker: Worker,
    db: DbSession,
    assignment_id: uuid.UUID,
    lesson_id: uuid.UUID,
    face_verifier: FaceVerifierDep,
) -> JSONResponse:
    from app.modules.safety.service.config import load_settings  # noqa: PLC0415

    settings = await load_settings(db)
    view = await learn_sessions.start_session(
        db,
        employee_no=worker.employee_no,
        assignment_id=assignment_id,
        lesson_id=lesson_id,
        settings=settings,
        face_verifier=face_verifier,
    )
    await db.commit()
    return success_response(data=view)


@router.post("/sessions/{token}/heartbeat", summary="心跳（15 秒一次；返回记入、分界线/页、验证）")
async def heartbeat(
    worker: Worker, db: DbSession, token: str, payload: HeartbeatIn, face_verifier: FaceVerifierDep
) -> JSONResponse:
    from app.modules.safety.service.config import load_settings  # noqa: PLC0415

    settings = await load_settings(db)
    outcome = await learn_sessions.heartbeat(
        db,
        employee_no=worker.employee_no,
        token=token,
        position=payload.position,
        page=payload.page,
        settings=settings,
        face_verifier=face_verifier,
    )
    await db.commit()
    data = {
        "session_status": outcome.session_status,
        "recorded_seconds": outcome.recorded_seconds,
        "boundary": outcome.boundary,
        "page": outcome.page,
        "challenge": outcome.challenge,
        "lesson_completed": outcome.lesson_completed,
        "abnormal": outcome.abnormal,
        "not_recorded_reason": outcome.not_recorded_reason,
    }
    if outcome.status_code == 409:
        return JSONResponse(
            status_code=409,
            content={"code": 409, "message": outcome.message, "data": data},
        )
    return success_response(data=data)


@router.post("/sessions/{token}/resume", summary="继续学习（验证超时/人脸暂停后恢复；不补记）")
async def resume_session(
    worker: Worker, db: DbSession, token: str, face_verifier: FaceVerifierDep
) -> JSONResponse:
    from app.modules.safety.service.config import load_settings  # noqa: PLC0415

    settings = await load_settings(db)
    view = await learn_sessions.resume_session(
        db, employee_no=worker.employee_no, token=token, settings=settings,
        face_verifier=face_verifier,
    )
    await db.commit()
    return success_response(data=view)


@router.post("/sessions/{token}/end", summary="结束会话（离开页面带 keepalive 调一次）")
async def end_session(worker: Worker, db: DbSession, token: str) -> JSONResponse:
    view = await learn_sessions.end_session(db, employee_no=worker.employee_no, token=token)
    await db.commit()
    return success_response(data=view)


@router.post("/challenges/{challenge_id}/pass", summary="我在，继续学习（时限内点按验证）")
async def pass_challenge(worker: Worker, db: DbSession, challenge_id: uuid.UUID) -> JSONResponse:
    from app.modules.safety.service.config import load_settings  # noqa: PLC0415

    settings = await load_settings(db)
    outcome = await learn_sessions.pass_challenge(
        db, employee_no=worker.employee_no, challenge_id=challenge_id, settings=settings
    )
    # 先提交再回 409：超时转暂停是业务结果，要落库（抛异常会被 get_db 回滚）
    await db.commit()
    data = {"session_token": outcome.session_token, "status": outcome.status}
    if outcome.status_code == 409:
        return JSONResponse(
            status_code=409,
            content={"code": 409, "message": outcome.message, "data": data},
        )
    return success_response(data=data)


@router.post(
    "/challenges/{challenge_id}/face",
    summary="提交人脸核验照（活体＋底照比对；失败可重试 2 次）",
)
async def pass_face_challenge(
    worker: Worker,
    db: DbSession,
    challenge_id: uuid.UUID,
    payload: FacePassIn,
    face_verifier: FaceVerifierDep,
) -> JSONResponse:
    from app.modules.safety.service.config import load_settings  # noqa: PLC0415

    image = _decode_image(payload.image_base64)
    settings = await load_settings(db)
    view = await learn_sessions.pass_face_challenge(
        db,
        employee_no=worker.employee_no,
        challenge_id=challenge_id,
        image=image,
        settings=settings,
        face_verifier=face_verifier,
    )
    await db.commit()
    return success_response(data=view)


# ── 底照注册（L4-02）──


@router.get("/face/consent", summary="注册页首屏：授权文本＋是否已注册＋模式＋降级提示")
async def face_consent(worker: Worker, db: DbSession) -> JSONResponse:
    from app.modules.safety.service.config import load_settings  # noqa: PLC0415

    settings = await load_settings(db)
    state = await learn_enroll.enroll_state(db, employee_no=worker.employee_no, settings=settings)
    return success_response(data=state)


@router.post("/face/consent", summary="同意授权（版本＋文本哈希留痕）")
async def face_accept_consent(
    worker: Worker, db: DbSession, _payload: FaceConsentIn
) -> JSONResponse:
    version = await learn_enroll.accept_consent(
        db, employee_no=worker.employee_no, moment=now()
    )
    await db.commit()
    return success_response(data={"version": version})


@router.post("/face/enroll", summary="注册底照（静态活体；二要素开着时必填且不落库）")
async def face_enroll(
    worker: Worker, db: DbSession, payload: FaceEnrollIn, face_verifier: FaceVerifierDep
) -> JSONResponse:
    from app.modules.safety.service.config import load_settings  # noqa: PLC0415

    image = _decode_image(payload.image_base64)
    settings = await load_settings(db)
    profile = await learn_enroll.enroll(
        db,
        employee_no=worker.employee_no,
        employee_name=worker.name,
        image=image,
        content_type=payload.content_type,
        id_name=payload.id_name,
        id_number=payload.id_number,
        settings=settings,
        moment=now(),
        verifier=face_verifier,
    )
    await db.commit()
    return success_response(
        data={
            "enrolled": True,
            "enrolled_at": profile.enrolled_at.isoformat(),
            "id_check_done": profile.id_check_done,
            "consent_version": profile.consent_version,
        }
    )


@router.post(
    "/assignments/{assignment_id}/lessons/{lesson_id}/finish-reading",
    summary="我已读到末页并读完（教材学完判定）",
)
async def finish_reading(
    worker: Worker, db: DbSession, assignment_id: uuid.UUID, lesson_id: uuid.UUID
) -> JSONResponse:
    view = await learn_sessions.finish_reading(
        db,
        employee_no=worker.employee_no,
        assignment_id=assignment_id,
        lesson_id=lesson_id,
    )
    await db.commit()
    return success_response(data=view)


# ── 学习记录 ──


@router.get("/records", summary="学习记录（今日/本周/本月/累计，视频教材分开；按日倒序分页）")
async def my_records(
    worker: Worker,
    db: DbSession,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
) -> JSONResponse:
    from datetime import timedelta  # noqa: PLC0415

    moment = now()
    today = moment.astimezone(APP_TZ).date()
    week_start = today - timedelta(days=today.weekday())
    month_start = today.replace(day=1)

    rows = (
        await db.execute(
            select(
                LearnStudyRecord,
                LearnAssignment.course_title,
                LearnAssignment.status,
                LearnLesson.title,
            )
            .join(
                LearnAssignment,
                LearnAssignment.id == LearnStudyRecord.assignment_id,
            )
            .join(LearnLesson, LearnLesson.id == LearnStudyRecord.lesson_id)
            .where(
                LearnStudyRecord.employee_no == worker.employee_no,
                LearnStudyRecord.is_deleted.is_(False),
            )
            .order_by(LearnStudyRecord.study_date.desc(), LearnStudyRecord.created_at.desc())
        )
    ).all()
    progress_keys = {
        (row.lesson_id, row.lesson_version)
        for row in (
            await db.execute(
                select(LearnLessonProgress).where(
                    LearnLessonProgress.assignment_id.in_(
                        {r[0].assignment_id for r in rows} or {uuid.uuid4()}
                    ),
                    LearnLessonProgress.is_deleted.is_(False),
                    LearnLessonProgress.completed.is_(True),
                )
            )
        ).scalars()
    }

    summary: dict[str, dict[str, int]] = {
        key: {"video": 0, "doc": 0} for key in ("today", "week", "month", "total")
    }
    items: list[dict[str, Any]] = []
    for record, course_title, _assignment_status, lesson_title in rows:
        for key in _bucket_names(record, today, week_start, month_start):
            summary[key]["video" if record.record_type != LESSON_DOC else "doc"] += int(
                record.recorded_seconds
            )
        items.append(
            {
                "date": record.study_date.isoformat(),
                "course_title": course_title,
                "lesson_title": lesson_title,
                "record_type": record.record_type,
                "recorded_seconds": int(record.recorded_seconds),
                "completed": (record.lesson_id, record.lesson_version) in progress_keys,
            }
        )
    challenge_stats = await learn_sessions.worker_challenge_stats(db, worker.employee_no)
    start = (page - 1) * page_size
    return success_response(
        data={
            "summary": summary,
            "challenge_stats": challenge_stats,
            "items": items[start : start + page_size],
            "page": page,
            "page_size": page_size,
            "total": len(items),
        }
    )


def _bucket_names(
    record: LearnStudyRecord, today: Any, week_start: Any, month_start: Any
) -> list[str]:
    """这条记录落进哪些汇总桶（今天⊂本周⊂本月⊂累计）。"""
    names = ["total"]
    if record.study_date >= month_start:
        names.append("month")
    if record.study_date >= week_start:
        names.append("week")
    if record.study_date == today:
        names.append("today")
    return names


# ── 真机探针（L2-12）：结果只放进程内存，重启即清（页面注明）──

_PROBE_LATEST: dict[str, str] = {}


@router.post("/probe/echo", summary="探针：接收一条补发请求（进程内存）")
async def probe_echo(worker: Worker, payload: dict[str, Any]) -> JSONResponse:
    _PROBE_LATEST[worker.employee_no] = str(payload)
    return success_response(data={"received": True})


@router.get("/probe/latest", summary="探针：读回最近一条补发请求")
async def probe_latest(worker: Worker) -> JSONResponse:
    return success_response(data={"latest": _PROBE_LATEST.get(worker.employee_no)})


# ── 取流 ──


@router.api_route(
    "/lessons/{lesson_id}/media/{variant}",
    methods=["GET", "HEAD"],
    summary="工人取流（video/file/cover；只认 cookie）",
)
async def stream_media(
    request: Request,
    worker: Worker,
    db: DbSession,
    lesson_id: uuid.UUID,
    variant: str,
) -> Response:
    media = await learn_sessions.worker_media_for_lesson(db, worker.employee_no, lesson_id)
    return await learn_stream.serve_media_stream(
        media,
        variant=variant,
        range_header=request.headers.get("range"),
        if_none_match=request.headers.get("if-none-match"),
        if_range=request.headers.get("if-range"),
        head_only=request.method == "HEAD",
        db=db,
    )
