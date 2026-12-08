"""飞书长连接的装配与运行时状态。

模块凭证来自本模块的飞书应用（settings 里的 SAFETY_FEISHU_APP_ID／SECRET）。
没配凭证时长循环直接返回：不建连接、不报错，建档照常。
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from app.core.database import async_session_factory
from app.modules.safety.feishu.client import get_feishu_client
from app.modules.safety.feishu.credentials import app_credentials
from app.modules.safety.feishu.ws_client import SafetyWsClient
from app.modules.safety.service import card_actions
from app.modules.safety.service.card_events import CardEventSinkHandle, make_sink
from app.modules.safety.service.dispatcher import card_dispatcher

logger = logging.getLogger(__name__)

#: 停服时等在途的回调处理收尾的上限；超时没处理完的留在收件箱，重启后按租约重新处理
DRAIN_SECONDS = 10.0

#: 当前在跑的客户端；没在跑时为 None
_client: SafetyWsClient | None = None


async def run_ws() -> None:
    """后台长循环的入口：按模块凭证起长连接，一直跑到 stop_ws()。"""
    global _client
    credentials = app_credentials()
    if credentials is None:
        logger.info("safety 飞书应用凭证未配置，不起长连接")
        return
    app_id, app_secret = credentials
    # 回调处理完立刻触发一轮调度：下一级的卡不用等定时任务
    sink = make_sink(
        async_session_factory, card_actions.process_card_action, after=card_dispatcher.kick
    )
    client = SafetyWsClient(
        feishu=get_feishu_client(app_id=app_id, app_secret=app_secret),
        app_id=app_id,
        app_secret=app_secret,
        sink=sink,
    )
    _client = client
    try:
        await client.run()
    finally:
        _client = None
        await _drain(sink)


async def _drain(sink: CardEventSinkHandle) -> None:
    """长连接停了以后，把手上正在处理的点击做完，别半路丢下。"""
    try:
        await asyncio.wait_for(sink.wait_idle(), timeout=DRAIN_SECONDS)
    except TimeoutError:
        logger.warning("safety 停服时仍有卡片回调没处理完，留在收件箱待重试")


async def stop_ws() -> None:
    """让长循环退出；没在跑时什么都不做。"""
    if _client is not None:
        await _client.stop()


def ws_status() -> dict[str, Any]:
    """长连接状态快照：是否配了凭证、是否在跑、是否已连接、最近一次收到事件的时间。"""
    configured = app_credentials() is not None
    client = _client
    if client is None:
        return {"configured": configured, "running": False, "connected": False}
    return {"configured": True, **client.status()}
