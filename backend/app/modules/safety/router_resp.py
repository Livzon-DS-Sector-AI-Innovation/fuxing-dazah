"""责任书在线签发管理端路由（R1）：模板、任务、台账、归档件。"""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.response import paginated_response, success_response
from app.modules.safety.feishu.bitable_client import open_bitable
from app.modules.safety.schemas import (
    RespLedgerItemOut,
    RespRemindOut,
    RespReturnIn,
    RespSignatureBriefOut,
    RespStatsOut,
    RespTaskCreatedOut,
    RespTaskCreateIn,
    RespTaskDetailOut,
    RespTaskOut,
    RespTemplateOut,
    RespTemplateStatusIn,
)
from app.modules.safety.service import (
    resp_capture,
    resp_export,
    resp_ledger,
    resp_reminders,
    resp_tasks,
    resp_templates,
)
from app.platform.identity.models import User
from app.platform.permission.deps import require_permission

router = APIRouter(prefix="/resp")

ReadResp = Annotated[User, Depends(require_permission("safety:resp:read"))]
ManageResp = Annotated[User, Depends(require_permission("safety:resp:manage"))]
DbSession = Annotated[AsyncSession, Depends(get_db)]


@router.post("/templates", summary="上传责任书模板（请求体即 PDF 内容；同名自动升版本）")
async def upload_template(
    user: ManageResp,
    request: Request,
    db: DbSession,
    name: str = Query(min_length=1, max_length=128, description="模板名"),
    audience: str = Query(default="worker", description="适用对象（R1 固定 worker）"),
    remark: str | None = Query(default=None, max_length=255, description="备注"),
) -> JSONResponse:
    data = await request.body()
    template = await resp_templates.upload_template(
        db,
        name=name,
        data=data,
        operator_id=user.id,
        audience=audience,
        remark=remark,
    )
    return success_response(
        data=RespTemplateOut.model_validate(template).model_dump(mode="json"),
        message="模板已上传",
    )


@router.get("/templates", summary="模板列表（同名的版本倒序）")
async def list_templates(_user: ReadResp, db: DbSession) -> JSONResponse:
    templates = await resp_templates.list_templates(db)
    return success_response(
        data=[RespTemplateOut.model_validate(t).model_dump(mode="json") for t in templates],
    )


@router.put("/templates/{template_id}/status", summary="启用/停用模板（停用只影响新任务）")
async def set_template_status(
    user: ManageResp,
    db: DbSession,
    template_id: uuid.UUID,
    payload: RespTemplateStatusIn,
) -> JSONResponse:

    template = await resp_templates.set_template_status(
        db, template_id, status=payload.status, operator_id=user.id
    )
    return success_response(
        data=RespTemplateOut.model_validate(template).model_dump(mode="json"),
        message="已更新模板状态",
    )


@router.post("/tasks", summary="发起签署任务（同年度进行中防重，force 可重建）")
async def create_task(
    user: ManageResp, db: DbSession, payload: RespTaskCreateIn
) -> JSONResponse:
    task, skipped = await resp_tasks.initiate_task(
        db,
        title=payload.title,
        year=payload.year,
        template_id=payload.template_id,
        scope_kind=payload.scope_kind,
        departments=payload.departments,
        operator_id=user.id,
        force=payload.force,
    )
    created = RespTaskCreatedOut(
        task=RespTaskOut.model_validate(task),
        created_count=task.total_count,
        skipped_unresolved=skipped,
    )
    return success_response(
        data=created.model_dump(mode="json"),
        message=f"已生成 {task.total_count} 条签署记录"
        + (f"，{skipped} 人因无飞书账号被跳过" if skipped else ""),
    )


@router.get("/tasks", summary="任务列表（新的在前）")
async def list_tasks(_user: ReadResp, db: DbSession) -> JSONResponse:
    tasks = await resp_tasks.list_tasks(db)
    return success_response(
        data=[RespTaskOut.model_validate(t).model_dump(mode="json") for t in tasks],
    )


@router.get("/tasks/{task_id}", summary="任务详情（含全部签署记录）")
async def task_detail(_user: ReadResp, db: DbSession, task_id: uuid.UUID) -> JSONResponse:

    task, records = await resp_tasks.task_detail(db, task_id)
    detail = RespTaskDetailOut(
        task=RespTaskOut.model_validate(task),
        records=[RespSignatureBriefOut.model_validate(r) for r in records],
    )
    return success_response(data=detail.model_dump(mode="json"))


@router.post("/tasks/{task_id}/remind", summary="一键催签（给待签记录重发签署卡）")
async def remind_task(user: ManageResp, db: DbSession, task_id: uuid.UUID) -> JSONResponse:

    queued = await resp_reminders.remind_task(db, task_id)
    return success_response(
        data=RespRemindOut(queued=queued).model_dump(mode="json"),
        message=f"已为 {queued} 名未签者重发签署卡" if queued else "没有需要催签的记录",
    )


