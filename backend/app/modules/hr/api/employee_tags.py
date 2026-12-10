"""员工标签路由。"""

from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.response import success_response
from app.modules.hr.deps import HrAccessContext, get_hr_scope
from app.modules.hr.schemas.employee_tags import EmployeeTagSave
from app.modules.hr.service.employee_tags import EmployeeTagService

router = APIRouter()


@router.get("/employee-tags", summary="员工标签列表")
async def list_employee_tags(
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    # 当前用户创建的标签清单（含每个标签下的人数）
    service = EmployeeTagService(session)
    rows = await service.list_tag_counts(hr_scope)
    tags = [{"tag_name": row[0], "count": row[1]} for row in rows]
    return success_response(data=tags)


@router.post("/employee-tags", summary="操作员工标签")
async def save_employee_tag(
    payload: EmployeeTagSave,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    service = EmployeeTagService(session)
    await service.save_tag(payload, hr_scope)
    return success_response(message="操作成功")


@router.get("/employee-tags/by-employee", summary="查询员工标签")
async def get_employee_tags(
    employee_number: str = Query(...),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    service = EmployeeTagService(session)
    rows = await service.get_employee_tags(employee_number, hr_scope)
    tags = [{"tag_name": row[0], "created_by": row[1]} for row in rows]
    return success_response(data=tags)
