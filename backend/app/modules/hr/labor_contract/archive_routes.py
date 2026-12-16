"""合同扫描件与批量导入的 HTTP 路由：扫描件版本与原件调阅 / 存量合同批量导入 / 员工历次合同。

路径都在 /labor-contracts 下，权限沿用 deps._HR_PATH_PERMISSIONS 里 /labor-contracts 的
既有通配登记（GET 读 / POST·DELETE 管理）。归档写操作与批量导入额外要求全量数据范围
（仅 HR）；原件调阅按三级权限（见 archive_service.can_access_file）。
批量导入的路径都是三段（/labor-contracts/batch-import/…），不会被 /labor-contracts/{id} 接走。
"""

import logging
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, File, Form, Query, Response, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.exceptions import AppException, ForbiddenException, NotFoundException
from app.core.response import paginated_response, success_response
from app.modules.hr.deps import HrAccessContext, require_hr_access
from app.modules.hr.labor_contract import (
    archive_batch_import,
    archive_service,
    import_review,
    service,
)
from app.modules.hr.labor_contract import repository as repo
from app.modules.hr.labor_contract.models import ContractArchiveVersion
from app.modules.hr.labor_contract.routes import (
    _contract_dict,
    _employee_archive_dict,
    _ensure_in_scope,
)
from app.platform.audit.service import record_audit_log

logger = logging.getLogger(__name__)

router = APIRouter(tags=["HR-劳动合同档案"])

RESOURCE_TYPE = archive_service.RESOURCE_TYPE


async def _load_version(
    db: AsyncSession, contract_id: UUID, version_id: UUID,
) -> ContractArchiveVersion:
    version = await repo.get_version(db, version_id)
    if version is None or version.contract_id != contract_id:
        raise NotFoundException("合同扫描件", str(version_id))
    return version


async def _version_list(
    db: AsyncSession, contract_id: UUID,
) -> list[dict[str, Any]]:
    return [
        archive_service.version_dict(v)
        for v in await repo.list_versions(db, contract_id)
    ]


# ─── 员工历次合同（员工档案「劳动合同」页签：一人一事一档）───


@router.get(
    "/labor-contracts/by-employee/{employee_number}",
    summary="员工历次合同（含归档状态；员工档案劳动合同页签）",
)
async def list_by_employee(
    employee_number: str,
    db: AsyncSession = Depends(get_db),
    ctx: HrAccessContext = Depends(require_hr_access("hr:contract:read")),
) -> Response:
    contracts = await repo.list_by_employee(db, employee_number)
    employee = None
    if not ctx.is_unrestricted:
        if ctx.data_scope == "self_only":
            # 员工本人：仅本人合同
            if employee_number != ctx.employee_number:
                raise ForbiddenException("数据范围限制：仅可访问本人合同")
        elif contracts:
            # 部门范围：授权部门内在职人员的合同（离职人员合同仅 HR 可见）
            await _ensure_in_scope(db, ctx, contracts[-1])
        else:
            employee = await repo.get_employee(db, employee_number)
            if employee is None:
                raise NotFoundException("员工档案", f"工号 {employee_number}")
            ctx.ensure_can_access_employee(employee)
            await ctx.ensure_person_visible(db, employee.employee_number)
    if not contracts:
        employee = await repo.get_employee(db, employee_number)
    # 兜底的档案行与台账同一口径：登记了合同期（含无固定期限）且未离职
    roster_row = (
        _employee_archive_dict(employee)
        if employee is not None
        and repo.has_roster_contract_period(employee)
        and not await repo.is_departed(db, employee_number)
        else None
    )
    latest = await repo.max_seq_by_employee(db, [employee_number])
    return success_response(data={
        "contracts": [
            _contract_dict(c, is_latest=latest.get(c.employee_number) == c.seq_no)
            for c in contracts
        ] if contracts else ([roster_row] if roster_row else []),
        # 原件调阅权限随人：HR 与员工本人可看，部门范围只有基本信息
        "can_access_file": bool(contracts) and archive_service.can_access_file(ctx, contracts[-1]),
        "can_archive": ctx.is_unrestricted,
    })


# ─── 扫描件版本 / 上传 / 删除 ───


@router.get("/labor-contracts/{contract_id}/archive/versions", summary="合同扫描件版本（新→旧）")
async def list_archive_versions(
    contract_id: UUID,
    db: AsyncSession = Depends(get_db),
    ctx: HrAccessContext = Depends(require_hr_access("hr:contract:read")),
) -> Response:
    contract = await service.get_or_404(db, contract_id)
    await _ensure_in_scope(db, ctx, contract)
    return success_response(data=await _version_list(db, contract.id))


