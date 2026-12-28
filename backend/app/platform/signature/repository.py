"""在线签字数据访问。

业务侧查询一律带业务范围（business_type + business_id）过滤——token 全局
唯一但业务无权感知其它业务的记录，跨业务一律视为不存在。「我发起的签字」
按发起人（created_by）过滤，只认自己发起的。
"""

from __future__ import annotations

import uuid

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.platform.identity.models import User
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


async def get_by_callback_key(db: AsyncSession, *, key: str) -> SignatureRequest | None:
    """按回调地址里的 key 查单条；回调入口没有业务范围，靠 key 的随机性定位记录。"""
    stmt = select(SignatureRequest).where(
        SignatureRequest.callback_key == key,
        SignatureRequest.is_deleted == False,  # noqa: E712
    )
    return (await db.execute(stmt)).scalar_one_or_none()


async def get_initiator_open_id(db: AsyncSession, user_id: uuid.UUID) -> str | None:
    """发起人的飞书账号（签完后通知他）；账号停用或没有返回 None。"""
    stmt = select(User.feishu_open_id).where(
        User.id == user_id,
        User.is_deleted == False,  # noqa: E712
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


async def claim_signed(db: AsyncSession, record_id: uuid.UUID) -> int:
    """认领「待签署 → 已签署」这次变化：返回 1 = 这次认领到，0 = 已经被别的会话认领过。

    带条件的 UPDATE 在并发下只有一个事务能改到这一行；另一个会等到它提交后看到 0 行。
    """
    result = await db.execute(
        update(SignatureRequest)
        .where(
            SignatureRequest.id == record_id,
            SignatureRequest.status != SignatureStatus.SIGNED.value,
        )
        .values(status=SignatureStatus.SIGNED.value)
        .execution_options(synchronize_session=False)
    )
    return result.rowcount  # type: ignore[attr-defined,no-any-return]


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
