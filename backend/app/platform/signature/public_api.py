"""在线签字平台的稳定公共接口。

业务模块需要发起/查询员工签字时，只依赖本文件中的契约，不直接依赖
``app.platform.signature.service`` 或外部集成客户端。``business_type`` /
``business_id`` 由调用模块自定义（如模块名 + 业务行 ID），并自行保证其
访问控制——本接口不校验业务权限。
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.platform.integrations.signature import (
    ImageContent,
    MarkdownContent,
    PdfContent,
    SignatureContent,
)
from app.platform.signature import service

__all__ = [
    "BusinessSignature",
    "ImageContent",
    "MarkdownContent",
    "PdfContent",
    "SignatureContent",
    "SignatureInitiation",
    "get_signature_png",
    "initiate_signature",
    "list_business_signatures",
    "register_signature_business",
]


@dataclass(frozen=True, slots=True)
class SignatureInitiation:
    """发起结果：``sign_url`` 发给签署人（如飞书卡片），``token`` 留作查询。"""

    token: str
    sign_url: str
    expires_at: datetime


@dataclass(frozen=True, slots=True)
class BusinessSignature:
    """一条签字发起的签署情况；``signature_png`` 经 get_signature_png 单取。"""

    token: str
    status: str
    title: str
    signer_name: str
    signer_id: str | None
    created_at: datetime
    expires_at: datetime
    signed_at: datetime | None
    # 链接打开情况：opened_count 大于 0 即「员工已点开过」；None=尚未刷新到
    opened_count: int | None
    last_opened_at: datetime | None
    device_check: str | None
    device_info: dict[str, Any] | None
    has_signature: bool
    # 签署链接：业务在发起之后的别的请求里还要把它发给签署人时用（带缺省，构造方不用改）
    sign_url: str = ""


async def initiate_signature(
    db: AsyncSession,
    *,
    business_type: str,
    business_id: str,
    title: str,
    signer_name: str,
    signer_id: str | None = None,
    content: Sequence[SignatureContent],
    initiated_by: uuid.UUID | None = None,
) -> SignatureInitiation:
    """发起员工签字；非幂等，防重由调用方负责。外部服务故障抛 502 AppException。"""
    record = await service.initiate(
        db,
        business_type=business_type,
        business_id=business_id,
        title=title,
        signer_name=signer_name,
        signer_id=signer_id,
        content=content,
        initiated_by=initiated_by,
    )
    return SignatureInitiation(
        token=record.token,
        sign_url=record.sign_url,
        expires_at=record.expires_at,
    )


async def list_business_signatures(
    db: AsyncSession, *, business_type: str, business_id: str, refresh: bool = True,
) -> list[BusinessSignature]:
    """查询某业务下全部签字发起的签署情况。

    refresh=True（默认）时 pending 记录会内联拉远端刷新，见到已签署时把签名证据落本库
    ——给用户正在看的页面用。refresh=False 只读本库：签字状态平时由签字服务回调落库，
    给不该外呼的后台任务用。
    """
    records = await service.list_for_business(
        db, business_type=business_type, business_id=business_id, refresh=refresh,
    )
    return [
        BusinessSignature(
            token=r.token,
            status=service.effective_status(r),
            title=r.title,
            signer_name=r.signer_name,
            signer_id=r.signer_id,
            created_at=r.created_at,
            expires_at=r.expires_at,
            signed_at=r.signed_at,
            opened_count=r.opened_count,
            last_opened_at=r.last_opened_at,
            device_check=r.device_check,
            device_info=dict(r.device_info) if r.device_info is not None else None,
            has_signature=r.signature_png is not None,
            sign_url=r.sign_url,
        )
        for r in records
    ]


async def get_signature_png(
    db: AsyncSession, *, business_type: str, business_id: str, token: str
) -> bytes:
    """取签名图（透明背景 PNG）；未签署或跨业务访问抛 404 AppException。"""
    return await service.get_signature_png(
        db, business_type=business_type, business_id=business_id, token=token
    )


def register_signature_business(
    business_type: str,
    label: str,
    *,
    on_changed: service.SignatureChangeHook | None = None,
) -> None:
    """业务模块登记自己的签字业务名称（模块加载时调一次）。

    「我发起的签字」公共列表按这个名称标明是哪个业务发起的，平台不认识各业务。
    on_changed: ``async def hook(db, business_id: str) -> None``。签字服务回调落库并提交后调用，
    业务把变化抄到自己的表上；状态读时现算的业务不用传。
    """
    service.register_business(business_type, label, on_changed=on_changed)
