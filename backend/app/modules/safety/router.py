"""安全模块 HTTP 路由装配：只做 HTTP 层——入参、权限、调 service、统一响应。"""

from __future__ import annotations

import hashlib
import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, status
from fastapi.responses import JSONResponse, StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from app.core.database import async_session_factory, get_db
from app.core.exceptions import AppException, NotFoundException
from app.core.response import paginated_response, success_response
from app.core.time import now
from app.modules.safety.feishu.bitable_client import open_bitable
from app.modules.safety.feishu.client import FeishuError
from app.modules.safety.router_learn import router as learn_router
from app.modules.safety.router_learn_worker import router as learn_worker_router
from app.modules.safety.router_resp import router as resp_router
from app.modules.safety.schemas import (
    ArchiveCorrectionIn,
    ArchiveTrainingRecordsOut,
    BootstrapIn,
    DeptOfficerIn,
    DispatchStatsOut,
    ExamResendIn,
    FollowupRoundStatsOut,
    SafetySettingsIn,
    ScanStatsOut,
    WsStatusOut,
)
from app.modules.safety.service import (
    archive_query,
    base_access,
    bitable_bootstrap,
    card_admin,
    corrections,
    dept_officers,
    followup,
    learn_archive_records,
    settings_admin,
    training_contents,
)
from app.modules.safety.service.archive_scan import (
    ArchiveScanner,
    ScanAlreadyRunningError,
    scanner,
)
from app.modules.safety.service.change_log import Operator
from app.modules.safety.service.dispatcher import (
    DispatchAlreadyRunningError,
    Dispatcher,
    card_dispatcher,
)
from app.modules.safety.service.followup import FollowupAlreadyRunningError
from app.modules.safety.service.ws_runtime import ws_status
from app.platform.identity.models import User
from app.platform.permission.deps import require_permission, require_user
from app.shared.module_registry import MODULES_BY_CODE

router = APIRouter()

router.include_router(learn_router)  # 在线学习子域（L1）：/safety/learn/*
router.include_router(learn_worker_router)  # 工人端（L2）：/safety/learn/me/*
router.include_router(resp_router)  # 责任书在线签发子域（R1）：/safety/resp/*

_module = MODULES_BY_CODE["safety"]

ReadArchive = Annotated[User, Depends(require_permission("safety:archive:read"))]
ManageArchive = Annotated[User, Depends(require_permission("safety:archive:manage"))]
ReadConfig = Annotated[User, Depends(require_permission("safety:config:read"))]
ManageConfig = Annotated[User, Depends(require_permission("safety:config:manage"))]
RequireLogin = Annotated[User, Depends(require_user)]

DbSession = Annotated[AsyncSession, Depends(get_db)]


def get_scanner() -> ArchiveScanner:
    return scanner


def get_card_dispatcher() -> Dispatcher:
    return card_dispatcher


def get_ws_status() -> dict[str, Any]:
    return ws_status()


@router.get("/", summary=f"{_module.name}模块信息")
async def read_module(_user: RequireLogin) -> JSONResponse:
    return success_response(data=_module.as_dict())


@router.post("/archives/scan", summary="手动触发一轮建档扫描")
async def scan_archives(
    _user: ManageArchive,
    archive_scanner: ArchiveScanner = Depends(get_scanner),
) -> JSONResponse:
    try:
        stats = await archive_scanner.run()
    except ScanAlreadyRunningError as exc:
        raise AppException(
            status_code=status.HTTP_409_CONFLICT, message="扫描进行中，请稍后再试"
        ) from exc
    return success_response(data=ScanStatsOut.model_validate(stats).model_dump())


# ── 卡片调度与长连接 ──


@router.post("/cards/dispatch", summary="立即跑一轮调度（补正回填、授权、发卡、待补正卡、同步中转表、重试回调）")
async def dispatch_cards(
    _user: ManageArchive, dispatcher: Dispatcher = Depends(get_card_dispatcher)
) -> JSONResponse:
    try:
        stats = await dispatcher.run()
    except DispatchAlreadyRunningError as exc:
        raise AppException(
            status_code=status.HTTP_409_CONFLICT, message="调度进行中，请稍后再试"
        ) from exc
    return success_response(data=DispatchStatsOut.model_validate(stats).model_dump())


