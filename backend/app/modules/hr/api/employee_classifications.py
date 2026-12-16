"""员工自定义分类路由。"""

from uuid import UUID

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.response import success_response
from app.modules.hr.deps import HrAccessContext, get_hr_scope
from app.modules.hr.schemas.employee_classifications import (
    EmployeeClassificationCreate,
    EmployeeClassificationRemoveMembers,
    EmployeeClassificationRename,
)
from app.modules.hr.service.employee_classifications import (
    EmployeeClassificationService,
)

router = APIRouter()


@router.get("/employee-classifications", summary="员工分类清单")
async def list_employee_classifications(
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    """返回当前用户的分类清单（含每个分类下的人数）。"""
    service = EmployeeClassificationService(session)
    rows, counts = await service.list_classifications(hr_scope)
    return success_response(data=[
        {"id": str(c.id), "name": c.name, "count": counts.get(c.name, 0)}
        for c in rows
    ])


@router.post("/employee-classifications", summary="新增分类")
async def create_employee_classification(
    payload: EmployeeClassificationCreate,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    service = EmployeeClassificationService(session)
    c = await service.create_classification(payload, hr_scope)
    return success_response(data={"id": str(c.id), "name": c.name}, message="已新增", status_code=201)


@router.put("/employee-classifications/{class_id}", summary="修改分类名称")
async def rename_employee_classification(
    class_id: UUID,
    payload: EmployeeClassificationRename,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    """分类改名。标签只按名称关联（无外键），同名标签须一并改，否则成员全部失联。"""
    service = EmployeeClassificationService(session)
    data, renamed = await service.rename_classification(class_id, payload, hr_scope)
    if renamed:
        return success_response(data=data, message="已保存")
    return success_response(data=data)


@router.get("/employee-classifications/{class_id}/members", summary="分类下的人员")
async def list_classification_members(
    class_id: UUID,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    """查看某分类下收纳的具体人员。"""
    service = EmployeeClassificationService(session)
    rows = await service.list_members(class_id, hr_scope)
    return success_response(data=[
        {"name": r[0], "employee_number": r[1], "department": r[2], "position": r[3]}
        for r in rows
    ])


@router.post("/employee-classifications/{class_id}/remove-members", summary="批量移除分类人员")
async def remove_classification_members(
    class_id: UUID,
    payload: EmployeeClassificationRemoveMembers,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    """把选中的人员从该分类中移除（仅解除分类，不影响员工档案）。"""
    service = EmployeeClassificationService(session)
    removed = await service.remove_members(class_id, payload, hr_scope)
    return success_response(data={"removed": removed}, message=f"已移除 {removed} 人")


@router.delete("/employee-classifications/{class_id}", summary="删除分类")
async def delete_employee_classification(
    class_id: UUID,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    """删除分类清单项，同时解除该分类下所有员工的标签。"""
    service = EmployeeClassificationService(session)
    await service.delete_classification(class_id, hr_scope)
    return success_response(message="已删除")
