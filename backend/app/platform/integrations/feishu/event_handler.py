"""飞书事件处理器 — 全局飞书应用。

事件处理器在 WebSocket 线程中同步调用，
通过 asyncio.run_coroutine_threadsafe 桥接到主 async event loop。
审批事件只排队、不在 WS 线程里等处理结果（主 loop 按到达顺序逐条处理）。

事件到业务模块的分发全部采用注册制：
- 卡片按钮回调按 action 查表分发（register_card_action_handler）
- 多维表格事件广播给所有已注册 handler（register_bitable_record_handler），
  各 handler 内部自行过滤归属
- 审批事件广播给所有已注册 handler（register_approval_event_handler），
  各 handler 内部自行过滤归属
平台层不内含任何业务逻辑。
"""

import asyncio
import concurrent.futures
import logging
from collections.abc import Awaitable, Callable
from typing import Any

import lark_oapi as lark
from lark_oapi.api.drive.v1 import P2DriveFileBitableRecordChangedV1
from lark_oapi.api.im.v1 import P2ImMessageReceiveV1
from lark_oapi.event.callback.model.p2_card_action_trigger import (
    P2CardActionTrigger,
    P2CardActionTriggerResponse,
)
from lark_oapi.event.custom import CustomizedEvent

logger = logging.getLogger(__name__)

_main_loop: asyncio.AbstractEventLoop | None = None

CardActionHandler = Callable[[dict[str, Any], str], Awaitable[dict[str, Any] | None]]
BitableRecordHandler = Callable[
    [str, str, list[dict[str, Any]]], Awaitable[None],
]
# 审批事件（approval_instance 实例状态变更 / approval_task 任务状态变更）：
# 广播给所有注册 handler，各 handler 内部按 approval_code 自行过滤。
ApprovalEventHandler = Callable[[dict[str, Any], str], Awaitable[None]]


def set_main_loop(loop: asyncio.AbstractEventLoop) -> None:
    """设置主 event loop 引用，供异步桥接使用。"""
    global _main_loop
    _main_loop = loop


def build_event_handler() -> lark.EventDispatcherHandler:
    """构建飞书事件处理器，注册所有事件监听。"""
    return (
        lark.EventDispatcherHandler.builder("", "")
        .register_p2_im_message_receive_v1(_on_message_receive)
        .register_p2_card_action_trigger(_on_card_action)  # pyright: ignore[reportArgumentType]
        .register_p2_drive_file_bitable_record_changed_v1(_on_bitable_record_changed)
        .register_p2_customized_event("approval_instance", _on_approval_instance)
        .register_p2_customized_event("approval_task", _on_approval_task)
        .build()
    )


def _on_message_receive(data: P2ImMessageReceiveV1) -> None:
    """消息接收事件处理（同步入口，在 WS 线程中调用）。"""
    event = data.event
    if not event or not event.message:
        return

    message = event.message
    sender = event.sender
    msg_type = message.message_type or ""
    message_id = message.message_id or ""
    chat_type = message.chat_type or ""
    sender_id = ""

    if sender and sender.sender_id:
        sender_id = sender.sender_id.open_id or ""

    logger.info(
        "全局飞书收到消息: type=%s, sender=%s, chat_type=%s, message_id=%s",
        msg_type, sender_id, chat_type, message_id,
    )

    if _main_loop is None:
        logger.error("主 event loop 未设置，无法处理消息")
        return

    future = asyncio.run_coroutine_threadsafe(
        _handle_message_async(
            msg_type=msg_type,
            message_id=message_id,
            content=message.content or "{}",
        ),
        _main_loop,
    )
    try:
        future.result(timeout=120)
    except Exception:
        logger.exception("异步处理消息超时或异常")


