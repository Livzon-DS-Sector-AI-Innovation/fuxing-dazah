"""安环科对卡片的运维：手动重发一张卡。

发不出去（失败、丢失、无法触达）的卡：清零重试次数、马上再试——还是同一行。
已经发出去的卡（收件人说没收到）：原样再发一张——新的一行，原来的投递记录不动。
还在排队的卡不用重发（调度会发）；已作废的卡不能重发（另有补发的那一张）。
"""

from __future__ import annotations

import uuid

from fastapi import status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppException
from app.modules.safety import repository
from app.modules.safety.constants import (
    DELIVERY_FAILED,
    DELIVERY_LOST,
    DELIVERY_PENDING,
    DELIVERY_SENDING,
    DELIVERY_SENT,
    DELIVERY_SUPERSEDED,
    DELIVERY_UNREACHABLE,
)
from app.modules.safety.models import CardDelivery
from app.modules.safety.schemas import ArchiveDetailOut
from app.modules.safety.service import archive_query
from app.modules.safety.service.outbox import enqueue_card

#: 发不出去的卡：清零后原行再试
RETRY_IN_PLACE: frozenset[str] = frozenset(
    {DELIVERY_FAILED, DELIVERY_LOST, DELIVERY_UNREACHABLE}
)

#: 这些状态下的卡不用（或不能）重发
NOT_RESENDABLE: dict[str, str] = {
    DELIVERY_PENDING: "这张卡还在排队，调度时会自动发出",
    DELIVERY_SENDING: "这张卡正在发送，请稍后再看",
    DELIVERY_SUPERSEDED: "这张卡已作废（培训师变更后另发了一张），请以补发的那张为准",
}


def _retry_in_place(delivery: CardDelivery) -> None:
    """发不出去的卡：清零重试次数和出错信息，下一轮调度马上再试。"""
    delivery.status = DELIVERY_PENDING
    delivery.attempts = 0
    delivery.error = None
    delivery.next_attempt_at = None
    delivery.claimed_at = None


async def _send_another_copy(db: AsyncSession, delivery: CardDelivery) -> None:
    """已经发出去的卡：原样再发一张；重发过几次就跟在去重键后面，各发各的。"""
    siblings = [
        card
        for card in await repository.list_card_deliveries(db, delivery.archive_id)
        if (card.card_type, card.level_code, card.audience)
        == (delivery.card_type, delivery.level_code, delivery.audience)
    ]
    await enqueue_card(
        db,
        archive_id=delivery.archive_id,
        card_type=delivery.card_type,
        audience=delivery.audience,
        dedupe_key=f"{delivery.dedupe_key}:resend:{len(siblings)}",
        level_code=delivery.level_code,
        payload=dict(delivery.payload) if delivery.payload else None,
    )


async def resend_card(
    db: AsyncSession, archive_id: uuid.UUID, delivery_id: uuid.UUID
) -> ArchiveDetailOut | None:
    """重发一张卡；卡不属于这份档案（或档案、卡不存在）返回 None。"""
    archive = await repository.get_archive(db, archive_id)
    delivery = await repository.get_card_delivery(db, delivery_id)
    if archive is None or delivery is None or delivery.archive_id != archive_id:
        return None
    if delivery.status == DELIVERY_SENT:
        await _send_another_copy(db, delivery)
    elif delivery.status in RETRY_IN_PLACE:
        _retry_in_place(delivery)
    else:
        raise AppException(status.HTTP_400_BAD_REQUEST, NOT_RESENDABLE[delivery.status])
    return await archive_query.get_archive_detail(db, archive_id)
