"""卡片按钮操作的登记处。

回调先入库、后处理；process_card_action 就是「处理」那一步：按按钮名找处理函数。
处理函数写在各自的主题模块里（任务卡、上课通知卡……），用 action 登记进来；
没人认领的按钮直接拒绝，事件照常留在收件箱里可查。
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable

from app.modules.safety.feishu.ws_client import CardCallbackEvent
from app.modules.safety.service.card_events import EventOutcome
from app.modules.safety.service.transit_sync import SessionFactory

#: 处理一种按钮操作；自己管事务，返回处理结果，出错就抛（收件箱负责重试）
ActionHandler = Callable[[SessionFactory, CardCallbackEvent], Awaitable[EventOutcome]]

#: 按钮名 → 处理函数
ACTION_HANDLERS: dict[str, ActionHandler] = {}


def action(name: str) -> Callable[[ActionHandler], ActionHandler]:
    """把一个处理函数登记到某个按钮名下。"""

    def _register(handler: ActionHandler) -> ActionHandler:
        if name in ACTION_HANDLERS:
            raise RuntimeError(f"按钮操作重复登记：{name}")
        ACTION_HANDLERS[name] = handler
        return handler

    return _register


async def process_card_action(
    sessions: SessionFactory, event: CardCallbackEvent
) -> EventOutcome:
    """处理一条卡片回调：按按钮名分派；不认识的按钮拒绝。"""
    handler = ACTION_HANDLERS.get(event.action_name or "")
    if handler is None:
        return EventOutcome.rejected(f"不支持的按钮操作：{event.action_name or '未识别'}")
    return await handler(sessions, event)