@router.post("/followup/run", summary="手动触发一轮跟进（催办与停滞刷新；重复间隔的闸仍然生效）")
async def run_followup_round(user: ManageArchive, db: DbSession) -> JSONResponse:
    from app.platform.audit.service import record_audit_log

    try:
        stats = await followup.run_followup_round(async_session_factory, clock=now)
    except FollowupAlreadyRunningError as exc:
        raise AppException(
            status_code=status.HTTP_409_CONFLICT, message="跟进轮进行中，请稍后再试"
        ) from exc
    # 手动触发写一条平台审计（照导出接口的写法，顺手修 7）
    await record_audit_log(
        db,
        action="followup_run",
        user=user,
        resource_type="safety.followup",
        extra={
            "reminders_sent": stats.reminders_sent,
            "stalled_marked": stats.stalled_marked,
        },
    )
    await db.commit()
    return success_response(data=FollowupRoundStatsOut.model_validate(stats).model_dump())


@router.get("/cards/ws-status", summary="飞书长连接状态（是否在跑、是否已连接、最近一次收到事件的时间）")
async def read_ws_status(
    _user: ReadConfig, current: Annotated[dict[str, Any], Depends(get_ws_status)]
) -> JSONResponse:
    return success_response(data=WsStatusOut.model_validate(current).model_dump(mode="json"))


@router.post("/bitable/bootstrap", summary="建好三张中转表并把 table_id／field_id 写回配置（幂等）")
async def bootstrap_transit_tables(
    user: ManageConfig, db: DbSession, payload: BootstrapIn | None = None
) -> JSONResponse:
    try:
        result = await bitable_bootstrap.bootstrap(
            db, payload=payload, operator=Operator.from_user(user)
        )
    except FeishuError as exc:
        raise AppException(status_code=status.HTTP_502_BAD_GATEWAY, message=str(exc)) from exc
    return success_response(data=result.model_dump(mode="json"))


@router.post(
    "/bitable/access/setup",
    summary="权限初始化（幂等）：开启高级权限、收紧默认角色、建「员工」角色并自检写入",
)
async def setup_bitable_access(user: ManageConfig, db: DbSession) -> JSONResponse:
    """员工从此只看得到中转表里本人那一行（只读）。"""
    result = await base_access.setup_access(
        db, open_bitable(), operator=Operator.from_user(user)
    )
    return success_response(data=result.as_dict(), message="权限初始化完成")


@router.post(
    "/archives/{archive_id}/access/retry",
    summary="重试授权：把重试次数清零，下一轮调度再给本人开通",
)
async def retry_archive_access(
    _user: ManageArchive,
    db: DbSession,
    archive_id: uuid.UUID,
    dispatcher: Dispatcher = Depends(get_card_dispatcher),
) -> JSONResponse:
    detail = await base_access.retry_access(db, archive_id)
    if detail is None:
        raise NotFoundException("档案", str(archive_id))
    dispatcher.kick()  # 不等定时任务，马上跑一轮
    return success_response(data=detail.model_dump(mode="json"), message="已安排重试")


@router.post(
    "/archives/{archive_id}/cards/{delivery_id}/resend",
    summary="重发一张卡：发不出去的清零重试；已发过的原样再发一张",
)
async def resend_archive_card(
    _user: ManageArchive,
    db: DbSession,
    archive_id: uuid.UUID,
    delivery_id: uuid.UUID,
    dispatcher: Dispatcher = Depends(get_card_dispatcher),
) -> JSONResponse:
    detail = await card_admin.resend_card(db, archive_id, delivery_id)
    if detail is None:
        raise NotFoundException("卡片", str(delivery_id))
    dispatcher.kick()  # 不等定时任务，马上跑一轮
    return success_response(data=detail.model_dump(mode="json"), message="已安排重发")


@router.post(
    "/archives/{archive_id}/exam/resend",
    summary="重发考试邀请（该级当前待作答的场次再发一张，同 token）",
)
async def resend_exam_invite(
    user: ManageArchive,
    db: DbSession,
    archive_id: uuid.UUID,
    payload: ExamResendIn,
    dispatcher: Dispatcher = Depends(get_card_dispatcher),
) -> JSONResponse:
    detail = await card_admin.resend_exam_invite(
        db, archive_id, payload.level_code, operator=Operator.from_user(user)
    )
    if detail is None:
        raise NotFoundException("档案", str(archive_id))
    dispatcher.kick()  # 不等定时任务，马上跑一轮
    return success_response(data=detail.model_dump(mode="json"), message="已重发")


