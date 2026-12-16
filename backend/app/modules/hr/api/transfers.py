"""员工异动记录路由。"""

from uuid import UUID

from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.response import paginated_response, success_response
from app.modules.hr.deps import HrAccessContext, get_hr_scope
from app.modules.hr.schemas.employee import TransferCreate
from app.modules.hr.service.transfers import TransferService

router = APIRouter()


@router.get("/transfers", summary="员工异动记录列表")
async def list_transfers(
    employee_id: UUID = Query(...),
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=200),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    """查询某员工的异动记录（分页）。"""
    service = TransferService(session)
    records, total = await service.list_for_employee(
        employee_id=employee_id, page=page, page_size=page_size, hr_scope=hr_scope,
    )
    return paginated_response(
        data=[{
            "id": str(t.id), "transfer_type": t.transfer_type,
            "from_department": t.from_department, "to_department": t.to_department,
            "from_position": t.from_position, "to_position": t.to_position,
            "effective_date": str(t.effective_date) if t.effective_date else None,
            "reason": t.reason, "created_at": str(t.created_at),
        } for t in records],
        page=page, page_size=page_size, total=total,
    )


@router.post("/transfers", summary="创建员工异动记录")
async def create_transfer(
    payload: TransferCreate,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    """新增员工异动记录（受限用户仅可操作授权范围内员工）。"""
    service = TransferService(session)
    t = await service.create_transfer(payload, hr_scope)
    return success_response(data={"id": str(t.id)}, message="异动记录创建成功", status_code=201)