@router.post(
    "/labor-contracts/{contract_id}/archive",
    summary="上传合同扫描件（一份合同一个文件；已有扫描件则升为新版本并须填换传原因，旧版保留）",
)
async def upload_archive(
    contract_id: UUID,
    file: UploadFile = File(..., description="合同扫描件（图片/PDF，≤20MB）"),
    remark: str | None = Form(None, max_length=512),
    reason: str | None = Form(
        None, max_length=255, description="换传原因；已有扫描件时必填（首次上传可空）",
    ),
    db: AsyncSession = Depends(get_db),
    ctx: HrAccessContext = Depends(require_hr_access("hr:contract:manage")),
) -> Response:
    contract = await service.get_or_404(db, contract_id)
    await _ensure_in_scope(db, ctx, contract)
    archive_service.ensure_can_archive(ctx)
    data = await file.read()
    if not data:
        raise AppException(message="扫描件不能为空", status_code=422)
    version = await archive_service.create_archive_version(
        db, contract=contract, file_bytes=data, filename=file.filename,
        remark=remark, user=ctx.user, reason=reason,
    )
    await record_audit_log(
        db, action="hr.contract.archive_upload", user=ctx.user,
        resource_type=RESOURCE_TYPE, resource_id=contract.id,
        new_value={
            "version_no": version.version_no, "filename": version.file_name,
            "reason": version.reason,
        },
    )
    # UPDATE 后重查再序列化（updated_at 等 server 端值不回填内存对象）
    contract = await service.get_or_404(db, contract.id)
    return success_response(
        data={
            "contract": _contract_dict(contract, is_latest=await service.is_latest(db, contract)),
            "versions": await _version_list(db, contract.id),
        },
        message=f"已归档（第 {version.version_no} 次归档）",
    )


@router.delete(
    "/labor-contracts/{contract_id}/archive/{version_id}",
    summary="删除扫描件版本（软删；删当前版时最新历史版本顶替）",
)
async def delete_archive_version(
    contract_id: UUID,
    version_id: UUID,
    db: AsyncSession = Depends(get_db),
    ctx: HrAccessContext = Depends(require_hr_access("hr:contract:manage")),
) -> Response:
    contract = await service.get_or_404(db, contract_id)
    await _ensure_in_scope(db, ctx, contract)
    version = await _load_version(db, contract.id, version_id)
    await archive_service.delete_version(db, ctx, contract, version)
    await record_audit_log(
        db, action="hr.contract.archive_delete", user=ctx.user,
        resource_type=RESOURCE_TYPE, resource_id=contract.id,
        old_value={"version_no": version.version_no, "file_name": version.file_name},
    )
    contract = await service.get_or_404(db, contract.id)
    return success_response(
        data={
            "contract": _contract_dict(contract, is_latest=await service.is_latest(db, contract)),
            "versions": await _version_list(db, contract.id),
        },
        message=f"已删除第 {version.version_no} 次归档",
    )


@router.get(
    "/labor-contracts/{contract_id}/archive/{version_id}/file",
    summary="合同扫描件原件（预览/下载；三级调阅权限 + 留痕）",
)
async def get_archive_file(
    contract_id: UUID,
    version_id: UUID,
    download: bool = Query(False, description="true=下载附件模式"),
    db: AsyncSession = Depends(get_db),
    ctx: HrAccessContext = Depends(require_hr_access("hr:contract:read")),
) -> Response:
    contract = await service.get_or_404(db, contract_id)
    version = await _load_version(db, contract.id, version_id)
    data, headers = await archive_service.get_archive_file(
        db, ctx, contract, version, download=download,
    )
    return Response(content=data, headers=headers)


@router.get("/labor-contracts/{contract_id}/access-logs", summary="合同扫描件调阅/下载记录")
async def list_access_logs(
    contract_id: UUID,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
    ctx: HrAccessContext = Depends(require_hr_access("hr:contract:read")),
) -> Response:
    contract = await service.get_or_404(db, contract_id)
    await _ensure_in_scope(db, ctx, contract)
    total, items = await archive_service.list_access_logs(
        db, contract.id, page=page, page_size=page_size,
    )
    return paginated_response(data=items, total=total, page=page, page_size=page_size)


# ─── 存量合同批量导入（逐份上传 PDF → 识别对人 → 核对 → 推算次数 → 提交）───


class StagedKeysPayload(BaseModel):
    storage_keys: list[str] = Field(max_length=archive_batch_import.MAX_BATCH_FILES)


@router.get(
    "/labor-contracts/batch-import/options",
    summary="批量导入补选（按姓名 / 工号搜在职员工）",
)
async def batch_import_options(
    keyword: str | None = Query(None, max_length=64),
    db: AsyncSession = Depends(get_db),
    ctx: HrAccessContext = Depends(require_hr_access("hr:contract:manage")),
) -> Response:
    archive_service.ensure_can_archive(ctx)
    return success_response(data=await archive_batch_import.search_options(db, keyword))


