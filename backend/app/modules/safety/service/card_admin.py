"""安环科对卡片的运维：手动重发一张卡。

发不出去（失败、丢失、无法触达）的卡：清零重试次数、马上再试——还是同一行。
已经发出去的卡（收件人说没收到）：原样再发一张——新的一行，原来的投递记录不动。
还在排队的卡不用重发（调度会发）；已作废的卡不能重发（另有补发的那一张）。
"""

from __future__ import annotations

import uuid

from fastapi import status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppException, NotFoundException
from app.modules.safety import repository
from app.modules.safety.constants import (
    DELIVERY_FAILED,
    DELIVERY_LOST,
    DELIVERY_PENDING,
    DELIVERY_SENDING,
    DELIVERY_SENT,
    DELIVERY_SUPERSEDED,
    DELIVERY_UNREACHABLE,
    EXAM_PENDING_ANSWER,
    LEVEL_NAMES,
    SIGN_MISMATCHED,
    SIGN_PENDING_SIGN,
    STATUS_ARCHIVED,
    Level,
)
from app.modules.safety.models import CardDelivery
from app.modules.safety.schemas import ArchiveDetailOut
from app.modules.safety.service import archive_query, exam_flow, sign_flow
from app.modules.safety.service.change_log import (
    ENTITY_EXAM_SESSION,
    ENTITY_SIGN_RECORD,
    Operator,
    record_change,
)
from app.modules.safety.service.config import load_settings
from app.modules.safety.service.outbox import (
    enqueue_card,
    exam_invite_key,
    sign_card_key,
)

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
    siblings: list[CardDelivery] = (
        [
            card
            for card in await repository.list_card_deliveries(db, delivery.archive_id)
            if (card.card_type, card.level_code, card.audience)
            == (delivery.card_type, delivery.level_code, delivery.audience)
        ]
        # 与档案无关的卡（learn_task）没有「同档案兄弟卡」的概念，直接按原键重发
        if delivery.archive_id is not None
        else []
    )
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
    """重发一张卡；卡不属于这份档案（或档案、卡不存在）返回 None。已归档一律拒绝。"""
    archive = await repository.get_archive(db, archive_id)
    delivery = await repository.get_card_delivery(db, delivery_id)
    if archive is None or delivery is None or delivery.archive_id != archive_id:
        return None
    if archive.overall_status == STATUS_ARCHIVED:
        raise AppException(status.HTTP_400_BAD_REQUEST, "档案已归档，卡片不能再重发")
    if delivery.status == DELIVERY_SENT:
        await _send_another_copy(db, delivery)
    elif delivery.status in RETRY_IN_PLACE:
        _retry_in_place(delivery)
    else:
        raise AppException(status.HTTP_400_BAD_REQUEST, NOT_RESENDABLE[delivery.status])
    return await archive_query.get_archive_detail(db, archive_id)


async def resend_exam_invite(
    db: AsyncSession,
    archive_id: uuid.UUID,
    level_code: str,
    *,
    operator: Operator,
) -> ArchiveDetailOut | None:
    """重发该级当前待作答场次的考试邀请；档案不存在返回 None。

    同一场次的所有邀请卡（原卡＋历次重发）都还在排队/发送中时不重发——调度会自动发，
    再排一张收件人会收到两份。重发本身经变更记录留痕（操作人=平台用户）。已归档一律拒绝。
    """
    archive = await repository.get_archive(db, archive_id)
    if archive is None:
        return None
    if archive.overall_status == STATUS_ARCHIVED:
        raise AppException(status.HTTP_400_BAD_REQUEST, "档案已归档，考试邀请不能再重发")
    sessions = await repository.list_exam_sessions(db, archive_id, level_code=level_code)
    pending = [
        session
        for session in sessions
        if session.status == EXAM_PENDING_ANSWER and session.wjx_jid is None
    ]
    session = pending[-1] if pending else None
    if session is None:
        raise AppException(
            status.HTTP_400_BAD_REQUEST,
            f"「{LEVEL_NAMES[Level(level_code)]}」没有在等作答的考试邀请可重发",
        )
    prefix = exam_invite_key(archive_id, level_code, session.session_no)
    copies = [
        card
        for card in await repository.list_card_deliveries(db, archive_id)
        if card.dedupe_key == prefix or card.dedupe_key.startswith(prefix + ":resend")
    ]
    if any(card.status in (DELIVERY_PENDING, DELIVERY_SENDING) for card in copies):
        raise AppException(
            status.HTTP_400_BAD_REQUEST,
            "考试邀请卡还在排队，调度时会自动发出，不用重发",
        )
    edition = 1 + sum(1 for card in copies if ":resend" in card.dedupe_key)
    settings = await load_settings(db)
    await exam_flow.resend_exam_invite(
        db,
        archive=archive,
        session=session,
        settings=settings,
        edition=edition,
        remaining=exam_flow.retakes_remaining(settings, session.session_no),
    )
    await record_change(
        db,
        archive_id=archive_id,
        entity=ENTITY_EXAM_SESSION,
        entity_id=str(session.id),
        field_name="resend",
        old_value=None,
        new_value={"session_no": session.session_no, "edition": edition},
        operator=operator,
        reason="手动重发考试邀请",
    )
    return await archive_query.get_archive_detail(db, archive_id)


