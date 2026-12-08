"""长连接客户端：收帧、应答、交给收件箱、分片合包、心跳、断线重连、停止。"""

from __future__ import annotations

import asyncio
import json
import uuid
from typing import Any

import httpx
import pytest
import websockets
from lark_oapi.ws.enum import FrameType

from app.modules.safety.feishu import ws_client
from app.modules.safety.feishu.client import FeishuClient
from app.modules.safety.feishu.ws_client import (
    Accepted,
    CardCallbackEvent,
    CardEventSink,
    SafetyWsClient,
)
from app.modules.safety.service.card_events import (
    EventOutcome,
    list_card_events,
    make_sink,
)
from app.modules.safety.service.transit_sync import SessionFactory
from tests.modules.safety.fake_feishu import FakeFeishu
from tests.modules.safety.fake_ws import (
    FakeWsNetwork,
    control_frame,
    data_frame,
    event_frame,
    service_id_of,
    wait_until,
)
from tests.modules.safety.test_card_events import V2_CALLBACK

LEGACY_CALLBACK: dict[str, Any] = {
    "open_id": "ou_wang",
    "user_id": "u_wang",
    "open_message_id": "om_2",
    "token": "tok",
    "action": {"value": '{"a":"ack"}', "tag": "button"},
}


class CardEventRecorder:
    """记录交给收件箱的回调；可模拟收件箱很慢或出错。"""

    def __init__(self, *, delay: float = 0.0, error: Exception | None = None) -> None:
        self.delay = delay
        self.error = error
        self.events: list[CardCallbackEvent] = []

    async def __call__(self, event: CardCallbackEvent) -> Accepted:
        await asyncio.sleep(self.delay)
        if self.error is not None:
            raise self.error
        self.events.append(event)
        return Accepted(uuid.uuid4(), False)


def make_env(
    *,
    sink: CardEventSink | None = None,
    fake: FakeFeishu | None = None,
    app_secret: str = "s",
    **client_options: Any,
) -> tuple[CardEventRecorder | None, FakeWsNetwork, SafetyWsClient, FakeFeishu]:
    fake = fake or FakeFeishu()
    feishu = FeishuClient(
        app_id="cli_test",
        app_secret=app_secret,
        http=httpx.AsyncClient(transport=fake.transport()),
    )
    network = FakeWsNetwork()
    recorder = None
    if sink is None:
        recorder = CardEventRecorder()
        sink = recorder
    client = SafetyWsClient(
        feishu=feishu,
        app_id="cli_test",
        app_secret=app_secret,
        sink=sink,
        network=network.connect,
        reconnect_delay=0.01,
        **client_options,
    )
    return recorder, network, client, fake


async def finish(client: SafetyWsClient, task: asyncio.Task[None]) -> None:
    await client.stop()
    await asyncio.wait_for(task, timeout=2)


# ── 连接与应答 ──


async def test_connects_to_the_endpoint_url_and_acks_card_callbacks() -> None:
    recorder, network, client, fake = make_env()
    task = asyncio.create_task(client.run())
    conn = await network.wait_connection(0)

    conn.push(event_frame(V2_CALLBACK))

    await wait_until(lambda: len(conn.acks()) == 1)
    assert conn.acks() == [{"code": 200}]
    assert recorder is not None and [e.event_id for e in recorder.events] == ["evt-1"]
    # 地址取自「取长连接地址」接口，连接带上接口给的 service_id
    assert network.urls == [fake.ws_url]
    request = fake.requests[0]
    assert (request.method, request.url.path) == ("POST", "/callback/ws/endpoint")
    assert json.loads(request.content) == {"AppID": "cli_test", "AppSecret": "s"}
    assert service_id_of(network.urls[0]) == 7

    await finish(client, task)
    assert task.done() and conn.closed_by_client


async def test_ack_echoes_the_frame_headers_with_a_cost_header() -> None:
    _recorder, network, client, _fake = make_env()
    task = asyncio.create_task(client.run())
    conn = await network.wait_connection(0)

    conn.push(event_frame(V2_CALLBACK, service=42))

    await wait_until(lambda: len(conn.acks()) == 1)
    ack = conn.frames(FrameType.DATA.value)[0]
    assert ack.service == 42
    assert [(h.key, h.value) for h in ack.headers if h.key == "type"] == [("type", "event")]
    assert any(h.key == "biz_rt" and h.value.isdigit() for h in ack.headers)

    await finish(client, task)


