"""用户多部门访问权限管理接口"""

from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.response import success_response
from app.modules.hr.deps import HrAccessContext, require_hr_access
from app.modules.hr.grant_scopes import grant_scope_catalog, normalize_scopes

router = APIRouter(tags=["HR-多部门访问控制"])


@router.get("/training-admins", summary="培训管理员候选列表（来自部门培训人员表）")
async def list_training_admins(
    session: AsyncSession = Depends(get_db),
    _ctx: HrAccessContext = Depends(require_hr_access("hr:settings:manage")),
):
    """从部门培训人员表的 training_admin 字段中提取人名，匹配 identity.users 返回可选用户列表。"""
    from app.modules.hr.models import DeptTrainingPersonnel
    from app.platform.identity.models import User as IdentityUser

    # 查出所有非空 training_admin 值并拼接为一个长字符串用于匹配
    rows = (await session.execute(
        select(DeptTrainingPersonnel.training_admin).where(
            DeptTrainingPersonnel.is_deleted == False,  # noqa: E712
            DeptTrainingPersonnel.training_admin.isnot(None),
            DeptTrainingPersonnel.training_admin != "",
        )
    )).scalars().all()
    all_admin_text = "".join(rows)

    # 查出 identity.users 中名字出现在 training_admin 文本中的用户
    users = (await session.execute(
        select(IdentityUser).where(
            IdentityUser.is_deleted == False,  # noqa: E712
        ).order_by(IdentityUser.name)
    )).scalars().all()

    data = [
        {"id": str(u.id), "name": u.name, "employee_no": u.employee_no}
        for u in users
        if u.name in all_admin_text
    ]

    return success_response(data=data)


class UserDepartmentAccessCreate(BaseModel):
    user_id: UUID
    department: str
    # 可管理内容：不传或空 = 全部内容
    scopes: list[str] | None = None


@router.get("/user-department-access", summary="列出所有多部门访问授权")
async def list_user_dept_access(
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=200),
    session: AsyncSession = Depends(get_db),
    _ctx: HrAccessContext = Depends(require_hr_access("hr:settings:manage")),
):
    from app.modules.hr.models import HrUserDepartmentAccess
    from app.platform.identity.models import User as IdentityUser

    base = (
        select(HrUserDepartmentAccess, IdentityUser.name)
        .outerjoin(IdentityUser, HrUserDepartmentAccess.user_id == IdentityUser.id)
        .where(HrUserDepartmentAccess.is_deleted == False)  # noqa: E712
        .order_by(HrUserDepartmentAccess.created_at.desc())
    )
    total = (await session.execute(
        select(func.count()).select_from(base.subquery())
    )).scalar() or 0
    rows = (await session.execute(
        base.offset((page - 1) * page_size).limit(page_size)
    )).all()
    data = [
        {
            "id": str(row[0].id),
            "user_id": str(row[0].user_id),
            "user_name": row[1],
            "department": row[0].department,
            # 空 = 全部内容；回空数组，前端不用判 null
            "scopes": row[0].scopes or [],
            "created_at": str(row[0].created_at) if row[0].created_at else None,
        }
        for row in rows
    ]
    # 可管理内容的目录随列表下发：设置页的下拉和列都读这一份，不在前端另抄
    return success_response(data=data, meta={
        "page": page, "page_size": page_size, "total": total,
        "grant_scopes": grant_scope_catalog(),
    })


def _normalize_grant_scopes(values: list[str] | None) -> list[str] | None:
    """接口入参收敛成入库形态；不在目录里的取值转成 400。"""
    try:
        return normalize_scopes(values)
    except ValueError as e:
        raise HTTPException(400, str(e))


@router.post("/user-department-access", summary="添加多部门访问授权")
async def create_user_dept_access(
    payload: UserDepartmentAccessCreate,
    session: AsyncSession = Depends(get_db),
    _ctx: HrAccessContext = Depends(require_hr_access("hr:settings:manage")),
):
    from app.modules.hr.models import HrUserDepartmentAccess

    scopes = _normalize_grant_scopes(payload.scopes)
    existing = (await session.execute(
        select(HrUserDepartmentAccess).where(
            HrUserDepartmentAccess.user_id == payload.user_id,
            HrUserDepartmentAccess.department == payload.department,
            HrUserDepartmentAccess.is_deleted == False,  # noqa: E712
        )
    )).scalar_one_or_none()
    if existing:
        raise HTTPException(400, "该用户已拥有此部门的访问权限")

    record = HrUserDepartmentAccess(
        user_id=payload.user_id,
        department=payload.department,
        scopes=scopes,
    )
    session.add(record)
    await session.commit()
    return success_response(message="授权已添加", status_code=201)


class UserDepartmentAccessUpdate(BaseModel):
    scopes: list[str] | None = None


@router.put("/user-department-access/{mapping_id}", summary="修改授权的可管理内容")
async def update_user_dept_access(
    mapping_id: UUID,
    payload: UserDepartmentAccessUpdate,
    session: AsyncSession = Depends(get_db),
    _ctx: HrAccessContext = Depends(require_hr_access("hr:settings:manage")),
) -> JSONResponse:
    """只改「可管理内容」：传空 = 恢复成全部内容。要换人或换部门，移除后重新授权。"""
    from app.modules.hr.models import HrUserDepartmentAccess

    scopes = _normalize_grant_scopes(payload.scopes)
    record = (await session.execute(
        select(HrUserDepartmentAccess).where(
            HrUserDepartmentAccess.id == mapping_id,
            HrUserDepartmentAccess.is_deleted == False,  # noqa: E712
        )
    )).scalar_one_or_none()
    if not record:
        raise HTTPException(404, "授权记录不存在")
    record.scopes = scopes
    await session.commit()
    # UPDATE 后重新查询再返回：flush 不回填 updated_at，响应阶段读属性会触发懒加载
    refreshed = (await session.execute(
        select(HrUserDepartmentAccess).where(HrUserDepartmentAccess.id == mapping_id)
    )).scalar_one()
    return success_response(
        data={"id": str(refreshed.id), "scopes": refreshed.scopes or []},
        message="授权已更新",
    )


@router.delete("/user-department-access/{mapping_id}", summary="移除多部门访问授权")
async def delete_user_dept_access(
    mapping_id: UUID,
    session: AsyncSession = Depends(get_db),
    _ctx: HrAccessContext = Depends(require_hr_access("hr:settings:manage")),
):
    from app.modules.hr.models import HrUserDepartmentAccess

    record = (await session.execute(
        select(HrUserDepartmentAccess).where(
            HrUserDepartmentAccess.id == mapping_id,
            HrUserDepartmentAccess.is_deleted == False,  # noqa: E712
        )
    )).scalar_one_or_none()
    if not record:
        raise HTTPException(404, "授权记录不存在")
    record.is_deleted = True
    await session.commit()
    return success_response(message="授权已移除")
