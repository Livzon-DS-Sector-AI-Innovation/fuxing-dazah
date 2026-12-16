"""event_handler 注册制分发测试。

验证平台层只做「注册 + 分发」，不再内含业务逻辑：
- 卡片回调按 action 分发，透传 payload 与 user_id
- bitable 事件广播给所有已注册 handler
- 未注册安全忽略，重复注册报错，单个 handler 异常不阻断其他
- 审批事件：WS 线程只排队就返回，主 loop 按到达顺序逐条处理，单条超时不堵队列
"""

import asyncio
import concurrent.futures
from collections.abc import AsyncIterator, Iterator
from typing import Any
from unittest.mock import AsyncMock

import pytest

from app.platform.integrations.feishu import event_handler


@pytest.fixture
def clean_card_handlers() -> Iterator[None]:
    """测试间隔离模块级注册表，避免注册泄漏到其他用例。"""
    snapshot = dict(event_handler._CARD_ACTION_HANDLERS)
    event_handler._CARD_ACTION_HANDLERS.clear()
    yield
    event_handler._CARD_ACTION_HANDLERS.clear()
    event_handler._CARD_ACTION_HANDLERS.update(snapshot)


@pytest.fixture
def clean_bitable_handlers() -> Iterator[None]:
    """测试间隔离 bitable 广播注册表。"""
    snapshot = list(event_handler._BITABLE_RECORD_HANDLERS)
    event_handler._BITABLE_RECORD_HANDLERS.clear()
    yield
    event_handler._BITABLE_RECORD_HANDLERS.clear()
    event_handler._BITABLE_RECORD_HANDLERS.extend(snapshot)


async def test_dispatch_calls_registered_handler(clean_card_handlers: Iterator[None]) -> None:
    """注册的 action 被分发，handler 收到原始 payload（附加 _form_value/_open_id）与 user_id。"""
    handler = AsyncMock()
    event_handler.register_card_action_handler("approve", handler)
    payload = {"action": "approve", "work_order_id": "wo-1"}

    await event_handler._handle_card_action_async(
        action_value=payload, user_id="user-1",
    )

    # 平台在 payload 上附加表单上下文（_form_value/_open_id），业务键原样保留
    handler.assert_awaited_once_with(
        {**payload, "_form_value": {}, "_open_id": ""}, "user-1",
    )


async def test_unregistered_action_is_ignored(clean_card_handlers: Iterator[None]) -> None:
    """未注册的 action 不抛异常、不调用任何 handler。"""
    await event_handler._handle_card_action_async(
        action_value={"action": "unknown-action"}, user_id="user-1",
    )


async def test_duplicate_registration_raises(clean_card_handlers: Iterator[None]) -> None:
    """同一 action 重复注册报错，防止静默覆盖已注册 handler。"""
    handler = AsyncMock()
    event_handler.register_card_action_handler("approve", handler)

    with pytest.raises(ValueError):
        event_handler.register_card_action_handler("approve", handler)


# ═══════════════════════════════════════════════════════════════
# bitable 事件 — 广播注册制
# ═══════════════════════════════════════════════════════════════


async def test_bitable_dispatch_calls_registered_handler(
    clean_bitable_handlers: Iterator[None],
) -> None:
    """注册的 bitable handler 收到 file_token/table_id/action_list。"""
    handler = AsyncMock()
    event_handler.register_bitable_record_handler(handler)
    action_list = [{"action": "record_added", "record_id": "rec-1"}]

    await event_handler._handle_bitable_record_changed_async(
        file_token="app1", table_id="tbl1", action_list=action_list,
    )

    handler.assert_awaited_once_with("app1", "tbl1", action_list)


async def test_bitable_dispatch_broadcasts_to_all_handlers(
    clean_bitable_handlers: Iterator[None],
) -> None:
    """bitable 事件广播给所有已注册 handler（多模块场景）。"""
    first = AsyncMock()
    second = AsyncMock()
    event_handler.register_bitable_record_handler(first)
    event_handler.register_bitable_record_handler(second)

    await event_handler._handle_bitable_record_changed_async(
        file_token="app1", table_id="tbl1", action_list=[],
    )

    first.assert_awaited_once()
    second.assert_awaited_once()


