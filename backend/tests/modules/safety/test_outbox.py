"""发卡出口表（service/outbox.py）：入队、去重键、建档即入队。

先入库再发送：状态机推进时只往出口表插一行；同一个去重键在表里只有一行。
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta
from unittest.mock import patch

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.time import APP_TZ
from app.modules.safety import repository
from app.modules.safety.constants import (
    AUDIENCE_COMPANY_TRAINER,
    AUDIENCE_EMPLOYEE,
    CARD_TASK,
    CARD_WELCOME,
    DELIVERY_PENDING,
)
from app.modules.safety.models import CardDelivery, TrainingArchive
from app.modules.safety.repository import (
    find_card_delivery_by_dedupe_key,
    list_card_deliveries,
)
from app.modules.safety.service.archive_scan import ArchiveScanner
from app.modules.safety.service.outbox import (
    QueuedCard,
    correction_key,
    enqueue_card,
    notice_key,
    queue_initial_cards,
    result_key,
    task_key,
    team_confirm_key,
    welcome_key,
)
from tests.modules.safety.conftest import (
    ArchiveFactory,
    SessionFactory,
    add_hr_employee,
    enable_auto_archive,
    unique_tag,
)


async def task_card(db: AsyncSession, archive: TrainingArchive, level: str = "company") -> QueuedCard:
    return await enqueue_card(
        db,
        archive_id=archive.id,
        card_type=CARD_TASK,
        audience=AUDIENCE_COMPANY_TRAINER,
        dedupe_key=task_key(archive.id, level),
        level_code=level,
    )


async def rows_of(sessions: SessionFactory, archive: TrainingArchive) -> list[CardDelivery]:
    async with sessions() as db:
        return await list_card_deliveries(db, archive.id)


async def test_enqueue_inserts_one_pending_row_without_resolving_the_recipient_yet(
    shared_session_factory: SessionFactory, archive_factory: ArchiveFactory
) -> None:
    archive = await archive_factory(tag=unique_tag(), suffix="O")
    async with shared_session_factory() as db:
        queued = await task_card(db, archive)
        await db.commit()

    assert queued.created is True
    rows = await rows_of(shared_session_factory, archive)
    assert [(row.card_type, row.audience, row.level_code) for row in rows] == [
        ("task", "company_trainer", "company")
    ]
    row = rows[0]
    assert row.id == queued.delivery_id
    assert row.dedupe_key == f"task:{archive.id}:company"
    # 待发；收件人发送时才按档案当下的账号解析
    assert (row.status, row.attempts, row.message_id) == (DELIVERY_PENDING, 0, None)
    assert row.recipient_feishu_user_id is None
    assert row.next_attempt_at is None


async def test_same_dedupe_key_returns_the_existing_row_without_a_second_one(
    shared_session_factory: SessionFactory, archive_factory: ArchiveFactory
) -> None:
    archive = await archive_factory(tag=unique_tag(), suffix="D")
    async with shared_session_factory() as db:
        first = await task_card(db, archive)
        again = await task_card(db, archive)
        await db.commit()

    assert again == QueuedCard(first.delivery_id, False)
    assert len(await rows_of(shared_session_factory, archive)) == 1


async def test_losing_a_race_on_the_unique_index_still_returns_the_existing_row(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: ArchiveFactory,
) -> None:
    """并发下两边同时入队：后提交的撞唯一索引，调用方的事务不能被搞坏。"""
    archive = await archive_factory(tag=unique_tag(), suffix="R")
    first = await task_card(db_session, archive)
    await db_session.commit()
    real = find_card_delivery_by_dedupe_key
    lookups: list[str] = []

    async def blind_then_real(db: AsyncSession, key: str) -> CardDelivery | None:
        # 第一次假装没查到（另一个事务还没提交），撞了索引再查就有了
        lookups.append(key)
        return None if len(lookups) == 1 else await real(db, key)

    with patch.object(repository, "find_card_delivery_by_dedupe_key", blind_then_real):
        raced = await task_card(db_session, archive)
    other = await enqueue_card(
        db_session,
        archive_id=archive.id,
        card_type=CARD_WELCOME,
        audience=AUDIENCE_EMPLOYEE,
        dedupe_key=welcome_key(archive.id),
    )
    await db_session.commit()

    assert raced == QueuedCard(first.delivery_id, False)
    assert other.created is True  # 撞过索引之后会话照常干活
    assert len(await rows_of(shared_session_factory, archive)) == 2


async def test_queue_initial_cards_enqueues_welcome_and_company_task(
    shared_session_factory: SessionFactory, archive_factory: ArchiveFactory
) -> None:
    archive = await archive_factory(tag=unique_tag(), suffix="I")
    async with shared_session_factory() as db:
        first = await queue_initial_cards(db, archive)
        again = await queue_initial_cards(db, archive)
        await db.commit()

    assert [card.created for card in first] == [True, True]
    assert [card.created for card in again] == [False, False]
    rows = await rows_of(shared_session_factory, archive)
    assert [(row.card_type, row.audience, row.level_code, row.dedupe_key) for row in rows] == [
        ("welcome", "employee", None, f"welcome:{archive.id}"),
        ("task", "company_trainer", "company", f"task:{archive.id}:company"),
    ]


async def test_building_an_archive_queues_its_first_two_cards(
    db_session: AsyncSession, shared_session_factory: SessionFactory
) -> None:
    dept = f"M2TEST-{unique_tag()}-一车间"
    number = await add_hr_employee(db_session, department=dept)
    await enable_auto_archive(db_session, gray_departments=[dept])

    stats = await ArchiveScanner(shared_session_factory).run()

    assert (stats.built, stats.failed) == (1, 0)
    async with shared_session_factory() as db:
        archive = (
            await db.execute(
                select(TrainingArchive).where(TrainingArchive.employee_number == number)
            )
        ).scalar_one()
        rows = await list_card_deliveries(db, archive.id)
    assert [(row.card_type, row.audience, row.level_code, row.status) for row in rows] == [
        ("welcome", "employee", None, DELIVERY_PENDING),
        ("task", "company_trainer", "company", DELIVERY_PENDING),
    ]


def test_dedupe_keys_are_distinct_per_card_and_short_enough() -> None:
    archive_id = uuid.uuid4()
    event_id = uuid.uuid4()
    keys = {
        welcome_key(archive_id),
        task_key(archive_id, "company"),
        task_key(archive_id, "department"),
        notice_key(archive_id, "company"),
        team_confirm_key(archive_id),
        correction_key(str(archive_id)),
        correction_key("dept:萃取车间"),
        result_key(event_id),
    }

    assert len(keys) == 8  # 各不相同的卡各有各的键
    assert max(map(len, keys)) <= 120  # 出口表 dedupe_key 列的长度


async def test_cards_queued_within_one_clock_tick_still_line_up_in_order(
    shared_session_factory: SessionFactory,
    archive_factory: ArchiveFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """应用时钟也有刻度（Windows 上约 1–15 毫秒）：同一事务里连着入队的两张卡会拿到相同的时间，
    先后不能落到随机主键上——同一会话里后入队的顺延 1 微秒。"""
    archive = await archive_factory(tag=unique_tag(), suffix="T")
    frozen = datetime(2026, 12, 7, 14, 0, tzinfo=APP_TZ)
    monkeypatch.setattr(repository, "now", lambda: frozen)
    async with shared_session_factory() as db:
        await queue_initial_cards(db, archive)
        await db.commit()

    rows = await rows_of(shared_session_factory, archive)
    assert [row.created_at for row in rows] == [
        frozen,
        frozen + timedelta(microseconds=1),
    ]
    assert [row.card_type for row in rows] == ["welcome", "task"]
