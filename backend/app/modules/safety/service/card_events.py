"""卡片回调的收件箱：先落库、再处理，处理失败可重试、不丢。

长连接收到卡片回调后只做一件事——把事件写进收件箱并提交，然后立刻应答；
真正的处理在之后异步进行。飞书的事件投递是「至少一次」，同一个事件可能重复
到达：带事件 id 的事件靠唯一索引去重；旧格式卡片回调没有事件 id，全量入库，
靠处理时的状态校验保证不重复推进。
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from datetime import datetime, timedelta

from sqlalchemy.exc import IntegrityError

from app.core.time import now
from app.modules.safety import repository
from app.modules.safety.constants import (
    EVENT_DEAD,
    EVENT_DONE,
    EVENT_FAILED,
    EVENT_PROCESSING,
    EVENT_REJECTED,
)
from app.modules.safety.feishu.ws_client import Accepted, CardCallbackEvent
from app.modules.safety.models import CardEventLog
from app.modules.safety.service.transit_sync import SessionFactory

logger = logging.getLogger(__name__)

#: 处理最多尝试几次；每次失败后的等待间隔
MAX_EVENT_ATTEMPTS = 5
EVENT_RETRY_BACKOFF: tuple[timedelta, ...] = (
    timedelta(minutes=1),
    timedelta(minutes=5),
    timedelta(minutes=30),
    timedelta(hours=2),
)
#: 处理结束后不再动的状态
EVENT_FINISHED: frozenset[str] = frozenset({EVENT_DONE, EVENT_REJECTED, EVENT_DEAD})
#: 「处理中」的租约：开始处理时记下到期时间；进程中途被杀的事件停在「处理中」，
#: 租约到期后由调度器重新处理（处理按状态幂等，重做安全），这样事件不会丢
PROCESSING_LEASE = timedelta(minutes=10)

Clock = Callable[[], datetime]


@dataclass(frozen=True, slots=True)
class EventOutcome:
    """一次处理的结果：done（已处理）或 rejected（已拒绝），附带给人的提示语。"""

    status: str
    result: str = ""

    @classmethod
    def done(cls, result: str = "") -> EventOutcome:
        return cls(EVENT_DONE, result)

    @classmethod
    def rejected(cls, result: str = "") -> EventOutcome:
        return cls(EVENT_REJECTED, result)


#: 处理一条已入库的回调；自己管事务，返回处理结果，出错就抛（收件箱负责重试）
EventProcessor = Callable[[SessionFactory, CardCallbackEvent], Awaitable[EventOutcome]]


def event_from_row(row: CardEventLog) -> CardCallbackEvent:
    """把收件箱行还原成事件（处理时用）：以原始载荷重新解析，取回表单值等字段。"""
    payload = dict(row.payload or {})
    parsed = CardCallbackEvent.parse(payload)
    if parsed is None:  # 载荷残缺：只带上入库时记下的关键字段
        return CardCallbackEvent(
            event_id=row.event_id,
            event_type=row.event_type,
            message_id=row.message_id,
            token=None,
            operator_user_id=row.operator_feishu_user_id,
            operator_open_id=None,
            action_name=row.action_name,
            action_value={},
            form_value={},
            payload=payload,
            event_pk=row.id,
        )
    return replace(parsed, event_pk=row.id)


async def accept_card_event(
    sessions: SessionFactory, event: CardCallbackEvent
) -> Accepted:
    """把一条卡片回调写进收件箱并提交；同一事件 id 重复到达返回 duplicated。"""
    try:
        async with sessions() as db:
            if event.event_id is not None:
                existing = await repository.find_card_event_by_event_id(db, event.event_id)
                if existing is not None:
                    return Accepted(None, True)
            row = await repository.add_card_event(
                db,
                event_id=event.event_id,
                event_type=event.event_type,
                message_id=event.message_id,
                action_name=event.action_name,
                operator_feishu_user_id=event.operator_user_id,
                payload=event.payload,
                received_at=now(),
            )
            pk = row.id
            await db.commit()
        return Accepted(pk, False)
    except IntegrityError:
        # 并发下同一事件同时到达：唯一索引兜底，后到的按重复处理
        logger.info("safety 卡片回调重复到达，已忽略：event_id=%s", event.event_id)
        return Accepted(None, True)


async def process_card_event(
    sessions: SessionFactory,
    event_pk: uuid.UUID,
    *,
    processor: EventProcessor,
    clock: Clock = now,
) -> str:
    """处理一条收件箱里的事件，返回处理后的状态。已经处理完的不再动。"""
    async with sessions() as db:
        row = await repository.get_card_event(db, event_pk, for_update=True)
        if row is None:
            logger.warning("safety 卡片回调处理：收件箱里找不到这条事件 %s", event_pk)
            return "missing"
        if row.status in EVENT_FINISHED:
            return row.status
        row.status = EVENT_PROCESSING
        row.attempts += 1
        attempts = row.attempts
        row.next_attempt_at = clock() + PROCESSING_LEASE
        event = event_from_row(row)
        await db.commit()

    try:
        outcome = await processor(sessions, event)
    except Exception as exc:  # noqa: BLE001 — 处理出错必须留在收件箱里等重试
        await _mark(
            sessions,
            event_pk,
            EVENT_FAILED,
            attempts,
            error=f"{type(exc).__name__}: {exc}",
            clock=clock,
        )
        logger.exception(
            "safety 卡片回调处理失败（第 %d 次）：message_id=%s", attempts, event.message_id
        )
        return EVENT_FAILED
    await _mark(
        sessions, event_pk, outcome.status, attempts, result=outcome.result, clock=clock
    )
    return outcome.status


async def retry_failed_events(
    sessions: SessionFactory,
    *,
    processor: EventProcessor,
    limit: int = 50,
    clock: Clock = now,
) -> int:
    """重试处理失败、退避已到的事件，返回本轮重试的条数。"""
    async with sessions() as db:
        due = await repository.list_card_events_for_retry(
            db, due_before=clock(), limit=limit
        )
    for row in due:
        await process_card_event(sessions, row.id, processor=processor, clock=clock)
    return len(due)


async def list_card_events(
    sessions: SessionFactory, *, archive_id: uuid.UUID | None = None
) -> list[CardEventLog]:
    async with sessions() as db:
        return await repository.list_card_events(db, archive_id=archive_id)


async def _mark(
    sessions: SessionFactory,
    event_pk: uuid.UUID,
    status: str,
    attempts: int,
    *,
    clock: Clock,
    result: str | None = None,
    error: str | None = None,
) -> None:
    """记下处理结果；处理失败的排好下一次重试时间，次数用尽成死信。"""
    async with sessions() as db:
        row = await repository.get_card_event(db, event_pk)
        if row is None:
            return
        row.status = status
        row.result = result
        row.last_error = error
        if status == EVENT_FAILED:
            row.processed_at = None
            if attempts >= MAX_EVENT_ATTEMPTS:
                row.status = EVENT_DEAD
                row.next_attempt_at = None
            else:
                row.next_attempt_at = clock() + EVENT_RETRY_BACKOFF[attempts - 1]
        else:
            row.next_attempt_at = None
            row.processed_at = clock()
        await db.commit()


class CardEventSinkHandle:
    """长连接那头的收件箱入口：受理事件，并安排异步处理。

    after 是处理成功之后要做的事（这里用来立刻触发一轮调度，让下一张卡马上发出）；
    被拒绝的点击不用调度。
    """

    def __init__(
        self,
        sessions: SessionFactory,
        processor: EventProcessor,
        *,
        after: Callable[[], None] | None = None,
    ) -> None:
        self._sessions = sessions
        self._processor = processor
        self._after = after
        self._tasks: set[asyncio.Task[None]] = set()

    async def __call__(self, event: CardCallbackEvent) -> Accepted:
        accepted = await accept_card_event(self._sessions, event)
        if accepted.duplicated or accepted.event_pk is None:
            return accepted
        task = asyncio.create_task(self._process(accepted.event_pk))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return accepted

    async def wait_idle(self) -> None:
        """等在途的处理全部结束（排错与优雅退出用）。"""
        if self._tasks:
            await asyncio.gather(*list(self._tasks), return_exceptions=True)

    async def _process(self, event_pk: uuid.UUID) -> None:
        try:
            status = await process_card_event(
                self._sessions, event_pk, processor=self._processor
            )
        except Exception:  # noqa: BLE001 — 重试由调度器负责，这里只保证不丢日志
            logger.exception("safety 卡片回调处理异常（收件箱 %s）", event_pk)
            return
        if status == EVENT_DONE and self._after is not None:
            try:
                self._after()
            except Exception:  # noqa: BLE001 — 触发出错不能算回调处理失败
                logger.exception("safety 卡片回调处理完之后触发调度出错")


def make_sink(
    sessions: SessionFactory,
    processor: EventProcessor,
    *,
    after: Callable[[], None] | None = None,
) -> CardEventSinkHandle:
    return CardEventSinkHandle(sessions, processor, after=after)