@router.post(
    "/tasks/{task_id}/export",
    summary="按需导出任务数据（归档件 PDF＋台账 xlsx 的 ZIP；同步构建）",
    response_class=Response,
)
async def export_task(_user: ManageResp, db: DbSession, task_id: uuid.UUID) -> Response:

    content, filename = await resp_export.build_task_export(db, task_id)
    return resp_export.zip_response(content, filename)


@router.get("/ledger", summary="签署台账（任务/部门/状态/关键字筛选，分页）")
async def ledger(
    _user: ReadResp,
    db: DbSession,
    task_id: uuid.UUID | None = Query(default=None, description="任务 id"),
    department: str | None = Query(default=None, max_length=64),
    status: str | None = Query(default=None, max_length=16),
    keyword: str | None = Query(default=None, max_length=64, description="姓名/工号/编号"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=200),
) -> JSONResponse:

    rows, total = await resp_ledger.ledger_page(
        db,
        task_id=task_id,
        department=department,
        status=status,
        keyword=keyword,
        page=page,
        page_size=page_size,
    )
    return paginated_response(
        data=[RespLedgerItemOut.model_validate(r).model_dump(mode="json") for r in rows],
        page=page,
        page_size=page_size,
        total=total,
    )


@router.get("/stats", summary="签署进度统计（task_id 缺省＝全部任务汇总）")
async def stats(
    _user: ReadResp,
    db: DbSession,
    task_id: uuid.UUID | None = Query(default=None, description="任务 id"),
) -> JSONResponse:

    counts = await (
        resp_ledger.task_stats(db, task_id)
        if task_id
        else resp_ledger.overall_stats(db)
    )
    return success_response(data=RespStatsOut(**counts).model_dump(mode="json"))


@router.get(
    "/signatures/{signature_id}/archive.pdf",
    summary="下载归档件（仅已固化记录）",
    response_class=Response,
)
async def download_archive(
    _user: ReadResp, db: DbSession, signature_id: uuid.UUID
) -> Response:
    from urllib.parse import quote

    content, filename = await resp_ledger.archive_pdf(db, signature_id)
    return Response(
        content=content,
        media_type="application/pdf",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}"},
    )


@router.post("/tasks/{task_id}/close", summary="关闭任务（未签记录作废，已签证据不动；飞书行由调度轮清理）")
async def close_task(user: ManageResp, db: DbSession, task_id: uuid.UUID) -> JSONResponse:
    task = await resp_tasks.close_task(db, task_id, operator_id=user.id)
    return success_response(
        data=RespTaskOut.model_validate(task).model_dump(mode="json"),
        message="任务已关闭；未签记录已作废",
    )


@router.post(
    "/signatures/{signature_id}/void",
    summary="作废单条未签记录（已签字的记录不能作废；飞书行由调度轮清理）",
)
async def void_signature(
    user: ManageResp, db: DbSession, signature_id: uuid.UUID
) -> JSONResponse:
    signature = await resp_tasks.void_signature(db, signature_id, operator_id=user.id)
    return success_response(
        data=RespSignatureBriefOut.model_validate(signature).model_dump(mode="json"),
        message="记录已作废",
    )


@router.post(
    "/signatures/{signature_id}/return",
    summary="人工审核退回（仅已取证记录）：清签字字段＋留痕＋回待签，达到上限标不一致",
)
async def return_signature(
    user: ManageResp,
    db: DbSession,
    signature_id: uuid.UUID,
    payload: RespReturnIn,
) -> JSONResponse:
    from app.core.database import async_session_factory
    from app.modules.safety.service.config import load_settings

    settings = await load_settings(db)
    stored = await resp_capture.manual_return(
        async_session_factory,
        open_bitable(),
        settings,
        signature_id,
        reason=payload.reason,
        operator_id=user.id,
    )
    return success_response(
        data=RespSignatureBriefOut.model_validate(stored).model_dump(mode="json"),
        message="已退回，请通知本人重新手写签署",
    )


@router.get(
    "/signatures/{signature_id}/signature.png",
    summary="查看当前签名图（人工审核用）",
    response_class=Response,
)
async def signature_image(
    _user: ReadResp, db: DbSession, signature_id: uuid.UUID
) -> Response:
    from urllib.parse import quote

    content, filename = await resp_capture.signature_image(db, signature_id)
    return Response(
        content=content,
        media_type="image/png",
        headers={"Content-Disposition": f"inline; filename*=UTF-8''{quote(filename)}"},
    )