async def _handle_message_async(
    *,
    msg_type: str,
    message_id: str,
    content: str,
) -> None:
    """异步处理消息（在主 event loop 中运行）。"""
    if _main_loop is None:
        set_main_loop(asyncio.get_running_loop())

    # 消息去重
    from app.core.redis import redis_client

    dedup_key = f"feishu:msg:{message_id}"
    is_new = await redis_client.set(dedup_key, "1", ex=120, nx=True)
    if not is_new:
        logger.info("重复消息已忽略: message_id=%s", message_id)
        return

    logger.info("全局飞书消息已记录: type=%s, message_id=%s", msg_type, message_id)


# ═══════════════════════════════════════════════════════════════
# 卡片按钮回调 — 注册制分发
# ═══════════════════════════════════════════════════════════════

_CARD_ACTION_HANDLERS: dict[str, CardActionHandler] = {}


def register_card_action_handler(
    action: str, handler: CardActionHandler,
) -> None:
    """业务模块注册卡片 action 的处理器。

    应用启动时调用（见 main.py 接线），飞书卡片按钮点击后
    按 payload["action"] 查表分发。重复注册视为配置错误。
    """
    if action in _CARD_ACTION_HANDLERS:
        raise ValueError(f"Card action '{action}' is already registered")
    _CARD_ACTION_HANDLERS[action] = handler


def _on_card_action(data: P2CardActionTrigger) -> P2CardActionTriggerResponse | None:
    """卡片按钮/表单提交事件（同步入口，在 WS 线程中调用）。

    handler 返回 dict（如 {"toast": ...} / {"card": {...}}）时构造
    P2CardActionTriggerResponse 回传飞书（toast 提示 / 卡片原地更新）。
    """
    event = data.event
    if not event:
        return None

    # 新版 SDK: action.value / action.form_value 已经是 dict，无需手动解析 JSON
    action_value = (event.action.value if event.action else {}) or {}
    form_value = (event.action.form_value if event.action else {}) or {}
    user_id = ""
    open_id = ""
    if event.operator:
        user_id = event.operator.user_id or ""
        open_id = event.operator.open_id or ""

    # 日志只打 action 名，不打 value/form_value（业务表单可能含身份证号等敏感值）
    logger.info(
        "卡片按钮点击: user_id=%s, open_id=%s, action=%s, form_keys=%s",
        user_id, open_id, action_value.get("action"), list(form_value.keys()),
    )

    if _main_loop is None:
        logger.error("主 event loop 未设置，无法处理卡片回调")
        return None

    future = asyncio.run_coroutine_threadsafe(
        _handle_card_action_async(
            action_value=action_value, user_id=user_id,
            form_value=form_value, open_id=open_id,
        ),
        _main_loop,
    )
    try:
        result = future.result(timeout=30)
    except Exception:
        logger.exception("异步处理卡片回调超时或异常")
        return None
    if isinstance(result, dict) and result:
        return P2CardActionTriggerResponse(result)
    return None


async def _handle_card_action_async(
    *,
    action_value: dict[str, Any],
    user_id: str,
    form_value: dict[str, Any] | None = None,
    open_id: str = "",
) -> dict[str, Any] | None:
    """按注册表分发卡片按钮点击给业务模块。

    payload 附加 _form_value（表单容器提交值）与 _open_id（提交人 open_id），
    需要 Table 单元格回调识别提交人身份的业务方从 payload 取用；
    纯按钮场景（如 equipment）不受影响。
    """
    if _main_loop is None:
        set_main_loop(asyncio.get_running_loop())

    # 新版 SDK 已预解析 action value 为 dict
    payload = dict(action_value or {})
    action = payload.get("action")
    if not action:
        logger.error("卡片回调缺少 action: %s", action_value)
        return None

    handler = _CARD_ACTION_HANDLERS.get(action)
    if handler is None:
        logger.error("未注册的卡片 action: %s", action)
        return None

    payload["_form_value"] = form_value or {}
    payload["_open_id"] = open_id
    result = await handler(payload, user_id)
    return result if isinstance(result, dict) else None


# ═══════════════════════════════════════════════════════════════
# 多维表格记录变更 — 广播注册制
# ═══════════════════════════════════════════════════════════════

_BITABLE_RECORD_HANDLERS: list[BitableRecordHandler] = []


