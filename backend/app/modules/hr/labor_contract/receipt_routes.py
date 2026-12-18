"""劳动合同签收确认的 HTTP 路由：查签收情况 / 发送 / 取签名图。

路径都在 /labor-contracts 下，权限沿用 deps._HR_PATH_PERMISSIONS 里 /labor-contracts 的
既有通配登记（GET = 查看、POST = 管理）。三个接口都只对全量数据范围（HR）开放，与扫描件
归档、续签同口径：签收情况带着员工本人的签名图，不随部门范围外露。
"""

import logging
from uuid import UUID

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.exceptions import ForbiddenException
from app.core.response import success_response
from app.modules.hr.deps import HrAccessContext, require_hr_access
from app.modules.hr.labor_contract import receipt, service
from app.modules.hr.labor_contract.models import LaborContract
from app.modules.hr.labor_contract.routes import _ensure_in_scope
from app.platform.audit.service import record_audit_log
from app.platform.signature import public_api as signature

logger = logging.getLogger(__name__)

router = APIRouter(tags=["HR-劳动合同"])

RESOURCE_TYPE = "hr_labor_contract"


def _ensure_hr(ctx: HrAccessContext) -> None:
    """签收确认会向员工本人发飞书卡片，签名图也是员工本人的：只让 HR（全量数据范围）来办。"""
    if not ctx.is_unrestricted:
        raise ForbiddenException("数据范围限制：合同签收确认仅限 HR（全量数据范围）")


async def _load(db: AsyncSession, ctx: HrAccessContext, contract_id: UUID) -> LaborContract:
    contract = await service.get_or_404(db, contract_id)
    await _ensure_in_scope(db, ctx, contract)
    return contract


@router.get("/labor-contracts/{contract_id}/receipt", summary="合同签收情况（状态、能否发送、历次发送记录）")
async def get_receipt(
    contract_id: UUID,
    db: AsyncSession = Depends(get_db),
    ctx: HrAccessContext = Depends(require_hr_access("hr:contract:read")),
) -> JSONResponse:
    """打开详情时调用：待签署的记录在这里顺手向签字服务刷新。"""
    _ensure_hr(ctx)
    contract = await _load(db, ctx, contract_id)
    return success_response(data=await receipt.state(db, contract))


@router.post("/labor-contracts/{contract_id}/receipt/send", summary="发送签收确认（飞书卡片 + 签署链接给员工本人）")
async def send_receipt(
    contract_id: UUID,
    db: AsyncSession = Depends(get_db),
    ctx: HrAccessContext = Depends(require_hr_access("hr:contract:manage")),
) -> JSONResponse:
    _ensure_hr(ctx)
    contract = await _load(db, ctx, contract_id)
    data = await receipt.send(db, contract=contract, user_id=ctx.user.id)
    await record_audit_log(
        db, action="hr.contract.receipt.send", user=ctx.user,
        resource_type=RESOURCE_TYPE, resource_id=contract.id,
        new_value={"employee_number": contract.employee_number, "name": contract.name},
    )
    return success_response(data=data, message="已发送，等员工签署")


@router.get("/labor-contracts/{contract_id}/receipt/signatures/{token}", summary="签收确认的签名图")
async def receipt_signature_png(
    contract_id: UUID,
    token: str,
    db: AsyncSession = Depends(get_db),
    ctx: HrAccessContext = Depends(require_hr_access("hr:contract:read")),
) -> Response:
    """签名图按「这份合同 + token」取，别的合同的 token 在这里不存在。"""
    _ensure_hr(ctx)
    contract = await _load(db, ctx, contract_id)
    data = await signature.get_signature_png(
        db, business_type=receipt.BUSINESS_TYPE, business_id=str(contract.id), token=token,
    )
    return Response(content=data, media_type="image/png")
