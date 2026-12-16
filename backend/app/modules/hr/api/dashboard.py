"""人事看板统计路由。"""

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.response import success_response
from app.modules.hr.deps import HrAccessContext, get_hr_scope
from app.modules.hr.service.dashboard import DashboardService

router = APIRouter()


@router.get("/dashboard/stats", summary="人事仪表盘统计数据")
async def get_dashboard_stats(
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    """返回仪表盘所有统计数据：KPI汇总、学历分布、部门人数、入职统计、离职统计。"""
    service = DashboardService(session)
    data = await service.get_dashboard_stats(hr_scope)
    return success_response(data=data)
