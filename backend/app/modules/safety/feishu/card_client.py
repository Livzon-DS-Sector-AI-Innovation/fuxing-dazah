"""发卡与更新卡：复用 M1 的飞书客户端（token 缓存、失效重试、限流退避）。

触达统一用 feishu_user_id，发卡一律 receive_id_type=user_id。
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from fastapi import status

from app.core.exceptions import AppException
from app.modules.safety.feishu.client import (
    FeishuClient,
    FeishuError,
    get_feishu_client,
)
from app.modules.safety.feishu.credentials import app_credentials

IM = "/im/v1"


def card_content(card: Mapping[str, Any]) -> str:
    """卡片 JSON 在消息体里是一个字符串。"""
    return json.dumps(card, ensure_ascii=False)


class CardClient:
    def __init__(self, feishu: FeishuClient) -> None:
        self._feishu = feishu

    async def send_card(self, feishu_user_id: str, card: Mapping[str, Any]) -> str:
        """给一个用户发卡片，返回 message_id；失败抛 FeishuError。

        传输层只试一次：发卡不幂等，请求发出后超时再发就是重复发卡。
        失败时 FeishuError.request_sent 说明请求有没有可能已经发出去。
        """
        data = await self._feishu.request(
            "POST",
            f"{IM}/messages",
            action="发卡片消息",
            params={"receive_id_type": "user_id"},
            json_body={
                "receive_id": feishu_user_id,
                "msg_type": "interactive",
                "content": card_content(card),
            },
            transport_attempts=1,
        )
        message_id = (data.get("data") or {}).get("message_id")
        if not message_id:
            error = FeishuError("发卡片消息", None, "响应里没有 message_id")
            error.request_sent = True  # 请求发出去了却不知道是哪条：按结果不明处理
            raise error
        return str(message_id)

    async def update_card(self, message_id: str, card: Mapping[str, Any]) -> None:
        """原地更新一张卡片（只能更新发出 14 天内、且开启了多次更新的卡）。"""
        await self._feishu.request(
            "PATCH",
            f"{IM}/messages/{message_id}",
            action="更新卡片",
            json_body={"content": card_content(card)},
        )


def open_card_client() -> CardClient:
    """按 Settings 里的安全模块凭证取共享客户端；凭证缺失抛 400，不外呼。"""
    credentials = app_credentials()
    if credentials is None:
        raise AppException(
            status.HTTP_400_BAD_REQUEST,
            "未配置安全模块飞书应用凭证：请设置环境变量 SAFETY_FEISHU_APP_ID 与 SAFETY_FEISHU_APP_SECRET",
        )
    app_id, app_secret = credentials
    return CardClient(get_feishu_client(app_id=app_id, app_secret=app_secret))
