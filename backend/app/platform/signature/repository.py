"""在线签字数据访问。

所有查询一律带业务范围（business_type + business_id）过滤——token 全局
唯一但业务无权感知其它业务的记录，跨业务一律视为不存在。
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.platform.signature.models import SignatureRequest


async def create(db: AsyncSession, record: SignatureRequest) -> SignatureRequest:
    db.add(record)
    await db.flush()
    return record


async def list_for_business(
    db: AsyncSession, *, business_type: str, business_id: str
) -> list[SignatureRequest]:
    """某业务下全部签字发起，最新在前。"""
    stmt = (
        select(SignatureRequest)
        .where(
            SignatureRequest.business_type == business_type,
            SignatureRequest.business_id == business_id,
            SignatureRequest.is_deleted == False,  # noqa: E712
        )
        .order_by(SignatureRequest.created_at.desc(), SignatureRequest.id.desc())
    )
    return list((await db.execute(stmt)).scalars())


async def get_by_token(
    db: AsyncSession, *, business_type: str, business_id: str, token: str
) -> SignatureRequest | None:
    """按 token 查单条（限本业务范围）。"""
    stmt = select(SignatureRequest).where(
        SignatureRequest.business_type == business_type,
        SignatureRequest.business_id == business_id,
        SignatureRequest.token == token,
        SignatureRequest.is_deleted == False,  # noqa: E712
    )
    return (await db.execute(stmt)).scalar_one_or_none()