def register_bitable_record_handler(handler: BitableRecordHandler) -> None:
    """业务模块注册多维表格事件处理器。

    每个事件广播给所有已注册 handler（多模块共享全局订阅），
    各 handler 按 file_token/table_id 自行过滤归属。
    应用启动时调用（见 main.py 接线），重复注册视为配置错误。
    """
    if handler in _BITABLE_RECORD_HANDLERS:
        raise ValueError("Bitable record handler is already registered")
    _BITABLE_RECORD_HANDLERS.append(handler)


def _on_bitable_record_changed(data: P2DriveFileBitableRecordChangedV1) -> None:
    """多维表格记录变更事件（同步入口，在 WS 线程中调用）。"""
    event = data.event
    if not event:
        return

    action_list = [
        {
            "action": a.action,
            "record_id": a.record_id,
            "after_value": {f.field_id: f.field_value for f in a.after_value or []},
            "before_value": {f.field_id: f.field_value for f in a.before_value or []},
        }
        for a in (event.action_list or [])
    ]
    if not action_list:
        return

    logger.info(
        "多维表格事件: file_token=%s table_id=%s actions=%d",
        event.file_token, event.table_id, len(action_list),
    )

    if _main_loop is None:
        logger.error("主 event loop 未设置，无法处理多维表格事件")
        return

    future = asyncio.run_coroutine_threadsafe(
        _handle_bitable_record_changed_async(
            file_token=event.file_token or "",
            table_id=event.table_id or "",
            action_list=action_list,
        ),
        _main_loop,
    )
    try:
        future.result(timeout=120)
    except Exception:
        logger.exception("异步处理多维表格事件超时或异常")


async def _handle_bitable_record_changed_async(
    *,
    file_token: str,
    table_id: str,
    action_list: list[dict[str, Any]],
) -> None:
    """多维表格事件异步处理（在主 event loop 中运行，广播给已注册 handler）。"""
    if _main_loop is None:
        set_main_loop(asyncio.get_running_loop())

    if not _BITABLE_RECORD_HANDLERS:
        logger.warning("多维表格事件未注册处理器: file_token=%s", file_token)
        return

    for handler in _BITABLE_RECORD_HANDLERS:
        try:
            await handler(file_token, table_id, action_list)
        except Exception:
            logger.exception(
                "多维表格事件处理器异常: file_token=%s", file_token,
            )


# ═══════════════════════════════════════════════════════════════
# 审批事件（approval_instance / approval_task）— 广播注册制
# ═══════════════════════════════════════════════════════════════

_APPROVAL_EVENT_HANDLERS: list[ApprovalEventHandler] = []
# 审批事件串行队列的队尾（上一条事件的处理）。WS 线程只把新事件接在队尾就返回、不等处理结果；
# 主 loop 按到达顺序逐条处理，同一时刻只有一个审批事件在跑——同一实例的 instance / task 事件
# 会同时到达，业务 handler 里「查不到就建」这类写法靠的是这个串行前提。
_approval_queue_tail: concurrent.futures.Future[None] | None = None
# 单条事件的处理时限：超时即取消这一条，后面的审批事件继续，免得一个卡死的 handler 把队列堵死
_APPROVAL_EVENT_TIMEOUT_SECONDS = 120.0


def register_approval_event_handler(handler: ApprovalEventHandler) -> None:
    """业务模块注册审批事件处理器。

    每个审批事件广播给所有已注册 handler（多模块共享全局订阅），
    各 handler 按 payload["approval_code"] 自行过滤归属。
    应用启动时调用（见 main.py 接线），重复注册视为配置错误。
    """
    if handler in _APPROVAL_EVENT_HANDLERS:
        raise ValueError("Approval event handler is already registered")
    _APPROVAL_EVENT_HANDLERS.append(handler)


def _on_approval_instance(data: CustomizedEvent) -> None:
    """审批实例状态变更事件（同步入口，在 WS 线程中调用）。"""
    event = getattr(data, "event", None)
    if not isinstance(event, dict):
        logger.warning("approval_instance 事件载荷为空")
        return
    _dispatch_approval_event(event, "approval_instance")


