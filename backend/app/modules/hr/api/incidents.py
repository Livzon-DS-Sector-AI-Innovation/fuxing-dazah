"""工伤/劳动纠纷台账路由。"""

from datetime import date
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse, StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.response import success_response
from app.modules.hr.api._deps import _xlsx_response
from app.modules.hr.deps import HrAccessContext, get_hr_scope
from app.modules.hr.schemas.incidents import IncidentCreate, IncidentUpdate
from app.modules.hr.service.incidents import IncidentService

router = APIRouter()


_INCIDENT_TYPE_LABELS = {"work_injury": "工伤", "labor_dispute": "劳动纠纷"}


_INCIDENT_STATUS_LABELS = {"processing": "处理中", "closed": "已结案"}


@router.get("/incidents", summary="工伤/劳动纠纷台账列表")
async def list_incidents(
    incident_type: str | None = Query(None),
    year: int | None = Query(None, description="按发生年份筛选"),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    service = IncidentService(session)
    rows = await service.list_records(incident_type=incident_type, year=year, hr_scope=hr_scope)
    return success_response(data=[{
        "id": str(r.id),
        "incident_type": r.incident_type,
        "employee_name": r.employee_name,
        "employee_number": r.employee_number,
        "department": r.department,
        "occurred_date": r.occurred_date,
        "description": r.description,
        "status": r.status,
        "remark": r.remark,
    } for r in rows])


@router.get("/incidents/export", summary="导出工伤/劳动纠纷台账（Excel）")
async def export_incidents(
    incident_type: str | None = Query(None, description="类型筛选（与列表同口径）"),
    year: int | None = Query(None, description="按发生年份筛选"),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> StreamingResponse:
    """导出事故台账为 Excel：筛选/数据范围与列表端点同口径（类型/年份英文值导出为中文）。"""
    from openpyxl import Workbook

    from app.modules.hr.xlsx_utils import write_sheet

    service = IncidentService(session)
    rows = await service.list_records(incident_type=incident_type, year=year, hr_scope=hr_scope)

    data = [[
        _INCIDENT_TYPE_LABELS.get(r.incident_type, r.incident_type),
        r.employee_name, r.employee_number, r.department,
        r.occurred_date, r.description,
        _INCIDENT_STATUS_LABELS.get(r.status, r.status),
        r.remark,
    ] for r in rows]

    wb = Workbook()
    ws = wb.active
    assert ws is not None  # 新建工作簿必有活动表
    ws.title = "事故台账"
    write_sheet(ws, ["类型", "当事人", "工号", "部门", "发生日期", "情况描述", "状态", "备注"], data)
    return _xlsx_response(wb, f"事故台账_{date.today().isoformat()}.xlsx")


@router.post("/incidents", summary="新增工伤/劳动纠纷记录", status_code=201)
async def create_incident(
    payload: IncidentCreate,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    service = IncidentService(session)
    rec = await service.create_incident(payload, hr_scope)
    return success_response(data={"id": str(rec.id)}, message="记录已新增", status_code=201)


@router.put("/incidents/{incident_id}", summary="更新工伤/劳动纠纷记录")
async def update_incident(
    incident_id: UUID,
    payload: IncidentUpdate,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    service = IncidentService(session)
    await service.update_incident(incident_id, payload, hr_scope)
    return success_response(message="记录已更新")


@router.delete("/incidents/{incident_id}", summary="删除工伤/劳动纠纷记录（软删除）")
async def delete_incident(
    incident_id: UUID,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    service = IncidentService(session)
    await service.delete_incident(incident_id)
    return success_response(message="已删除")
