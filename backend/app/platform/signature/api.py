"""在线签字 HTTP 路由：签字服务回调 + 当前登录用户发起的签字（跨业务）。

各业务的发起 / 查询仍由业务模块自己包薄端点（权限沿用业务权限码）；这里只有两类与业务
无关的接口——签字服务签完 / 撤销后的回调入口，以及「我发起的签字」：任何登录用户可以看
自己发起的记录和签名图、撤销自己发起的待签署记录，看不到也动不了别人发起的。
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import JSONResponse, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.response import paginated_response, success_response
from app.platform.identity.models import User
from app.platform.permission.deps import require_user
from app.platform.signature import service
from app.platform.signature.models import SignatureRequest

router = APIRouter()


def _out(record: SignatureRequest) -> dict[str, Any]:
    return {
        "token": record.token,
        "business_type": record.business_type,
        "business_label": service.business_label(record.business_type),
        "title": record.title,
        "signer_name": record.signer_name,
        "signer_id": record.signer_id,
        "status": service.effective_status(record),
        "created_at": record.created_at.isoformat() if record.created_at else None,
        "expires_at": record.expires_at.isoformat(),
        "signed_at": record.signed_at.isoformat() if record.signed_at else None,
        # 链接打开情况：None = 尚未从签字服务刷新到
        "opened_count": record.opened_count,
        "last_opened_at": record.last_opened_at.isoformat() if record.last_opened_at else None,
        "device_check": record.device_check,
        "device_info": dict(record.device_info) if record.device_info is not None else None,
        "has_signature": record.signature_png is not None,
    }


@router.post("/callback/{key}", summary="签字服务回调：签署完成 / 撤销后通知（无鉴权）")
async def signature_callback(key: str, db: AsyncSession = Depends(get_db)) -> JSONResponse:
    """签字服务调这里，不带凭证：请求体不采信，只当「凭 token 查一次」的信号。

    key 不认识回 404；查询没成功回 503，签字服务会按它的间隔重试（约 12 小时）。
    """
    try:
        result = await service.handle_callback(db, key=key)
    except service.CallbackUnverifiedError as e:
        raise HTTPException(status_code=503, detail="签署状态暂时无法核实，请稍后重试") from e
    # 签字行先提交、放开行锁，再通知发起人和做业务回写（原因见 service.finish_callback）
    await db.commit()
    await service.finish_callback(db, result)
    return success_response(message="已处理")


@router.get("/mine", summary="我发起的签字（全部业务，最新在前）")
async def list_my_signatures(
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_user),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=200),
) -> JSONResponse:
    """打开列表时顺手向签字服务刷新待签署的记录：签完 / 撤销平时由回调落库，这里是
    用户主动查看时的兜底，签了就把签名图取回来。"""
    records, total = await service.list_initiated_by(
        db, user_id=user.id, offset=(page - 1) * page_size, limit=page_size,
    )
    return paginated_response([_out(record) for record in records], page, page_size, total)


@router.get("/mine/{token}/signature.png", summary="我发起的某条签字的签名图")
async def my_signature_png(
    token: str,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_user),
) -> Response:
    data = await service.get_initiated_signature_png(db, user_id=user.id, token=token)
    return Response(content=data, media_type="image/png")


@router.delete("/mine/{token}", summary="撤销我发起的一条待签署签字")
async def revoke_my_signature(
    token: str,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_user),
) -> JSONResponse:
    """撤销后签署链接立即失效、不能恢复；还要签得重新发起。别人发起的按不存在处理。"""
    await service.revoke_initiated(db, user_id=user.id, token=token)
    return success_response(message="已撤销，签署链接已失效")
