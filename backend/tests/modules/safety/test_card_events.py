"""卡片回调事件：两种回调格式的解析；回调收件箱的受理、幂等、重试与死信。"""

from __future__ import annotations

import asyncio
import json
import uuid
from dataclasses import replace
from datetime import datetime, timedelta
from typing import Any

import pytest

from app.core.time import APP_TZ
from app.modules.safety.feishu.ws_client import Accepted
from app.modules.safety.feishu.ws_client import CardCallbackEvent as Event
from app.modules.safety.service.card_events import (
    Clock,
    EventOutcome,
    accept_card_event,
    list_card_events,
    make_sink,
    process_card_event,
    retry_failed_events,
)
from app.modules.safety.service.transit_sync import SessionFactory

V2_CALLBACK: dict[str, Any] = {
    "schema": "2.0",
    "header": {
        "event_id": "evt-1",
        "event_type": "card.action.trigger",
        "token": "tok-header",
        "create_time": "1700000000000",
        "tenant_key": "tenant",
        "app_id": "cli_test",
    },
    "event": {
        "operator": {"tenant_key": "tenant", "user_id": "u_wang", "open_id": "ou_wang"},
        "action": {
            "tag": "button",
            "value": {"a": "schedule"},
            "name": "schedule",
            "form_value": {"training_date": "2026-12-10"},
        },
        "context": {"open_message_id": "om_1", "open_chat_id": ""},
        "token": "tok-event",
        "host": "open.feishu.cn",
    },
}


def pk(accepted: Accepted) -> uuid.UUID:
    """受理结果里的收件箱主键；重复到达没有主键，测试里不该走到。"""
    assert accepted.event_pk is not None
    return accepted.event_pk


def at(moment: datetime) -> Clock:
    """把时钟固定在某个时刻。"""
    return lambda: moment


# ── 解析 ──


def test_parse_v2_callback_reads_header_and_body() -> None:
    event = Event.parse(V2_CALLBACK)

    assert event is not None
    assert event.event_id == "evt-1"
    assert event.message_id == "om_1"
    assert event.operator_user_id == "u_wang"
    assert event.operator_open_id == "ou_wang"
    assert event.action_name == "schedule"
    assert event.action_value == {"a": "schedule"}
    assert event.form_value == {"training_date": "2026-12-10"}
    assert event.token == "tok-event"


def test_parse_v1_callback_without_header_takes_action_name_from_value() -> None:
    event = Event.parse(
        {
            "open_id": "ou_wang",
            "user_id": "u_wang",
            "open_message_id": "om_2",
            "token": "tok",
            "action": {"value": '{"a":"ack"}', "tag": "button"},
        }
    )

    assert event is not None
    assert event.event_id is None
    assert event.message_id == "om_2"
    assert event.operator_user_id == "u_wang"
    assert event.action_name == "ack"
    assert event.action_value == {"a": "ack"}
    assert event.form_value == {}


def test_parse_accepts_double_encoded_button_value() -> None:
    event = Event.parse(
        {
            "operator": {"open_id": "ou_wang"},
            "action": {"value": json.dumps(json.dumps({"a": "ack"}))},
            "context": {"open_message_id": "om_3"},
        }
    )

    assert event is not None
    assert event.action_name == "ack"
    assert event.action_value == {"a": "ack"}
    assert event.message_id == "om_3"


def test_parse_ignores_messages_that_are_not_card_callbacks() -> None:
    message_event: dict[str, Any] = {
        "schema": "2.0",
        "header": {"event_id": "evt-9", "event_type": "im.message.receive_v1"},
        "event": {"sender": {}, "message": {}},
    }

    assert Event.parse(message_event) is None
    assert Event.parse({"foo": "bar"}) is None


# ── 收件箱 ──


class RecordingProcessor:
    """记录收到的回调；可指定前 fail_times 次抛异常。"""

    def __init__(self, *, fail_times: int = 0, outcome: EventOutcome | None = None) -> None:
        self.fail_times = fail_times
        self.outcome = outcome or EventOutcome.done("已处理")
        self.seen: list[Event] = []

    async def __call__(self, sessions: SessionFactory, event: Event) -> EventOutcome:
        self.seen.append(event)
        if len(self.seen) <= self.fail_times:
            raise RuntimeError("模拟处理失败")
        return self.outcome