@router.post(
    "/archives/{archive_id}/signatures/{signature_id}/resend",
    summary="重发签字卡（该签字点再发一张，深链同）",
)
async def resend_sign_card(
    user: ManageArchive,
    db: DbSession,
    archive_id: uuid.UUID,
    signature_id: uuid.UUID,
    dispatcher: Dispatcher = Depends(get_card_dispatcher),
) -> JSONResponse:
    detail = await card_admin.resend_sign_card(
        db, archive_id, signature_id, operator=Operator.from_user(user)
    )
    if detail is None:
        raise NotFoundException("档案", str(archive_id))
    dispatcher.kick()  # 不等定时任务，马上跑一轮
    return success_response(data=detail.model_dump(mode="json"), message="已重发")


@router.get("/archives", summary="档案列表（分页，按状态/部门/级次/关键字筛选）")
async def list_archives(
    _user: ReadArchive,
    db: DbSession,
    status_: str | None = Query(default=None, alias="status", description="总状态"),
    department: str | None = Query(default=None, description="部门（归一后匹配）"),
    level: str | None = Query(default=None, description="当前级次：company/department/team"),
    keyword: str | None = Query(default=None, description="档案编号、工号或姓名"),
    required_pending: bool = Query(default=False, description="只看有未完成必修线上任务的档案"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=200),
) -> JSONResponse:
    items, total = await archive_query.list_archives(
        db,
        status=status_,
        department=department,
        level=level,
        keyword=keyword,
        required_pending=required_pending,
        page=page,
        page_size=page_size,
    )
    return paginated_response(
        data=[item.model_dump(mode="json") for item in items],
        page=page,
        page_size=page_size,
        total=total,
    )


@router.get("/archives/{archive_id}", summary="档案详情（含三级进度、变更记录、卡片投递与授权状态）")
async def get_archive(
    _user: ReadArchive, db: DbSession, archive_id: uuid.UUID
) -> JSONResponse:
    detail = await archive_query.get_archive_detail(db, archive_id)
    if detail is None:
        raise NotFoundException("档案", str(archive_id))
    return success_response(data=detail.model_dump(mode="json"))


@router.get(
    "/archives/{archive_id}/training-records",
    summary="培训记录（每一级 = 线下培训日＋线上学习条目，按时间排序）",
)
async def get_training_records(
    _user: ReadArchive, db: DbSession, archive_id: uuid.UUID
) -> JSONResponse:
    from app.modules.safety import repository  # noqa: PLC0415

    archive = await repository.get_archive(db, archive_id)
    if archive is None:
        raise NotFoundException("档案", str(archive_id))
    records = await learn_archive_records.collect_training_records(db, archive)
    return success_response(
        data=ArchiveTrainingRecordsOut.model_validate(records).model_dump(mode="json")
    )


# ── 档案更正 ──


@router.post(
    "/archives/{archive_id}/corrections",
    summary="更正档案（档案字段与各级培训记录的白名单字段，必须填原因，逐字段留痕）",
)
async def correct_archive(
    user: ManageArchive,
    db: DbSession,
    archive_id: uuid.UUID,
    payload: ArchiveCorrectionIn,
    dispatcher: Dispatcher = Depends(get_card_dispatcher),
) -> JSONResponse:
    try:
        client = open_bitable()
    except AppException:
        client = None  # 凭证缺失：签字行删不了，平台侧照常作废重建（行留给人工清理）
    result = await corrections.correct_archive(
        db, archive_id, payload, operator=Operator.from_user(user), client=client
    )
    if result is None:
        raise NotFoundException("档案", str(archive_id))
    if result.reissued_cards:
        dispatcher.kick()  # 给新培训师补排的卡马上发出，不等定时任务
    return success_response(data=result.detail.model_dump(mode="json"))


# ── 培训内容清单（只读）──


