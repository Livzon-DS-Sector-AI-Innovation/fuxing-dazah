"""长连接运行时的装配：模块凭证 → 客户端 → 收件箱；无凭证不起连接；状态、停止与收尾。"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import httpx
import pytest

from app.modules.safety.feishu.client import FeishuClient
from app.modules.safety.feishu.ws_client import CardCallbackEvent, SafetyWsClient
from app.modules.safety.service import card_actions, ws_runtime
from app.modules.safety.service.card_events import (
    CardEventSinkHandle,
    EventOutcome,
    EventProcessor,
    list_card_events,
)
from app.modules.safety.service.transit_sync import SessionFactory
from tests.modules.safety.fake_feishu import FakeFeishu
from tests.modules.safety.fake_ws import FakeWsNetwork, event_frame, wait_until
from tests.modules.safety.test_card_events import V2_CALLBACK


class ClientRecorder:
    """替下运行时里的客户端类：记下装配参数，返回一条走假网络的真客户端。"""

    def __init__(self) -> None:
        self.built: list[dict[str, Any]] = []
        self.sinks: list[CardEventSinkHandle] = []
        self.network = FakeWsNetwork()

    def __call__(self, **kwargs: Any) -> SafetyWsClient:
        self.built.append(kwargs)
        self.sinks.append(kwargs["sink"])
        return SafetyWsClient(**kwargs, network=self.network.connect, reconnect_delay=0.01)


class DoneProcessor:
    def __init__(self) -> None:
        self.seen: list[CardCallbackEvent] = []

    async def __call__(self, sessions: SessionFactory, event: CardCallbackEvent) -> EventOutcome:
        self.seen.append(event)
        return EventOutcome.done("已处理")


class ProcessorSlot:
    """装在运行时上的回调处理器；测试可随时换成别的。"""

    def __init__(self) -> None:
        self.inner: EventProcessor = DoneProcessor()

    @property
    def done(self) -> DoneProcessor:
        assert isinstance(self.inner, DoneProcessor)
        return self.inner

    async def __call__(self, sessions: SessionFactory, event: CardCallbackEvent) -> EventOutcome:
        return await self.inner(sessions, event)


@pytest.fixture
def clients(monkeypatch: pytest.MonkeyPatch) -> ClientRecorder:
    recorder = ClientRecorder()
    monkeypatch.setattr(ws_runtime, "SafetyWsClient", recorder)
    return recorder


class KickRecorder:
    """替下运行时里的调度器：记下回调处理完之后触发了多少轮。"""

    def __init__(self) -> None:
        self.kicks = 0

    def kick(self) -> None:
        self.kicks += 1


@pytest.fixture
def wired(
    monkeypatch: pytest.MonkeyPatch, shared_session_factory: SessionFactory
) -> tuple[ProcessorSlot, FakeFeishu, KickRecorder]:
    """凭证齐全、数据库与飞书都换成测试件；返回回调处理器槽位、假飞书和调度器替身。"""
    fake = FakeFeishu()
    slot = ProcessorSlot()
    kicker = KickRecorder()

    def _feishu(*, app_id: str, app_secret: str) -> FeishuClient:
        return FeishuClient(
            app_id=app_id, app_secret=app_secret, http=httpx.AsyncClient(transport=fake.transport())
        )

    monkeypatch.setattr(ws_runtime, "app_credentials", lambda: ("cli_test", "s"))
    monkeypatch.setattr(ws_runtime, "get_feishu_client", _feishu)
    monkeypatch.setattr(ws_runtime, "async_session_factory", shared_session_factory)
    monkeypatch.setattr(card_actions, "process_card_action", slot)
    monkeypatch.setattr(ws_runtime, "card_dispatcher", kicker)
    return slot, fake, kicker


async def test_without_credentials_the_loop_returns_and_never_builds_a_client(
    clients: ClientRecorder, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ws_runtime, "app_credentials", lambda: None)

    await asyncio.wait_for(ws_runtime.run_ws(), timeout=1)

    assert clients.built == []
    status = ws_runtime.ws_status()
    assert status["configured"] is False
    assert status["running"] is False
    assert status["connected"] is False


async def test_loop_builds_the_client_from_module_credentials_and_feeds_the_inbox(
    clients: ClientRecorder,
    wired: tuple[ProcessorSlot, FakeFeishu, KickRecorder],
    shared_session_factory: SessionFactory,
) -> None:
    slot, fake, kicker = wired
    task = asyncio.create_task(ws_runtime.run_ws())
    try:
        conn = await clients.network.wait_connection(0)
        # 地址用模块凭证去换
        request = fake.requests[0]
        assert (request.method, request.url.path) == ("POST", "/callback/ws/endpoint")
        assert json.loads(request.content) == {"AppID": "cli_test", "AppSecret": "s"}

        status = ws_runtime.ws_status()
        assert status["configured"] is True
        assert status["running"] is True
        assert status["connected"] is True
        assert status["last_event_at"] is None

        # 点按钮：回调进收件箱并被处理；处理完立刻触发一轮调度（下一张卡不用等定时任务）
        conn.push(event_frame(V2_CALLBACK))
        await wait_until(lambda: len(slot.done.seen) == 1)
        assert ws_runtime.ws_status()["last_event_at"] is not None
        await wait_until(lambda: kicker.kicks == 1)
    finally:
        await ws_runtime.stop_ws()
        await asyncio.wait_for(task, timeout=2)

    rows = await list_card_events(shared_session_factory)
    assert [row.status for row in rows] == ["done"]
    assert slot.done.seen[0].event_id == "evt-1"
    status = ws_runtime.ws_status()
    assert status["configured"] is True
    assert status["running"] is False
    assert status["connected"] is False


async def test_stop_lets_an_in_flight_click_finish(
    clients: ClientRecorder,
    wired: tuple[ProcessorSlot, FakeFeishu, KickRecorder],
    shared_session_factory: SessionFactory,
) -> None:
    slot, _fake, kicker = wired
    entered = asyncio.Event()
    release = asyncio.Event()

    class Slow:
        async def __call__(self, sessions: SessionFactory, event: CardCallbackEvent) -> EventOutcome:
            entered.set()
            await release.wait()
            return EventOutcome.done("做完了")

    slot.inner = Slow()
    task = asyncio.create_task(ws_runtime.run_ws())
    conn = await clients.network.wait_connection(0)
    conn.push(event_frame(V2_CALLBACK))
    await asyncio.wait_for(entered.wait(), timeout=2)

    # 停服：长连接断开，但这次点击的处理没被半路丢下
    await ws_runtime.stop_ws()
    await asyncio.sleep(0.05)
    assert not task.done()

    release.set()
    await asyncio.wait_for(task, timeout=2)

    rows = await list_card_events(shared_session_factory)
    assert [row.status for row in rows] == ["done"]
    assert kicker.kicks == 1  # 收尾里的这次处理也触发了调度


async def test_stop_before_the_loop_ever_ran_is_harmless() -> None:
    await ws_runtime.stop_ws()

    assert ws_runtime.ws_status()["running"] is False
