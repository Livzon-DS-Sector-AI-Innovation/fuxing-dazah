"""用户多部门访问权限管理接口"""

from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.response import success_response
from app.modules.hr.deps import HrAccessContext, require_hr_access
from app.modules.hr.grant_scopes import grant_scope_catalog
from app.modules.hr.schemas.user_department_access import (
    UserDepartmentAccessCreate,
    UserDepartmentAccessUpdate,
)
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
    from app.modules.hr.employee_sync.roster_varieties import roster_variety_options
    from app.modules.hr.employee_sync.variety_scope import NO_VARIETY_MARK

    data, total = await UserDepartmentAccessService(session).list_access(page, page_size)
    # 可管理内容的目录与品种选项随列表下发：设置页的下拉和列都读这一份，不在前端另抄。
    # 品种选项 = 名单上出现过的值去掉「——」（它表示没填品种，作为限定值没有意义）
    grant_varieties = [
        v for v in await roster_variety_options(session) if v != NO_VARIETY_MARK
    ]
    return success_response(data=data, meta={
        "page": page, "page_size": page_size, "total": total,
        "grant_scopes": grant_scope_catalog(),
        "grant_varieties": grant_varieties,
    })


@router.get("/user-department-access/person-options", summary="「指定人员」的候选（培训人员名单，按姓名 / 工号搜索）")
async def list_grant_person_options(
    keyword: str | None = Query(None, max_length=64, description="姓名 / 工号关键词，空 = 不筛"),
    limit: int = Query(50, ge=1, le=200),
    session: AsyncSession = Depends(get_db),
    _ctx: HrAccessContext = Depends(require_hr_access("hr:settings:manage")),
) -> JSONResponse:
    """授权「指定人员」的下拉候选：全名单搜索、不按部门限制（兼任的人要从授权部门以外选）。"""
    data = await UserDepartmentAccessService(session).search_people(keyword, limit)
    return success_response(data=data, meta={"keyword": keyword, "limit": limit})


@router.post("/user-department-access", summary="添加多部门访问授权")
async def create_user_dept_access(
    payload: UserDepartmentAccessCreate,
    session: AsyncSession = Depends(get_db),
    _ctx: HrAccessContext = Depends(require_hr_access("hr:settings:manage")),
) -> JSONResponse:
    """可管理内容不在目录里、指定人员的工号不在培训人员名单上都报 400。"""
    try:
        await UserDepartmentAccessService(session).create(payload)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return success_response(message="授权已添加", status_code=201)


@router.put("/user-department-access/{mapping_id}", summary="修改授权的可管理内容、品种限定与指定人员")
async def update_user_dept_access(
    mapping_id: UUID,
    payload: UserDepartmentAccessUpdate,
    session: AsyncSession = Depends(get_db),
    _ctx: HrAccessContext = Depends(require_hr_access("hr:settings:manage")),
) -> JSONResponse:
    """改「可管理内容」「品种限定」「指定人员」：都传空 = 全部内容 + 不限定 + 没有指定人员。

    要换人或换部门，移除后重新授权。
    """
    try:
        data = await UserDepartmentAccessService(session).update_grant(mapping_id, payload)
    except ValueError as e:
        raise HTTPException(400, str(e))
    if data is None:
        raise HTTPException(404, "授权记录不存在")
    return success_response(data=data, message="授权已更新")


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