def _on_approval_task(data: CustomizedEvent) -> None:
    """审批任务状态变更事件（同步入口，在 WS 线程中调用）。"""
    event = getattr(data, "event", None)
    if not isinstance(event, dict):
        logger.warning("approval_task 事件载荷为空")
        return
    _dispatch_approval_event(event, "approval_task")


def _dispatch_approval_event(
    payload: dict[str, Any], event_type: str,
) -> concurrent.futures.Future[None] | None:
    """把审批事件排进主 loop 的串行队列后立即返回，不在 WS 线程里等处理结果。

    返回本次处理的 future（主 loop 未设置时排不进队列，返回 None）。
    在这里等结果会拖住 WS 线程：慢 handler 跑完之前，所有飞书事件（消息、卡片回调、
    多维表格）都收不了，卡片回调还会因为回不了响应而超时。
    """
    global _approval_queue_tail

    instance_code = payload.get("instance_code") or ""
    approval_code = payload.get("approval_code") or ""
    logger.info(
        "审批事件: type=%s approval_code=%s instance=%s status=%s",
        event_type, approval_code, instance_code, payload.get("status"),
    )
    if _main_loop is None:
        logger.error("主 event loop 未设置，无法处理审批事件")
        return None
    job: concurrent.futures.Future[None] = asyncio.run_coroutine_threadsafe(
        _process_approval_event(_approval_queue_tail, payload, event_type),
        _main_loop,
    )
    _approval_queue_tail = job
    job.add_done_callback(_log_approval_event_failure)
    return job


async def _process_approval_event(
    previous: concurrent.futures.Future[None] | None,
    payload: dict[str, Any],
    event_type: str,
) -> None:
    """处理一条审批事件：等上一条结束（它失败、超时或被取消都不影响本条），再广播给 handler。"""
    if previous is not None and not previous.done():
        await _settle(previous)
    try:
        await asyncio.wait_for(
            _handle_approval_event_async(payload, event_type),
            timeout=_APPROVAL_EVENT_TIMEOUT_SECONDS,
        )
    except TimeoutError:
        logger.error(
            "审批事件处理超时（%.0f 秒，已取消，后面的审批事件继续处理）: type=%s instance=%s",
            _APPROVAL_EVENT_TIMEOUT_SECONDS, event_type, payload.get("instance_code"),
        )


async def _settle(previous: concurrent.futures.Future[None]) -> None:
    """等队列里的上一条处理结束。它的异常 / 超时由它自己的兜底记录，这里只管轮到自己。"""
    try:
        await asyncio.wrap_future(previous)
    except asyncio.CancelledError:
        # 上一条被取消不关本条的事；本条自己被取消（应用关闭）时照常往外抛
        task = asyncio.current_task()
        if task is not None and task.cancelling():
            raise
    except Exception:  # noqa: BLE001
        return


def _log_approval_event_failure(job: concurrent.futures.Future[None]) -> None:
    """fire-and-forget 的兜底：WS 线程不再等结果，处理协程里没被接住的异常只在这里看得到。"""
    if job.cancelled():
        logger.warning("审批事件处理被取消（应用关闭时队列里还有没处理完的事件）")
        return
    exc = job.exception()
    if exc is not None:
        logger.error("审批事件处理异常: %s", exc, exc_info=exc)


async def _handle_approval_event_async(
    payload: dict[str, Any], event_type: str,
) -> None:
    """审批事件异步处理（在主 event loop 中运行，广播给已注册 handler）。"""
    if _main_loop is None:
        set_main_loop(asyncio.get_running_loop())

    if not _APPROVAL_EVENT_HANDLERS:
        logger.warning("审批事件未注册处理器: type=%s", event_type)
        return

    for handler in _APPROVAL_EVENT_HANDLERS:
        try:
            await handler(payload, event_type)
        except Exception:
            logger.exception(
                "审批事件处理器异常: type=%s instance=%s",
                event_type, payload.get("instance_code"),
            )
