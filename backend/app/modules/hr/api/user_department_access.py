"""用户多部门访问权限管理接口"""

from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.response import paginated_response, success_response
from app.modules.hr.deps import HrAccessContext, require_hr_access
from app.modules.hr.schemas.user_department_access import UserDepartmentAccessCreate
from app.modules.hr.service.user_department_access import UserDepartmentAccessService

router = APIRouter(tags=["HR-多部门访问控制"])


@router.get("/training-admins", summary="培训管理员候选列表（来自部门培训人员表）")
async def list_training_admins(
    session: AsyncSession = Depends(get_db),
    _ctx: HrAccessContext = Depends(require_hr_access("hr:settings:manage")),
) -> JSONResponse:
    """从部门培训人员表的 training_admin 字段中提取人名，匹配 identity.users 返回可选用户列表。"""
    data = await UserDepartmentAccessService(session).list_training_admins()
    return success_response(data=data)


@router.get("/user-department-access", summary="列出所有多部门访问授权")
async def list_user_dept_access(
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=200),
    session: AsyncSession = Depends(get_db),
    _ctx: HrAccessContext = Depends(require_hr_access("hr:settings:manage")),
) -> JSONResponse:
    data, total = await UserDepartmentAccessService(session).list_access(page, page_size)
    return paginated_response(data=data, page=page, page_size=page_size, total=total)


@router.post("/user-department-access", summary="添加多部门访问授权")
async def create_user_dept_access(
    payload: UserDepartmentAccessCreate,
    session: AsyncSession = Depends(get_db),
    _ctx: HrAccessContext = Depends(require_hr_access("hr:settings:manage")),
) -> JSONResponse:
    try:
        await UserDepartmentAccessService(session).create(payload)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return success_response(message="授权已添加", status_code=201)


@router.delete("/user-department-access/{mapping_id}", summary="移除多部门访问授权")
async def delete_user_dept_access(
    mapping_id: UUID,
    session: AsyncSession = Depends(get_db),
    _ctx: HrAccessContext = Depends(require_hr_access("hr:settings:manage")),
) -> JSONResponse:
    try:
        await UserDepartmentAccessService(session).delete(mapping_id)
    except ValueError as e:
        raise HTTPException(404, str(e))
    return success_response(message="授权已移除")