async def test_bitable_unregistered_is_ignored(clean_bitable_handlers: Iterator[None]) -> None:
    """无注册 handler 时事件被安全忽略。"""
    await event_handler._handle_bitable_record_changed_async(
        file_token="app1", table_id="tbl1", action_list=[],
    )


async def test_bitable_duplicate_registration_raises(
    clean_bitable_handlers: Iterator[None],
) -> None:
    """同一 handler 重复注册报错，防止事件被重复处理。"""
    handler = AsyncMock()
    event_handler.register_bitable_record_handler(handler)

    with pytest.raises(ValueError):
        event_handler.register_bitable_record_handler(handler)


async def test_bitable_handler_exception_does_not_block_others(
    clean_bitable_handlers: Iterator[None],
) -> None:
    """单个 handler 异常不影响其他 handler 收到事件。"""
    broken = AsyncMock(side_effect=RuntimeError("boom"))
    healthy = AsyncMock()
    event_handler.register_bitable_record_handler(broken)
    event_handler.register_bitable_record_handler(healthy)

    await event_handler._handle_bitable_record_changed_async(
        file_token="app1", table_id="tbl1", action_list=[],
    )

    healthy.assert_awaited_once()


# ═══════════════════════════════════════════════════════════════
# 审批事件 — 排队后立即返回，主 loop 按到达顺序逐条处理
# ═══════════════════════════════════════════════════════════════


@pytest.fixture
async def clean_approval_handlers() -> AsyncIterator[None]:
    """测试间隔离审批事件注册表与串行队列，并把主 loop 指向当前测试 loop。

    要在测试自己的事件循环里取 loop，所以写成异步夹具（同步夹具跑在循环外，取不到运行中的 loop）。
    """
    snapshot = list(event_handler._APPROVAL_EVENT_HANDLERS)
    loop_before = event_handler._main_loop
    event_handler._APPROVAL_EVENT_HANDLERS.clear()
    event_handler._approval_queue_tail = None
    event_handler.set_main_loop(asyncio.get_running_loop())
    yield
    event_handler._APPROVAL_EVENT_HANDLERS.clear()
    event_handler._APPROVAL_EVENT_HANDLERS.extend(snapshot)
    event_handler._approval_queue_tail = None
    event_handler._main_loop = loop_before


