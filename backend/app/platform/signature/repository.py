"""在线签字数据访问。

业务侧查询一律带业务范围（business_type + business_id）过滤——token 全局
唯一但业务无权感知其它业务的记录，跨业务一律视为不存在。「我发起的签字」
按发起人（created_by）过滤，只认自己发起的。
"""

from __future__ import annotations

import uuid

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.platform.signature.models import SignatureRequest, SignatureStatus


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


async def list_initiated_by(
    db: AsyncSession, *, user_id: uuid.UUID, offset: int = 0, limit: int = 20,
) -> list[SignatureRequest]:
    """某位用户发起的签字（跨业务），最新在前。"""
    stmt = (
        select(SignatureRequest)
        .where(
            SignatureRequest.created_by == user_id,
            SignatureRequest.is_deleted == False,  # noqa: E712
        )
        .order_by(SignatureRequest.created_at.desc(), SignatureRequest.id.desc())
        .offset(offset)
        .limit(limit)
    )
    return list((await db.execute(stmt)).scalars().all())


async def list_pending(db: AsyncSession) -> list[SignatureRequest]:
    """全部待签署的记录（跨业务、含已过有效期但还没确认到终态的），最早的在前。"""
    stmt = (
        select(SignatureRequest)
        .where(
            SignatureRequest.status == SignatureStatus.PENDING.value,
            SignatureRequest.is_deleted == False,  # noqa: E712
        )
        .order_by(SignatureRequest.created_at)
    )
    return list((await db.execute(stmt)).scalars())


async def count_initiated_by(db: AsyncSession, *, user_id: uuid.UUID) -> int:
    stmt = select(func.count()).select_from(SignatureRequest).where(
        SignatureRequest.created_by == user_id,
        SignatureRequest.is_deleted == False,  # noqa: E712
    )
    return int((await db.execute(stmt)).scalar_one())


async def get_initiated_by_token(
    db: AsyncSession, *, user_id: uuid.UUID, token: str,
) -> SignatureRequest | None:
    """按 token 取一条，且必须是这位用户自己发起的。"""
    stmt = select(SignatureRequest).where(
        SignatureRequest.created_by == user_id,
        SignatureRequest.token == token,
        SignatureRequest.is_deleted == False,  # noqa: E712
    )
    return (await db.execute(stmt)).scalar_one_or_none()