async def test_slow_sink_still_gets_acked_and_the_event_is_not_lost() -> None:
    recorder = CardEventRecorder(delay=0.3)
    _r, network, client, _fake = make_env(sink=recorder, ack_budget=0.05)
    task = asyncio.create_task(client.run())
    conn = await network.wait_connection(0)

    conn.push(event_frame(V2_CALLBACK))

    # 入库很慢：应答不等它，照常在预算内发出
    await wait_until(lambda: len(conn.acks()) == 1)
    assert conn.acks() == [{"code": 200}]
    assert recorder.events == []

    # 入库没有被取消：慢归慢，事件还是进来了
    await wait_until(lambda: len(recorder.events) == 1)

    await finish(client, task)


async def test_sink_error_is_acked_and_the_connection_survives() -> None:
    recorder = CardEventRecorder()
    recorder.error = RuntimeError("数据库连不上")
    _r, network, client, _fake = make_env(sink=recorder)
    task = asyncio.create_task(client.run())
    conn = await network.wait_connection(0)

    conn.push(event_frame(V2_CALLBACK))
    await wait_until(lambda: len(conn.acks()) == 1)
    assert conn.acks() == [{"code": 200}]

    # 收件库恢复后，同一条连接照常工作
    recorder.error = None
    conn.push(event_frame(V2_CALLBACK))
    await wait_until(lambda: len(recorder.events) == 1)

    await finish(client, task)


async def test_legacy_card_callback_without_header_is_parsed() -> None:
    recorder, network, client, _fake = make_env()
    task = asyncio.create_task(client.run())
    conn = await network.wait_connection(0)

    conn.push(data_frame(json.dumps(LEGACY_CALLBACK).encode(), kind="card"))

    await wait_until(lambda: len(conn.acks()) == 1)
    assert recorder is not None
    event = recorder.events[0]
    assert event.event_id is None
    assert event.message_id == "om_2"
    assert event.action_name == "ack"

    await finish(client, task)


async def test_segmented_event_is_dispatched_only_when_all_parts_arrive() -> None:
    recorder, network, client, _fake = make_env()
    task = asyncio.create_task(client.run())
    conn = await network.wait_connection(0)
    first, second = json.dumps(V2_CALLBACK).encode()[:40], json.dumps(V2_CALLBACK).encode()[40:]

    conn.push(data_frame(first, total=2, seq=0))
    await asyncio.sleep(0.05)
    assert conn.acks() == []

    conn.push(data_frame(second, total=2, seq=1))
    await wait_until(lambda: len(conn.acks()) == 1)

    assert recorder is not None and [e.event_id for e in recorder.events] == ["evt-1"]

    await finish(client, task)


async def test_other_event_types_are_acked_but_not_treated_as_card_callbacks() -> None:
    recorder, network, client, _fake = make_env()
    task = asyncio.create_task(client.run())
    conn = await network.wait_connection(0)

    conn.push(
        event_frame(
            {"schema": "2.0", "header": {"event_id": "e9", "event_type": "im.message.receive_v1"}, "event": {}}
        )
    )

    await wait_until(lambda: len(conn.acks()) == 1)
    assert conn.acks() == [{"code": 200}]
    assert recorder is not None and recorder.events == []

    await finish(client, task)


async def test_undecodable_frame_is_acked_and_does_not_break_the_connection() -> None:
    recorder, network, client, _fake = make_env()
    task = asyncio.create_task(client.run())
    conn = await network.wait_connection(0)

    conn.push(data_frame(b"\xff\xfe not json"))
    await wait_until(lambda: len(conn.acks()) == 1)

    conn.push(event_frame(V2_CALLBACK))
    await wait_until(lambda: recorder is not None and len(recorder.events) == 1)

    await finish(client, task)


# ── 心跳与重连 ──


async def test_ping_is_sent_on_the_server_interval_and_pong_is_recorded() -> None:
    fake = FakeFeishu(ws_ping_interval=0.02)
    _recorder, network, client, _fake2 = make_env(fake=fake)
    task = asyncio.create_task(client.run())
    conn = await network.wait_connection(0)

    await wait_until(lambda: len(conn.control_types()) >= 3)
    assert set(conn.control_types()) == {"ping"}
    assert client.status()["last_pong_at"] is None

    conn.push(control_frame("pong"))
    await wait_until(lambda: client.status()["last_pong_at"] is not None)

    await finish(client, task)


async def test_pong_can_re_time_the_heartbeat() -> None:
    """服务端可以在 PONG 里下发新的心跳间隔（与官方 SDK 行为一致）。"""
    fake = FakeFeishu(ws_ping_interval=0.02)
    _recorder, network, client, _f = make_env(fake=fake)
    task = asyncio.create_task(client.run())
    conn = await network.wait_connection(0)
    assert client.status()["ping_interval"] == 0.02

    conn.push(control_frame("pong", payload=b'{"PingInterval": 60}'))

    await wait_until(lambda: client.status()["ping_interval"] == 60.0)
    # 乱来的配置不采纳
    conn.push(control_frame("pong", payload=b'{"PingInterval": -1}'))
    assert client.status()["ping_interval"] == 60.0

    await finish(client, task)