@router.get("/training-contents", summary="培训内容清单（只读，按级次分组）")
async def list_training_contents(_user: ReadConfig, db: DbSession) -> JSONResponse:
    items = await training_contents.list_training_contents(db)
    return success_response(data=[item.model_dump(mode="json") for item in items])


# ── 部门安全员配置 ──


@router.get("/dept-officers", summary="部门安全员配置（可按关键字筛选）")
async def list_dept_officers(
    _user: ReadConfig, db: DbSession, keyword: str | None = Query(default=None)
) -> JSONResponse:
    items = await dept_officers.list_dept_officers(db, keyword=keyword)
    return success_response(data=[item.model_dump(mode="json") for item in items])


@router.put("/dept-officers", summary="新增或覆盖一个部门的配置（逐字段留痕）")
async def upsert_dept_officer(
    user: ManageConfig, db: DbSession, payload: DeptOfficerIn
) -> JSONResponse:
    item = await dept_officers.upsert_dept_officer(
        db, payload, operator=Operator.from_user(user)
    )
    return success_response(data=item.model_dump(mode="json"), message="已保存")


# ── 模块设置 ──


@router.get("/settings", summary="模块设置（当前值、字段说明、字段 meta 与运行状态）")
async def get_settings(_user: ReadConfig, db: DbSession) -> JSONResponse:
    values, descriptions = await settings_admin.get_settings_view(db)
    return success_response(
        data={
            "values": values.model_dump(mode="json"),
            "descriptions": descriptions,
            "meta": settings_admin.build_settings_meta(),
            "runtime": await settings_admin.runtime_status(db, values),
        }
    )


@router.put("/settings", summary="更新模块设置（只传要改的字段，逐键留痕）")
async def update_settings(
    user: ManageConfig, db: DbSession, payload: SafetySettingsIn
) -> JSONResponse:
    values = await settings_admin.update_settings_checked(
        db, payload, operator=Operator.from_user(user)
    )
    return success_response(
        data={"values": values.model_dump(mode="json")}, message="已保存"
    )


@router.get(
    "/archives/{archive_id}/signatures/{signature_id}/image",
    summary="签名图（原图字节，页面缩略图用）",
)
async def signature_image(
    _user: ReadArchive,
    archive_id: uuid.UUID,
    signature_id: uuid.UUID,
    db: DbSession,
) -> StreamingResponse:
    data = await card_admin.sign_image(db, archive_id, signature_id)
    return StreamingResponse(
        iter([data]),
        media_type="image/png",
        headers={"Cache-Control": "private, max-age=86400"},
    )


@router.get(
    "/archives/{archive_id}/export",
    summary="按需导出档案 PDF（带电子签名；未归档的每页标「未归档·预览」）",
)
async def export_archive(user: ManageArchive, archive_id: uuid.UUID, db: DbSession) -> StreamingResponse:
    # archive_export 延迟导入：fpdf2/PIL 只在真的导出时才加载
    from app.core.file_storage import content_disposition
    from app.modules.safety.service import archive_export
    from app.platform.audit.service import record_audit_log

    data = await archive_export.collect_export_input(
        db, archive_id, exported_by=user.name, exported_at=now()
    )
    if data is None:
        raise NotFoundException("档案", str(archive_id))
    # 渲染是同步 CPU 活（解析 17.7MB 字体＋排版），挪到线程池避免阻塞事件循环（顺手修 9）
    pdf = await run_in_threadpool(archive_export.render_archive_pdf, data)
    digest = hashlib.sha256(pdf).hexdigest()
    # 导出不改档案，走平台审计（档案、导出人、时间、文件 SHA-256）；文件不存回平台
    await record_audit_log(
        db,
        action="archive_export",
        user=user,
        resource_type="safety.archive",
        resource_id=archive_id,
        extra={
            "archive_no": data.archive.archive_no,
            "employee_number": data.archive.employee_number,
            "sha256": digest,
        },
    )
    await db.commit()
    filename = f"三级培训档案_{data.archive.name}_{data.archive.archive_no}.pdf"
    return StreamingResponse(
        iter([pdf]),
        media_type="application/pdf",
        headers={
            "Content-Disposition": content_disposition("attachment", filename),
            "Cache-Control": "no-store",
        },
    )
