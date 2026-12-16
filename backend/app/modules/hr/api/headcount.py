"""编制数（部门定编）查询接口。

数据由员工档案同步顺带拉取（同一 Base 的定编数表 → hr.headcount_plans）；
现有人数/缺编不用飞书手填值，按 hr.employees 实时统计（口径：未离职）。
"""

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse, StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.response import success_response
from app.modules.hr.deps import HrAccessContext, get_hr_scope, require_hr_access
from app.modules.hr.service.headcount import HeadcountService
from app.modules.hr.xlsx_utils import xlsx_response

router = APIRouter(prefix="/headcount", tags=["HR-编制数"])


@router.get("/plans", summary="部门定编一览（在编实时统计 + 缺编 + 岗位明细）")
async def list_headcount_plans(
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
    _perm: HrAccessContext = Depends(require_hr_access("hr:profile:read")),
) -> JSONResponse:
    return success_response(data=await HeadcountService(session).collect_plans(hr_scope))


@router.get("/plans/export", summary="导出编制对账（Excel）")
async def export_headcount_plans(
    keyword: str | None = None,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
    _perm: HrAccessContext = Depends(require_hr_access("hr:profile:read")),
) -> StreamingResponse:
    """导出编制对账为 Excel：数据范围与列表一致，keyword 按部门模糊过滤（与前端搜索框同口径），末行合计。"""
    wb, filename = await HeadcountService(session).export_plans(hr_scope, keyword)
    return xlsx_response(wb, filename)