# ── 生产连接器 ──


class _Scope:
    async def __aenter__(self) -> object:
        return object()

    async def __aexit__(self, *exc_info: object) -> None:
        return None


async def test_production_connector_goes_direct_and_uses_the_feishu_ping(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """websockets 15 默认会读环境里的代理：直连飞书；库自带的 ping 关掉，用飞书协议的 PING 帧。"""
    seen: dict[str, Any] = {}

    def _connect(url: str, **kwargs: Any) -> _Scope:
        seen.update(kwargs)
        return _Scope()

    monkeypatch.setattr(websockets, "connect", _connect)

    async with ws_client.connect("wss://example.feishu.cn/ws"):
        pass

    assert seen["proxy"] is None
    assert seen["ping_interval"] is None


async def test_silent_connection_is_reconnected_by_the_pong_watchdog() -> None:
    _recorder, network, client, _fake = make_env(recv_timeout=0.03, pong_watchdog=0.05)
    task = asyncio.create_task(client.run())
    await network.wait_connection(0)

    # 对端一直不发 PONG：看门狗判定连接僵死，主动断开重连
    await network.wait_connection(1, timeout=3)

    await finish(client, task)


async def test_peer_disconnect_is_reconnected_and_work_continues() -> None:
    recorder, network, client, _fake = make_env()
    task = asyncio.create_task(client.run())
    first = await network.wait_connection(0)
    assert client.status()["reconnects"] == 0

    first.drop()
    second = await network.wait_connection(1, timeout=3)
    second.push(event_frame(V2_CALLBACK))

    await wait_until(lambda: len(second.acks()) == 1)
    assert recorder is not None and len(recorder.events) == 1
    assert client.status()["reconnects"] == 1

    await finish(client, task)


async def test_endpoint_failures_are_retried_until_stopped() -> None:
    fake = FakeFeishu()
    fake.fail_next("ws_endpoint", 40001, times=2)
    _recorder, network, client, _f = make_env(fake=fake)
    task = asyncio.create_task(client.run())

    await network.wait_connection(0, timeout=3)

    assert fake.calls("ws_endpoint") == 3
    await finish(client, task)


async def test_endpoint_failure_never_exposes_the_app_secret(
    app_logs: pytest.LogCaptureFixture,
) -> None:
    """取长连接地址要把 AppSecret 放进请求体：失败时的日志里不能出现它。"""
    secret = "s3cr3t-ws-endpoint"
    fake = FakeFeishu()
    fake.fail_next("ws_endpoint", 10014, times=1)  # 10014＝app secret invalid
    _recorder, network, client, _f = make_env(fake=fake, app_secret=secret)
    task = asyncio.create_task(client.run())

    await network.wait_connection(0, timeout=3)

    assert "取长连接地址" in app_logs.text  # 正向对照：这条失败日志确实被捕获了
    assert secret not in app_logs.text

    await finish(client, task)


# ── 状态 ──


async def test_status_reports_running_connection_and_last_event_time() -> None:
    recorder, network, client, _fake = make_env()
    idle = client.status()
    assert idle["running"] is False and idle["connected"] is False

    task = asyncio.create_task(client.run())
    conn = await network.wait_connection(0)
    live = client.status()
    assert live["running"] is True and live["connected"] is True
    assert live["service_id"] == 7
    assert live["last_event_at"] is None

    conn.push(event_frame(V2_CALLBACK))
    await wait_until(lambda: recorder is not None and len(recorder.events) == 1)
    assert client.status()["last_event_at"] is not None

    await finish(client, task)
    assert client.status()["running"] is False


# ── 与收件箱联动 ──


class DoneProcessor:
    def __init__(self) -> None:
        self.seen: list[CardCallbackEvent] = []

    async def __call__(self, sessions: SessionFactory, event: CardCallbackEvent) -> EventOutcome:
        self.seen.append(event)
        return EventOutcome.done("已处理")


async def test_same_callback_delivered_twice_is_stored_and_processed_once(
    shared_session_factory: SessionFactory,
) -> None:
    sessions = shared_session_factory
    processor = DoneProcessor()
    sink = make_sink(sessions, processor)
    _recorder, network, client, _fake = make_env(sink=sink)
    task = asyncio.create_task(client.run())
    conn = await network.wait_connection(0)

    conn.push(event_frame(V2_CALLBACK))
    conn.push(event_frame(V2_CALLBACK))

    await wait_until(lambda: len(conn.acks()) == 2)
    await sink.wait_idle()
    rows = await list_card_events(sessions)

    assert len(rows) == 1
    assert rows[0].status == "done"
    assert len(processor.seen) == 1

    await finish(client, task)