@router.post(
    "/labor-contracts/batch-import/files",
    summary="批量导入上传（一份合同一个 PDF：校验入暂存，当场识别并对人）",
)
async def batch_import_upload(
    file: UploadFile = File(..., description="合同扫描件 PDF（≤20MB）"),
    db: AsyncSession = Depends(get_db),
    ctx: HrAccessContext = Depends(require_hr_access("hr:contract:manage")),
) -> Response:
    archive_service.ensure_can_archive(ctx)
    data = await file.read()
    if not data:
        raise AppException(message="文件不能为空", status_code=422)
    return success_response(
        data=await import_review.stage_and_recognize(db, filename=file.filename, data=data),
    )


@router.post(
    "/labor-contracts/batch-import/files/discard",
    summary="批量导入移除暂存文件（核对页里删掉的文件）",
)
async def batch_import_discard(
    payload: StagedKeysPayload,
    db: AsyncSession = Depends(get_db),
    ctx: HrAccessContext = Depends(require_hr_access("hr:contract:manage")),
) -> Response:
    archive_service.ensure_can_archive(ctx)
    return success_response(data={"removed": archive_batch_import.discard_staged(payload.storage_keys)})


@router.get(
    "/labor-contracts/batch-import/page",
    summary="批量导入预览（暂存扫描件某一页的整页图）",
)
async def batch_import_page(
    storage_key: str = Query(..., max_length=200),
    page: int = Query(1, ge=1),
    dpi: int = Query(110, ge=60, le=200, description="预览清晰度；核对手写建议 150 左右"),
    db: AsyncSession = Depends(get_db),
    ctx: HrAccessContext = Depends(require_hr_access("hr:contract:manage")),
) -> Response:
    archive_service.ensure_can_archive(ctx)
    try:
        image = await archive_batch_import.page_image(storage_key, page, dpi=dpi)
    except ValueError as e:
        raise AppException(message=str(e), status_code=422) from e
    return Response(
        content=image, media_type="image/jpeg",
        headers={"Cache-Control": "private, max-age=3600"},
    )


@router.get(
    "/labor-contracts/batch-import/crop",
    summary="批量导入预览（暂存扫描件某一块区域的放大图：识别时读的是哪一块就放大哪一块）",
)
async def batch_import_crop(
    storage_key: str = Query(..., max_length=200),
    page: int = Query(1, ge=1),
    rect: str = Query(..., description="x0,y0,x1,y1，相对页面宽高的 0~1 比例"),
    db: AsyncSession = Depends(get_db),
    ctx: HrAccessContext = Depends(require_hr_access("hr:contract:manage")),
) -> Response:
    archive_service.ensure_can_archive(ctx)
    try:
        x0, y0, x1, y1 = (float(part) for part in rect.split(","))
        if not (0 <= x0 < x1 <= 1 and 0 <= y0 < y1 <= 1):
            raise ValueError
    except ValueError as e:
        raise AppException(message="预览区域不合法", status_code=422) from e
    try:
        image = await archive_batch_import.crop_image(storage_key, page, (x0, y0, x1, y1))
    except ValueError as e:
        raise AppException(message=str(e), status_code=422) from e
    return Response(
        content=image, media_type="image/jpeg",
        headers={"Cache-Control": "private, max-age=3600"},
    )


@router.post(
    "/labor-contracts/batch-import/recognize",
    summary="批量导入重新识别（上传时识别失败的文件修好后重试）",
)
async def batch_import_recognize(
    payload: import_review.RecognizeRowsPayload,
    db: AsyncSession = Depends(get_db),
    ctx: HrAccessContext = Depends(require_hr_access("hr:contract:manage")),
) -> Response:
    archive_service.ensure_can_archive(ctx)
    return success_response(data=await import_review.recognize_rows(db, payload.rows))


@router.post(
    "/labor-contracts/batch-import/sequence",
    summary="批量导入推算签订次数（已有合同 + 这一批排成时间线）",
)
async def batch_import_sequence(
    payload: import_review.SequenceRowsPayload,
    db: AsyncSession = Depends(get_db),
    ctx: HrAccessContext = Depends(require_hr_access("hr:contract:manage")),
) -> Response:
    archive_service.ensure_can_archive(ctx)
    return success_response(data=await import_review.sequence_rows(db, payload.rows))


@router.post(
    "/labor-contracts/batch-import/commit",
    summary="批量导入提交（按核对页确认的行建合同并挂扫描件）",
)
async def batch_import_commit(
    payload: archive_batch_import.ArchiveImportCommitPayload,
    db: AsyncSession = Depends(get_db),
    ctx: HrAccessContext = Depends(require_hr_access("hr:contract:manage")),
) -> Response:
    archive_service.ensure_can_archive(ctx)
    try:
        data = await archive_batch_import.commit_import(db, ctx, payload.rows)
    except ValueError as e:
        raise AppException(message=str(e)) from e
    summary = data["summary"]
    return success_response(
        data=data,
        message=f"已导入 {summary['imported']} 份，失败 {summary['failed']} 份",
    )
