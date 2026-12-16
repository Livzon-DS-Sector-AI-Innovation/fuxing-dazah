"""劳动合同续签流程的 HTTP 路由：发起续签 / 标记终止 / 撤销。

路径都在 /labor-contracts 下，权限沿用 deps._HR_PATH_PERMISSIONS 里 /labor-contracts 的
既有通配登记（POST = 管理）；三个写操作与扫描件归档同口径，只对全量数据范围（HR）开放。
本 router 要排在主 router 之前：/labor-contracts/renewals 是两段路径，排在后面会被
/labor-contracts/{contract_id} 的 UUID 参数先接走。
"""

import logging
from uuid import UUID

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.exceptions import ForbiddenException, NotFoundException
from app.core.response import success_response
from app.modules.hr.deps import HrAccessContext, require_hr_access
from app.modules.hr.labor_contract import renewal
from app.modules.hr.labor_contract import repository as repo
from app.platform.audit.service import record_audit_log

logger = logging.getLogger(__name__)

router = APIRouter(tags=["HR-劳动合同"])

RESOURCE_TYPE = "hr_contract_renewal"


class RenewalInput(BaseModel):
    employee_number: str = Field(..., max_length=32, description="工号")


def _ensure_hr(ctx: HrAccessContext) -> None:
    """发起续签会惊动部门负责人和员工本人，只让 HR（全量数据范围）来办。"""
    if not ctx.is_unrestricted:
        raise ForbiddenException("数据范围限制：合同续签仅限 HR（全量数据范围）")


@router.post("/labor-contracts/renewals", summary="发起续签（飞书卡片请部门负责人确认）")
async def start_renewal(
    payload: RenewalInput,
    db: AsyncSession = Depends(get_db),
    ctx: HrAccessContext = Depends(require_hr_access("hr:contract:manage")),
) -> JSONResponse:
    _ensure_hr(ctx)
    record = await renewal.initiate(
        db, employee_number=payload.employee_number, user_id=ctx.user.id,
    )
    await record_audit_log(
        db, action="hr.contract.renew", user=ctx.user,
        resource_type=RESOURCE_TYPE, resource_id=record.id,
        new_value={
            "employee_number": record.employee_number,
            "current_end_date": record.current_end_date.isoformat(),
            "leader_name": record.leader_name,
        },
    )
    message = f"已通知部门负责人 {record.leader_name} 确认"
    if record.employee_open_id is None:
        message += "；没找到员工的飞书账号，负责人同意后需线下通知本人"
    return success_response(data=renewal.renewal_dict(record), message=message)


@router.post("/labor-contracts/terminations", summary="标记终止（到期不续签）")
async def terminate_contract(
    payload: RenewalInput,
    db: AsyncSession = Depends(get_db),
    ctx: HrAccessContext = Depends(require_hr_access("hr:contract:manage")),
) -> JSONResponse:
    _ensure_hr(ctx)
    record = await renewal.terminate(
        db, employee_number=payload.employee_number, user_id=ctx.user.id,
    )
    await record_audit_log(
        db, action="hr.contract.terminate", user=ctx.user,
        resource_type=RESOURCE_TYPE, resource_id=record.id,
        new_value={
            "employee_number": record.employee_number,
            "current_end_date": record.current_end_date.isoformat(),
        },
    )
    return success_response(data=renewal.renewal_dict(record), message="已标记终止")


@router.post("/labor-contracts/renewals/{renewal_id}/cancel", summary="撤销续签 / 终止记录")
async def cancel_renewal(
    renewal_id: UUID,
    db: AsyncSession = Depends(get_db),
    ctx: HrAccessContext = Depends(require_hr_access("hr:contract:manage")),
) -> JSONResponse:
    _ensure_hr(ctx)
    record = await repo.get_renewal(db, renewal_id, for_update=True)
    if record is None:
        raise NotFoundException("续签记录", str(renewal_id))
    old_status = record.status
    record = await renewal.cancel(db, record, user_id=ctx.user.id)
    await record_audit_log(
        db, action="hr.contract.renewal.cancel", user=ctx.user,
        resource_type=RESOURCE_TYPE, resource_id=record.id,
        old_value={"employee_number": record.employee_number, "status": old_status},
    )
    return success_response(data=renewal.renewal_dict(record), message="已撤销")