async def stored_events(sessions: SessionFactory) -> list[dict[str, Any]]:
    return [
        {
            "event_id": row.event_id,
            "status": row.status,
            "attempts": row.attempts,
            "result": row.result,
            "last_error": row.last_error,
        }
        for row in await list_card_events(sessions)
    ]


async def accept(sessions: SessionFactory) -> uuid.UUID:
    """把一条标准回调写进收件箱，返回它的主键。"""
    event = Event.parse(V2_CALLBACK)
    assert event is not None
    return pk(await accept_card_event(sessions, event))


async def test_accept_stores_the_event_once_and_processes_it_to_done(
    shared_session_factory: SessionFactory,
) -> None:
    sessions = shared_session_factory
    processor = RecordingProcessor()
    event = Event.parse(V2_CALLBACK)
    assert event is not None

    first = await accept_card_event(sessions, event)
    status = await process_card_event(sessions, pk(first), processor=processor)
    duplicate = await accept_card_event(sessions, event)

    assert first.duplicated is False
    assert duplicate.duplicated is True
    assert duplicate.event_pk is None
    assert status == "done"
    assert await stored_events(sessions) == [
        {
            "event_id": "evt-1",
            "status": "done",
            "attempts": 1,
            "result": "已处理",
            "last_error": None,
        }
    ]
    assert len(processor.seen) == 1


async def test_events_without_event_id_are_all_stored(shared_session_factory: SessionFactory) -> None:
    sessions = shared_session_factory
    event = Event.parse(
        {"open_id": "ou_wang", "open_message_id": "om_2", "action": {"value": {"a": "ack"}}}
    )
    assert event is not None

    await accept_card_event(sessions, event)
    await accept_card_event(sessions, event)

    assert len(await stored_events(sessions)) == 2


async def test_failed_processing_is_kept_and_retried_until_dead(
    shared_session_factory: SessionFactory,
) -> None:
    sessions = shared_session_factory
    processor = RecordingProcessor(fail_times=99)
    event_pk = await accept(sessions)

    start = datetime(2026, 12, 7, 10, 0, tzinfo=APP_TZ)
    assert (
        await process_card_event(sessions, event_pk, processor=processor, clock=at(start))
        == "failed"
    )

    # 退避：1 分钟、5 分钟、30 分钟、2 小时；到点各重试一次，第 5 次失败后成死信
    for minutes in (2, 10, 60, 240):
        later = at(start + timedelta(minutes=minutes))
        assert await retry_failed_events(sessions, processor=processor, limit=10, clock=later) == 1

    rows = await stored_events(sessions)
    assert rows[0]["status"] == "dead"
    assert rows[0]["attempts"] == 5
    assert "模拟处理失败" in (rows[0]["last_error"] or "")

    # 死信不再重试
    much_later = at(start + timedelta(days=30))
    assert await retry_failed_events(sessions, processor=processor, limit=10, clock=much_later) == 0
    assert len(processor.seen) == 5


async def test_retry_not_due_yet_is_left_alone(shared_session_factory: SessionFactory) -> None:
    sessions = shared_session_factory
    processor = RecordingProcessor(fail_times=1)
    event_pk = await accept(sessions)
    start = datetime(2026, 12, 7, 10, 0, tzinfo=APP_TZ)
    await process_card_event(sessions, event_pk, processor=processor, clock=at(start))

    # 刚失败：退避未到，不重试；到点后重试成功
    soon = at(start + timedelta(seconds=30))
    assert await retry_failed_events(sessions, processor=processor, clock=soon) == 0
    later = at(start + timedelta(minutes=5))
    assert await retry_failed_events(sessions, processor=processor, clock=later) == 1

    rows = await stored_events(sessions)
    assert rows[0]["status"] == "done"
    assert rows[0]["attempts"] == 2
    assert len(processor.seen) == 2


