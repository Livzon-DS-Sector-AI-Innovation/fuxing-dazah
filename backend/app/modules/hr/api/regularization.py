"""转正资料接口：员工档案「转正资料」页签的上传 / 列表 / 原件 / 删除。

权限沿用员工档案的读写码（GET 读 / POST·DELETE 编辑，登记在 deps._HR_PATH_PERMISSIONS）。
数据范围与业务守卫在路由内：查看、下载要求能访问该员工；上传、删除仅限 HR
（全量数据范围，见 regularization.ensure_can_manage）。
"""

import logging
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, File, Form, Query, Response, UploadFile
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.exceptions import AppException, NotFoundException
from app.core.response import success_response
from app.modules.hr.deps import HrAccessContext, require_hr_access
from app.modules.hr.models import Employee
from app.modules.hr.repository.employee import EmployeeRepository
from app.modules.hr.service import regularization as svc
from app.platform.audit.service import record_audit_log

logger = logging.getLogger(__name__)

router = APIRouter(tags=["HR-转正资料"])

RESOURCE_TYPE = svc.RESOURCE_TYPE


async def _load_employee(
    db: AsyncSession, ctx: HrAccessContext, employee_id: UUID,
) -> Employee:
    """取员工并校验数据范围（越界 403；品种限定下非授权品种的人同样不可见）。"""
    employee = await EmployeeRepository(db).get_by_id(employee_id)
    if employee is None:
        raise NotFoundException("员工档案", str(employee_id))
    ctx.ensure_can_access_employee(employee)
    # 列表 / 上传 / 原件 / 删除四个接口共用这一道闸（与劳动合同接口同一口径）
    await ctx.ensure_person_visible(db, employee.employee_number)
    return employee


async def _view(
    db: AsyncSession, ctx: HrAccessContext, employee: Employee,
) -> dict[str, Any]:
    """页签要的整份视图：文件列表 + 当前用户能否上传 / 删除（入口显隐由前端按它控制）。"""
    return {
        "files": [svc.file_dict(row) for row in await svc.list_files(db, employee.id)],
        "can_manage": ctx.is_unrestricted,
    }


@router.get(
    "/employees/{employee_id}/regularization-files",
    summary="转正资料列表（新→旧）",
)
async def list_regularization_files(
    employee_id: UUID,
    db: AsyncSession = Depends(get_db),
    ctx: HrAccessContext = Depends(require_hr_access("hr:profile:read")),
) -> Response:
    employee = await _load_employee(db, ctx, employee_id)
    return success_response(data=await _view(db, ctx, employee))


@router.post(
    "/employees/{employee_id}/regularization-files",
    summary="上传转正资料（图片/PDF，≤20MB）",
)
async def upload_regularization_file(
    employee_id: UUID,
    file: UploadFile = File(..., description="转正相关文件（图片/PDF，≤20MB）"),
    remark: str | None = Form(None, max_length=512),
    db: AsyncSession = Depends(get_db),
    ctx: HrAccessContext = Depends(require_hr_access("hr:profile:update")),
) -> Response:
    employee = await _load_employee(db, ctx, employee_id)
    svc.ensure_can_manage(ctx)
    data = await file.read()
    if not data:
        raise AppException(message="文件不能为空", status_code=422)
    row = await svc.create_file(
        db, employee=employee, file_bytes=data, filename=file.filename,
        remark=remark, user=ctx.user,
    )
    await record_audit_log(
        db, action="hr.regularization.file_upload", user=ctx.user,
        resource_type=RESOURCE_TYPE, resource_id=employee.id,
        new_value={"file_id": str(row.id), "file_name": row.file_name, "size": row.size},
    )
    return success_response(data=await _view(db, ctx, employee), message="已上传")


@router.get(
    "/employees/{employee_id}/regularization-files/{file_id}/content",
    summary="转正资料原件（预览/下载）",
)
async def get_regularization_file(
    employee_id: UUID,
    file_id: UUID,
    download: bool = Query(False, description="true=下载附件模式"),
    db: AsyncSession = Depends(get_db),
    ctx: HrAccessContext = Depends(require_hr_access("hr:profile:read")),
) -> Response:
    employee = await _load_employee(db, ctx, employee_id)
    row = await svc.get_file(db, employee.id, file_id)
    content, headers = await svc.read_file(row, download=download)
    await record_audit_log(
        db, action=f"hr.regularization.file_{'download' if download else 'view'}",
        user=ctx.user, resource_type=RESOURCE_TYPE, resource_id=employee.id,
        extra={"file_id": str(row.id), "file_name": row.file_name},
    )
    return Response(content=content, headers=headers)


@router.delete(
    "/employees/{employee_id}/regularization-files/{file_id}",
    summary="删除转正资料（软删）",
)
async def delete_regularization_file(
    employee_id: UUID,
    file_id: UUID,
    db: AsyncSession = Depends(get_db),
    ctx: HrAccessContext = Depends(require_hr_access("hr:profile:update")),
) -> Response:
    employee = await _load_employee(db, ctx, employee_id)
    row = await svc.get_file(db, employee.id, file_id)
    await svc.delete_file(db, ctx, row)
    await record_audit_log(
        db, action="hr.regularization.file_delete", user=ctx.user,
        resource_type=RESOURCE_TYPE, resource_id=employee.id,
        old_value={"file_id": str(row.id), "file_name": row.file_name},
    )
    return success_response(data=await _view(db, ctx, employee), message="已删除")