async def resend_sign_card(
    db: AsyncSession,
    archive_id: uuid.UUID,
    signature_id: uuid.UUID,
    *,
    operator: Operator,
) -> ArchiveDetailOut | None:
    """手动重发一个签字点的签字卡；档案不存在返回 None。

    同一签字点的卡还在排队/发送中时不重发（调度会自动发，重发会收到两份）；
    还没建行（卡上没有深链）、已取证、已作废的都不给重发；已归档一律拒绝。
    重发经变更记录留痕（操作人=平台用户）。
    """
    archive = await repository.get_archive(db, archive_id)
    if archive is None:
        return None
    if archive.overall_status == STATUS_ARCHIVED:
        raise AppException(status.HTTP_400_BAD_REQUEST, "档案已归档，签字卡不能再重发")
    record = await repository.get_sign_record_by_id(db, signature_id)
    if record is None or record.archive_id != archive_id:
        raise NotFoundException("签字记录", str(signature_id))
    if record.bitable_record_id is None:
        raise AppException(
            status.HTTP_400_BAD_REQUEST,
            "这个签字点还没建到签字表，等建行成功后再看（建行失败会发待补正卡）",
        )
    if record.status not in (SIGN_PENDING_SIGN, SIGN_MISMATCHED):
        raise AppException(
            status.HTTP_400_BAD_REQUEST,
            f"这个签字点当前是「{record.status}」，没有可重发的签字卡",
        )
    prefix = sign_card_key(archive_id, record.level_code, record.sign_role)
    copies = [
        card
        for card in await repository.list_card_deliveries(db, archive_id)
        if card.dedupe_key == prefix or card.dedupe_key.startswith(prefix + ":")
    ]
    if any(card.status in (DELIVERY_PENDING, DELIVERY_SENDING) for card in copies):
        raise AppException(
            status.HTTP_400_BAD_REQUEST,
            "签字卡还在排队，调度时会自动发出，不用重发",
        )
    if not await sign_flow.queue_sign_card(db, record.id):
        raise AppException(status.HTTP_400_BAD_GATEWAY, "重发失败：签字点还没授权成功")
    await record_change(
        db,
        archive_id=archive_id,
        entity=ENTITY_SIGN_RECORD,
        entity_id=str(record.id),
        field_name="card_edition",
        old_value=record.card_edition - 1,
        new_value=record.card_edition,
        operator=operator,
        reason="手动重发签字卡",
    )
    return await archive_query.get_archive_detail(db, archive_id)


async def sign_image(
    db: AsyncSession, archive_id: uuid.UUID, signature_id: uuid.UUID
) -> bytes:
    """读签名图原图字节；档案/记录不存在、不属于该档案、图缺失都按 NotFound 语义抛。"""
    from app.core import file_storage

    archive = await repository.get_archive(db, archive_id)
    if archive is None:
        raise NotFoundException("档案", str(archive_id))
    record = await repository.get_sign_record_by_id(db, signature_id)
    if record is None or record.archive_id != archive_id or not record.storage_key:
        raise NotFoundException("签字记录", str(signature_id))
    content = file_storage.read_object("safety", record.storage_key)
    if content is None:
        raise NotFoundException("签名图", record.storage_key)
    return content[0]