async def test_processing_a_finished_event_again_does_nothing(
    shared_session_factory: SessionFactory,
) -> None:
    sessions = shared_session_factory
    processor = RecordingProcessor()
    event_pk = await accept(sessions)
    await process_card_event(sessions, event_pk, processor=processor)

    assert await process_card_event(sessions, event_pk, processor=processor) == "done"
    assert len(processor.seen) == 1


async def test_rejected_outcome_is_recorded_as_rejected(
    shared_session_factory: SessionFactory,
) -> None:
    sessions = shared_session_factory
    processor = RecordingProcessor(outcome=EventOutcome.rejected("只有本人可以操作"))
    event_pk = await accept(sessions)

    assert await process_card_event(sessions, event_pk, processor=processor) == "rejected"

    rows = await stored_events(sessions)
    assert rows[0]["result"] == "只有本人可以操作"


async def test_event_stuck_in_processing_is_retried_once_its_lease_expires(
    shared_session_factory: SessionFactory,
) -> None:
    """进程在处理途中被杀：事件停在「处理中」。租约到期后由调度器重新处理，不丢。"""

    class Killed:
        async def __call__(self, sessions: SessionFactory, event: Event) -> EventOutcome:
            raise asyncio.CancelledError

    sessions = shared_session_factory
    start = datetime(2026, 12, 7, 10, 0, tzinfo=APP_TZ)
    event_pk = await accept(sessions)
    with pytest.raises(asyncio.CancelledError):
        await process_card_event(sessions, event_pk, processor=Killed(), clock=at(start))
    assert (await stored_events(sessions))[0]["status"] == "processing"

    # 租约没到：当作还在处理，不插手
    soon = at(start + timedelta(minutes=5))
    assert await retry_failed_events(sessions, processor=RecordingProcessor(), clock=soon) == 0

    # 租约到期（10 分钟）：重新处理，这次做完了
    expired = at(start + timedelta(minutes=11))
    assert await retry_failed_events(sessions, processor=RecordingProcessor(), clock=expired) == 1

    rows = await stored_events(sessions)
    assert rows[0]["status"] == "done"
    assert rows[0]["attempts"] == 2


# ── 长连接那头的收件箱入口 ──


def fresh_event(number: int) -> Event:
    """同一条回调换一个事件 id（收件箱按事件 id 去重）。"""
    event = Event.parse(V2_CALLBACK)
    assert event is not None
    return replace(event, event_id=f"evt-fresh-{number}")


async def event_status(sessions: SessionFactory, event_id: str) -> str:
    rows = await stored_events(sessions)
    return str(next(row for row in rows if row["event_id"] == event_id)["status"])


async def test_sink_triggers_the_follow_up_only_after_a_successful_click(
    shared_session_factory: SessionFactory,
) -> None:
    sessions = shared_session_factory
    follow_ups: list[int] = []

    def follow_up() -> None:
        follow_ups.append(1)

    done = make_sink(sessions, RecordingProcessor(), after=follow_up)
    await done(fresh_event(1))
    await done.wait_idle()

    assert follow_ups == [1]

    # 被拒绝的、处理失败的点击：不触发
    rejected = make_sink(
        sessions,
        RecordingProcessor(outcome=EventOutcome.rejected("只有本人可以操作")),
        after=follow_up,
    )
    await rejected(fresh_event(2))
    await rejected.wait_idle()
    failing = make_sink(sessions, RecordingProcessor(fail_times=99), after=follow_up)
    await failing(fresh_event(3))
    await failing.wait_idle()

    assert follow_ups == [1]
    assert [
        await event_status(sessions, f"evt-fresh-{number}") for number in (2, 3)
    ] == ["rejected", "failed"]


async def test_a_broken_follow_up_does_not_turn_the_click_into_a_failure(
    shared_session_factory: SessionFactory,
) -> None:
    sessions = shared_session_factory

    def broken_follow_up() -> None:
        raise RuntimeError("调度器起不来")

    sink = make_sink(sessions, RecordingProcessor(), after=broken_follow_up)
    await sink(fresh_event(4))
    await sink.wait_idle()

    assert await event_status(sessions, "evt-fresh-4") == "done"
