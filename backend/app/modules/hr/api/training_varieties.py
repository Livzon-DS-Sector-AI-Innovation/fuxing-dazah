"""培训品种字典路由：名单「品种/兼任品种」与授权「品种限定」的选项维护。"""

from uuid import UUID

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.exceptions import AppException, ForbiddenException
from app.core.response import success_response
from app.modules.hr.deps import HrAccessContext, get_hr_scope
from app.modules.hr.employee_sync.variety_dict import (
    create_variety,
    delete_variety,
    legacy_variety_names,
    list_varieties,
    rename_variety,
    set_variety_active,
    variety_dict,
)

router = APIRouter()


def _require_full_scope(hr_scope: HrAccessContext) -> None:
    """品种字典是全 HR 共享数据（表没有部门字段）：改名/停用/删除会影响所有部门的
    名单与授权品种限定，只允许数据范围为全部的管理员操作（2026-12-21 评审口径）。"""
    if not hr_scope.is_unrestricted:
        raise ForbiddenException(
            "品种字典是全局数据（改名/停用/删除会影响所有部门的名单与授权品种限定），"
            "仅数据范围为全部的管理员可操作"
        )


class VarietyCreate(BaseModel):
    name: str = Field(..., max_length=64, description="品种名")


class VarietyUpdate(BaseModel):
    name: str | None = Field(None, max_length=64, description="新品种名（提供时改名，连带名单与授权）")
    is_active: bool | None = Field(None, description="启用/停用")


@router.get("/training-varieties", summary="品种字典列表（含停用）")
async def list_training_varieties(
    session: AsyncSession = Depends(get_db),
    _ctx: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    """品种字典全量（含停用），供品种管理页展示；meta.legacy = 名单/授权里出现但
    还没进字典的存量品种名（页面上可逐个「收录」进字典，迁移不做数据回填）。"""
    rows = await list_varieties(session)
    return success_response(
        data=[variety_dict(r) for r in rows],
        meta={"legacy": await legacy_variety_names(session)},
    )


@router.post("/training-varieties", summary="新增品种")
async def add_training_variety(
    payload: VarietyCreate,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    """新增一个品种，进入名单编辑与授权限定的选项池。"""
    _require_full_scope(hr_scope)
    row = await create_variety(session, payload.name, updated_by=hr_scope.user.id)
    await session.commit()
    return success_response(data=variety_dict(row), message="品种已新增", status_code=201)


@router.put("/training-varieties/{variety_id}", summary="改名或启停用品种")
async def update_training_variety(
    variety_id: UUID,
    payload: VarietyUpdate,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    """改名连带更新名单品种/兼任品种与授权品种限定；is_active 控制是否出现在选项池。"""
    _require_full_scope(hr_scope)
    if payload.name is None and payload.is_active is None:
        raise AppException(status_code=422, message="没有要修改的内容")
    stats: dict[str, int] = {}
    if payload.is_active is not None:
        row = await set_variety_active(
            session, variety_id, payload.is_active, updated_by=hr_scope.user.id,
        )
    if payload.name is not None:
        row, stats = await rename_variety(
            session, variety_id, payload.name, updated_by=hr_scope.user.id,
        )
    await session.commit()
    message = "已保存"
    if stats.get("roster") or stats.get("grants"):
        message = f"已改名，名单 {stats['roster']} 行、授权品种限定 {stats['grants']} 条一并更新"
    return success_response(data=variety_dict(row), message=message)


@router.delete("/training-varieties/{variety_id}", summary="删除品种")
async def remove_training_variety(
    variety_id: UUID,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    """删除无人使用的品种；名单或授权还在引用时拒绝（引导先改名或停用）。"""
    _require_full_scope(hr_scope)
    await delete_variety(session, variety_id, updated_by=hr_scope.user.id)
    await session.commit()
    return success_response(message="已删除")