@pytest.fixture
def error_logs(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """收集 event_handler 记的 error 日志（已格式化的消息）。

    应用的日志配置里业务 logger 不向 root 传递（propagate=False），pytest 的 caplog 挂在 root 上收不到，
    所以直接换掉 logger.error 来收集。
    """
    messages: list[str] = []

    def record(message: str, *args: Any, **kwargs: Any) -> None:
        messages.append(message % args if args else message)

    monkeypatch.setattr(event_handler.logger, "error", record)
    return messages


async def _dispatch_from_ws_thread(payload: dict[str, Any], event_type: str) -> concurrent.futures.Future[None]:
    """模拟飞书 WS 线程同步调用事件入口：在工作线程里调 _dispatch_approval_event，返回本次处理的 future。

    排队本身不耗时，所以外层给 5 秒上限：入口要是又在等处理结果，这里会直接超时失败，而不是挂死。
    """
    job = await asyncio.wait_for(
        asyncio.to_thread(event_handler._dispatch_approval_event, payload, event_type),
        timeout=5,
    )
    assert job is not None
    return job


async def test_approval_dispatch_returns_before_handler_finishes(
    clean_approval_handlers: AsyncIterator[None],
) -> None:
    """WS 线程只排队就返回：handler 还卡着没处理完，事件入口已经返回，之后事件仍被处理完。"""
    release = asyncio.Event()
    seen: list[str] = []

    async def slow_handler(payload: dict[str, Any], event_type: str) -> None:
        seen.append(f"{payload['instance_code']}:{event_type}")
        await release.wait()

    event_handler.register_approval_event_handler(slow_handler)
    try:
        job = await _dispatch_from_ws_thread({"instance_code": "inst-1"}, "approval_instance")
        for _ in range(3):
            await asyncio.sleep(0)
        # 已经开始处理，但 WS 线程（这里的工作线程）没有被它卡住
        assert seen == ["inst-1:approval_instance"]
        assert not job.done()
    finally:
        release.set()
    await asyncio.wrap_future(job)
    assert job.exception() is None


async def test_approval_events_are_processed_one_at_a_time_in_arrival_order(
    clean_approval_handlers: AsyncIterator[None],
) -> None:
    """同一实例的两条事件先后到达时逐条处理：前一条没处理完，后一条不开始。"""
    gate = asyncio.Event()
    order: list[str] = []

    async def handler(payload: dict[str, Any], event_type: str) -> None:
        order.append(f"start {payload['instance_code']}")
        if payload["instance_code"] == "first":
            await gate.wait()
        order.append(f"end {payload['instance_code']}")

    event_handler.register_approval_event_handler(handler)
    first = await _dispatch_from_ws_thread({"instance_code": "first"}, "approval_instance")
    second = await _dispatch_from_ws_thread({"instance_code": "second"}, "approval_task")
    for _ in range(5):
        await asyncio.sleep(0)
    assert order == ["start first"]

    gate.set()
    await asyncio.wrap_future(first)
    await asyncio.wrap_future(second)
    assert order == ["start first", "end first", "start second", "end second"]


async def test_approval_handler_exception_does_not_block_later_events(
    clean_approval_handlers: AsyncIterator[None],
) -> None:
    """handler 抛异常只影响它自己：同一事件里的其它 handler 照常收到，后面的事件照常处理。"""
    broken = AsyncMock(side_effect=RuntimeError("boom"))
    healthy = AsyncMock()
    event_handler.register_approval_event_handler(broken)
    event_handler.register_approval_event_handler(healthy)

    first = await _dispatch_from_ws_thread({"instance_code": "inst-1"}, "approval_instance")
    second = await _dispatch_from_ws_thread({"instance_code": "inst-2"}, "approval_task")
    await asyncio.wrap_future(first)
    await asyncio.wrap_future(second)

    # 两条事件都广播给了两个 handler：坏的那个每次都抛，好的那个两次都收到
    assert broken.await_count == 2 and healthy.await_count == 2
    assert first.exception() is None and second.exception() is None


async def test_approval_stuck_handler_times_out_and_queue_continues(
    clean_approval_handlers: AsyncIterator[None],
    error_logs: list[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """一条事件的处理超过时限后被取消并记错误日志，排在后面的审批事件不会被它一直堵住。"""
    monkeypatch.setattr(event_handler, "_APPROVAL_EVENT_TIMEOUT_SECONDS", 0.05)
    never = asyncio.Event()

    async def handler_stuck_on_one_instance(payload: dict[str, Any], event_type: str) -> None:
        if payload["instance_code"] == "stuck":
            await never.wait()

    healthy = AsyncMock()
    event_handler.register_approval_event_handler(handler_stuck_on_one_instance)
    event_handler.register_approval_event_handler(healthy)

    first = await _dispatch_from_ws_thread({"instance_code": "stuck"}, "approval_instance")
    second = await _dispatch_from_ws_thread({"instance_code": "next"}, "approval_task")
    await asyncio.wrap_future(first)
    await asyncio.wrap_future(second)

    # 第一条在第一个 handler 上就被取消，没走到第二个 handler；第二条完整处理
    healthy.assert_awaited_once_with({"instance_code": "next"}, "approval_task")
    assert first.exception() is None and second.exception() is None
    assert sum("审批事件处理超时" in message for message in error_logs) == 1


async def test_approval_unexpected_failure_is_logged(
    clean_approval_handlers: AsyncIterator[None],
    error_logs: list[str],
) -> None:
    """处理协程里没被接住的异常由完成回调记日志：不再等结果的写法下，这是唯一能看到它的地方。"""
    failed: concurrent.futures.Future[None] = concurrent.futures.Future()
    failed.set_exception(RuntimeError("boom"))

    event_handler._log_approval_event_failure(failed)

    assert any("审批事件处理异常" in message and "boom" in message for message in error_logs)


async def test_approval_dispatch_without_main_loop_is_dropped(
    clean_approval_handlers: AsyncIterator[None],
) -> None:
    """主 event loop 未设置时事件排不进队列：返回 None、不调用 handler、不抛异常（WS 线程不能因一条事件崩掉）。"""
    event_handler._main_loop = None
    handler = AsyncMock()
    event_handler.register_approval_event_handler(handler)

    assert event_handler._dispatch_approval_event({"instance_code": "inst-1"}, "approval_instance") is None
    handler.assert_not_awaited()
