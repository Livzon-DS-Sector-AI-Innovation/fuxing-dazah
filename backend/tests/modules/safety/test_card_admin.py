"""管理接口（任务卡 09）：档案详情里的卡片投递与授权状态；手动重发一张卡。

经 HTTP 接口测；真实库＋回滚事务。
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import datetime
from typing import Any

import pytest
from httpx import AsyncClient, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppException
from app.core.time import now
from app.main import app
from app.modules.safety import repository
from app.modules.safety.constants import (
    AUDIENCE_COMPANY_TRAINER,
    AUDIENCE_RESULT,
    CARD_RESULT,
    CARD_TASK,
    DELIVERY_FAILED,
    DELIVERY_LOST,
    DELIVERY_PENDING,
    DELIVERY_SENDING,
    DELIVERY_SENT,
    DELIVERY_SUPERSEDED,
    DELIVERY_UNREACHABLE,
    STATUS_ARCHIVED,
)
from app.modules.safety.models import CardDelivery, TrainingArchive
from app.modules.safety.repository import list_card_deliveries
from app.modules.safety.router import get_card_dispatcher
from app.modules.safety.service.card_admin import resend_exam_invite
from app.modules.safety.service.change_log import Operator
from tests.modules.safety.conftest import ArchiveFactory, make_test_user, unique_tag
from tests.modules.safety.test_base_access import KickRecorder

DETAIL_URL = "/api/v1/safety/archives/{archive_id}"
RESEND_URL = "/api/v1/safety/archives/{archive_id}/cards/{delivery_id}/resend"


async def card(
    db: AsyncSession,
    archive: TrainingArchive,
    *,
    status: str = DELIVERY_PENDING,
    card_type: str = CARD_TASK,
    audience: str = AUDIENCE_COMPANY_TRAINER,
    level_code: str | None = "company",
    **extra: Any,
) -> CardDelivery:
    """出口表里的一张卡，停在指定的发送状态上。"""
    row = await repository.add_card_delivery(
        db,
        archive_id=archive.id,
        card_type=card_type,
        audience=audience,
        dedupe_key=f"test:{unique_tag()}",
        level_code=level_code,
        payload=extra.pop("payload", None),
    )
    row.status = status
    for field, value in extra.items():
        setattr(row, field, value)
    await db.flush()
    return row


async def deliver(db: AsyncSession, archive: TrainingArchive) -> CardDelivery:
    """一张已经发出去的卡：安环科说收件人没收到，要再发一张。"""
    return await card(
        db,
        archive,
        status=DELIVERY_SENT,
        card_type=CARD_RESULT,
        audience=AUDIENCE_RESULT,
        level_code=None,
        recipient_feishu_user_id="u_worker",
        message_id="om_already_sent",
        sent_at=now(),
        payload={"lines": ["约课成功"]},
    )


def watching_dispatcher() -> KickRecorder:
    stub = KickRecorder()
    app.dependency_overrides[get_card_dispatcher] = lambda: stub
    return stub


async def resend(
    client: AsyncClient, archive_id: uuid.UUID, delivery_id: uuid.UUID
) -> Response:
    return await client.post(
        RESEND_URL.format(archive_id=archive_id, delivery_id=delivery_id)
    )


def listed(item: dict[str, Any]) -> dict[str, Any]:
    return {
        key: item[key]
        for key in (
            "id",
            "card_type",
            "level_code",
            "audience",
            "recipient_feishu_user_id",
            "status",
            "attempts",
            "error",
        )
    }


def state(
    row: CardDelivery,
) -> tuple[str, int, str | None, datetime | None, datetime | None]:
    return (row.status, row.attempts, row.error, row.next_attempt_at, row.claimed_at)


# ── 档案详情 ──


async def test_the_detail_lists_every_card_with_its_delivery_state(
    db_client: AsyncClient, db_session: AsyncSession, archive_factory: ArchiveFactory
) -> None:
    archive = await archive_factory(
        tag=unique_tag()[:6],
        suffix="01",
        extra={"access_attempts": 3, "access_error": "飞书接口调用失败"},
    )
    sent = await deliver(db_session, archive)
    stuck = await card(
        db_session,
        archive,
        status=DELIVERY_FAILED,
        attempts=9,
        error="飞书接口超时",
    )

    res = await db_client.get(DETAIL_URL.format(archive_id=archive.id))

    assert res.status_code == 200, res.text
    data = res.json()["data"]
    assert data["access"] == {
        "granted_to": None,
        "attempts": 3,
        "error": "飞书接口调用失败",
    }
    assert [listed(item) for item in data["cards"]] == [
        {
            "id": str(sent.id),
            "card_type": CARD_RESULT,
            "level_code": None,
            "audience": AUDIENCE_RESULT,
            "recipient_feishu_user_id": "u_worker",
            "status": DELIVERY_SENT,
            "attempts": 0,
            "error": None,
        },
        {
            "id": str(stuck.id),
            "card_type": CARD_TASK,
            "level_code": "company",
            "audience": AUDIENCE_COMPANY_TRAINER,
            "recipient_feishu_user_id": None,
            "status": DELIVERY_FAILED,
            "attempts": 9,
            "error": "飞书接口超时",
        },
    ]
    assert data["cards"][0]["sent_at"]  # 发出去的那张有发送时间
    assert data["cards"][1]["sent_at"] is None


# ── 重发 ──


@pytest.mark.parametrize(
    "status", [DELIVERY_FAILED, DELIVERY_LOST, DELIVERY_UNREACHABLE]
)
async def test_a_card_that_did_not_get_through_is_retried_on_the_same_row(
    db_client: AsyncClient,
    db_session: AsyncSession,
    archive_factory: ArchiveFactory,
    status: str,
) -> None:
    archive = await archive_factory(tag=unique_tag()[:6], suffix="01")
    stuck = await card(
        db_session,
        archive,
        status=status,
        attempts=9,
        error="飞书接口超时",
        next_attempt_at=now(),
        claimed_at=now(),
    )
    stub = watching_dispatcher()

    res = await resend(db_client, archive.id, stuck.id)

    assert res.status_code == 200, res.text
    assert res.json()["message"] == "已安排重发"
    assert stub.kicks == 1  # 不等定时任务，马上再试
    assert res.json()["data"]["cards"][0]["status"] == DELIVERY_PENDING
    [row] = await list_card_deliveries(db_session, archive.id)
    assert row.id == stuck.id
    assert state(row) == (DELIVERY_PENDING, 0, None, None, None)


async def test_a_sent_card_is_sent_again_as_a_new_row(
    db_client: AsyncClient, db_session: AsyncSession, archive_factory: ArchiveFactory
) -> None:
    archive = await archive_factory(tag=unique_tag()[:6], suffix="01")
    original = await deliver(db_session, archive)
    stub = watching_dispatcher()

    first = await resend(db_client, archive.id, original.id)
    again = await resend(db_client, archive.id, original.id)

    assert first.status_code == 200, first.text
    assert again.status_code == 200, again.text
    assert stub.kicks == 2
    rows = await list_card_deliveries(db_session, archive.id)
    assert [(row.dedupe_key, row.status) for row in rows] == [
        (original.dedupe_key, DELIVERY_SENT),  # 原来的投递记录不动
        (f"{original.dedupe_key}:resend:1", DELIVERY_PENDING),
        (f"{original.dedupe_key}:resend:2", DELIVERY_PENDING),
    ]
    for copy in rows[1:]:
        assert (copy.card_type, copy.level_code, copy.audience, copy.payload) == (
            CARD_RESULT,
            None,
            AUDIENCE_RESULT,
            {"lines": ["约课成功"]},
        )
    assert state(original)[:3] == (DELIVERY_SENT, 0, None)


@pytest.mark.parametrize(
    ("status", "message"),
    [
        (DELIVERY_PENDING, "这张卡还在排队，调度时会自动发出"),
        (DELIVERY_SENDING, "这张卡正在发送，请稍后再看"),
        (
            DELIVERY_SUPERSEDED,
            "这张卡已作废（培训师变更后另发了一张），请以补发的那张为准",
        ),
    ],
)
async def test_cards_that_need_no_resend_are_refused(
    db_client: AsyncClient,
    db_session: AsyncSession,
    archive_factory: ArchiveFactory,
    status: str,
    message: str,
) -> None:
    archive = await archive_factory(tag=unique_tag()[:6], suffix="01")
    row = await card(db_session, archive, status=status, claimed_at=now())
    stub = watching_dispatcher()

    res = await resend(db_client, archive.id, row.id)

    assert res.status_code == 400
    assert res.json()["message"] == message
    [same] = await list_card_deliveries(db_session, archive.id)
    assert (same.id, same.status) == (row.id, status)
    assert stub.kicks == 0


async def test_resends_are_refused_once_the_archive_is_archived(
    db_client: AsyncClient,
    db_session: AsyncSession,
    shared_session_factory: Any,
    archive_factory: ArchiveFactory,
) -> None:
    """已归档的档案：任务卡与考试邀请的重发一律拒绝（入档即固定）。"""
    archive = await archive_factory(tag=unique_tag()[:6], suffix="01")
    stuck = await card(db_session, archive, status=DELIVERY_FAILED, attempts=9, error="飞书接口超时")
    async with shared_session_factory() as db:
        stored = await repository.get_archive(db, archive.id)
        assert stored is not None
        stored.overall_status = STATUS_ARCHIVED
        await db.commit()
    stub = watching_dispatcher()

    res = await resend(db_client, archive.id, stuck.id)

    assert res.status_code == 400
    assert "已归档" in res.json()["message"]
    assert stub.kicks == 0
    [same] = await list_card_deliveries(db_session, archive.id)
    assert same.status == DELIVERY_FAILED  # 没被重置

    with pytest.raises(AppException) as exc_info:
        await resend_exam_invite(
            db_session, archive.id, "company", operator=Operator.from_user(make_test_user())
        )
    assert "已归档" in exc_info.value.message
    assert exc_info.value.status_code == 400


async def test_a_card_outside_this_archive_is_not_found(
    db_client: AsyncClient, db_session: AsyncSession, archive_factory: ArchiveFactory
) -> None:
    tag = unique_tag()[:6]
    mine = await archive_factory(tag=tag, suffix="01")
    other = await archive_factory(tag=tag, suffix="02")
    foreign = await card(db_session, other, status=DELIVERY_FAILED)
    stub = watching_dispatcher()

    for archive_id, delivery_id in (
        (mine.id, foreign.id),  # 别的档案的卡
        (mine.id, uuid.uuid4()),  # 卡不存在
        (uuid.uuid4(), foreign.id),  # 档案不存在
    ):
        res = await resend(db_client, archive_id, delivery_id)

        assert res.status_code == 404, (archive_id, delivery_id, res.text)

    untouched = await repository.get_card_delivery(db_session, foreign.id)
    assert untouched is not None and untouched.status == DELIVERY_FAILED
    assert stub.kicks == 0


async def test_the_resend_endpoint_requires_manage_permission(
    db_client: AsyncClient,
    archive_factory: ArchiveFactory,
    read_only_permissions: Iterator[None],
) -> None:
    archive = await archive_factory(tag=unique_tag()[:6], suffix="01")
    stub = watching_dispatcher()

    res = await resend(db_client, archive.id, uuid.uuid4())

    assert res.status_code == 403
    assert stub.kicks == 0
