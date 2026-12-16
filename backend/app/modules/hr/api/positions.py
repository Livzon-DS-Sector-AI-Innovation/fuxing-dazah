"""职位（编制）路由。"""

from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.response import success_response
from app.modules.hr.deps import HrAccessContext, get_hr_scope
from app.modules.hr.schemas.positions import PositionCreate, PositionHeadcountUpdate
from app.modules.hr.service.positions import PositionService

router = APIRouter()


@router.get("/positions", summary="职位列表（按部门筛选）")
async def list_positions(
    department: str | None = Query(None, description="部门名称筛选"),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    """返回职位列表，可按部门筛选，包含关联的培训大类（受限用户仅见授权部门）。"""
    service = PositionService(session)
    return success_response(data=await service.list_positions(department, hr_scope))


@router.post("/positions", summary="新建职位")
async def create_position(
    payload: PositionCreate,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    """手动新建一个职位，写入 hr.positions 表。"""
    hr_scope.ensure_dept_writable([payload.department])
    service = PositionService(session)
    pos = await service.create_position(payload)
    return success_response(
        data={"id": str(pos.id), "department": pos.department, "name": pos.name, "headcount": pos.headcount},
        message="职位创建成功",
        status_code=201,
    )


@router.put("/positions/by-name/{position_name}", summary="维护职位编制人数")
async def update_position_headcount(
    position_name: str,
    payload: PositionHeadcountUpdate,
    department: str = Query(..., description="部门名称"),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    """更新职位编制人数（人力看板编制达成率数据源）。"""
    hr_scope.ensure_dept_writable([department])
    service = PositionService(session)
    first = await service.update_headcount(department, position_name, payload.headcount)
    return success_response(
        data={"department": first.department, "name": first.name, "headcount": first.headcount},
        message="编制人数已更新",
    )


@router.delete("/positions/by-name/{position_name}", summary="按名称删除职位")
async def delete_position_by_name(
    position_name: str,
    department: str = Query(..., description="部门名称"),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    """删除指定部门和名称的职位，同时清除关联的 SOP 目录条目。"""
    hr_scope.ensure_dept_writable([department])
    service = PositionService(session)
    await service.delete_by_name(department, position_name)
    return success_response(message="删除成功")


@router.get("/positions/departments", summary="职位表中所有部门")
async def list_position_departments(
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    service = PositionService(session)
    return success_response(data=await service.list_departments(hr_scope))
