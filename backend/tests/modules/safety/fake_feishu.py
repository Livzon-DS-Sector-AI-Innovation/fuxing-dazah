"""内存版飞书：在 FakeBitable（多维表格）之上加发卡／更新卡等路由，配 httpx.MockTransport。

行为照飞书 OpenAPI 的形状：发卡 POST /im/v1/messages?receive_id_type=…，
更新卡 PATCH /im/v1/messages/{id}。记下每条消息与每次更新，可按收件人注入失败。
"""

from __future__ import annotations

import json
from typing import Any

import httpx

from tests.modules.safety.fake_bitable import FakeBitable, failed, ok

IM = "/open-apis/im/v1"
#: 取长连接地址的接口（不在 /open-apis 下、不带 token）
WS_ENDPOINT_PATH = "/callback/ws/endpoint"

#: 收件人账号不存在（不在应用通讯录范围）时飞书返回的业务码
#: （2026-12-07 真机实测：发往不存在的 user_id）
UNKNOWN_USER_CODE = 99992360
#: 更新一张改不动的旧卡（超过可更新时限）时用的业务码
EXPIRED_CARD_CODE = 234006


class FakeFeishu(FakeBitable):
    """多维表格＋消息的有状态假飞书。"""

    def __init__(
        self,
        *,
        unknown_users: set[str] | None = None,
        ws_url: str = "wss://fake.feishu.cn/ws?service_id=7",
        ws_ping_interval: float = 3600,
    ) -> None:
        super().__init__()
        #: message_id → {"receive_id", "card", "updates": [card, …]}
        self.messages: dict[str, dict[str, Any]] = {}
        self.unknown_users: set[str] = set(unknown_users or ())
        #: 这些消息已过可更新时限，PATCH 返回失败
        self.expired_messages: set[str] = set()
        #: 发卡接下来几次调用的失败码队列（0 表示正常）
        self.send_failures: list[int] = []
        #: 发卡接下来抛的传输类异常，按顺序（ConnectError＝没发出去；ReadTimeout＝结果不明）
        self.send_transport_errors: list[type[httpx.TransportError]] = []
        #: 取长连接地址接口的返回值
        self.ws_url = ws_url
        self.ws_ping_interval: float = ws_ping_interval
        self._message_seq = 0

    # ── 测试侧观察与注入 ──

    def sent_cards(self, receive_id: str | None = None) -> list[dict[str, Any]]:
        """某个收件人收到的卡片（按发送顺序）；不传收件人取全部。"""
        return [
            message["card"]
            for message in self.messages.values()
            if receive_id is None or message["receive_id"] == receive_id
        ]

    def message_id_for(self, receive_id: str, index: int = 0) -> str:
        """某个收件人第 index 张卡的消息 id。"""
        ids = [
            message_id
            for message_id, message in self.messages.items()
            if message["receive_id"] == receive_id
        ]
        return ids[index]

    def fail_next_send(self, code: int, *, times: int = 1) -> None:
        self.send_failures.extend([code] * times)

    def fail_send_transport(
        self, *, times: int = 3, error: type[httpx.TransportError] = httpx.ConnectError
    ) -> None:
        self.send_transport_errors.extend([error] * times)

    # ── 处理器 ──

    async def handler(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == WS_ENDPOINT_PATH:
            return await self._handle_ws_endpoint(request)
        if request.url.path.startswith(IM):
            return await self._handle_im(request)
        return await super().handler(request)

    async def _handle_ws_endpoint(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        self._count("ws_endpoint")
        if response := self._maybe_fail("ws_endpoint"):
            return response
        body = self._body(request)
        if not body.get("AppID") or not body.get("AppSecret"):
            return failed(99992402, "AppID and AppSecret are required")
        return ok({"URL": self.ws_url, "ClientConfig": {"PingInterval": self.ws_ping_interval}})

    async def _handle_im(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.headers.get("Authorization") != f"Bearer tok{self.tokens_issued}":
            return failed(99991663, "tenant access token invalid")
        rest = request.url.path[len(IM) :].strip("/")

        # POST /im/v1/messages —— 发消息
        if rest == "messages" and request.method == "POST":
            self._count("send_message")
            if response := self._fail_send():
                return response
            if request.url.params.get("receive_id_type") != "user_id":
                return failed(99992402, "receive_id_type must be user_id")
            body = self._body(request)
            receive_id = str(body.get("receive_id") or "")
            if receive_id in self.unknown_users:
                return failed(
                    UNKNOWN_USER_CODE,
                    "The request you send is not a valid user_id or not exists",
                )
            if body.get("msg_type") != "interactive":
                return failed(99992402, "only interactive cards are supported")
            try:
                card = json.loads(body.get("content") or "")
            except ValueError:
                return failed(99992402, "content is not a JSON string")
            self._message_seq += 1
            message_id = f"om{self._message_seq}"
            self.messages[message_id] = {
                "receive_id": receive_id,
                "card": card,
                "updates": [],
            }
            return ok({"message_id": message_id, "message_type": "interactive"})

        # PATCH /im/v1/messages/{id} —— 更新卡片
        parts = rest.split("/")
        if len(parts) == 2 and parts[0] == "messages" and request.method == "PATCH":
            self._count("update_message")
            if response := self._maybe_fail("update_message"):
                return response
            message = self.messages.get(parts[1])
            if message is None:
                return failed(230001, "message not found")
            if parts[1] in self.expired_messages:
                return failed(EXPIRED_CARD_CODE, "card message is out of the update window")
            try:
                card = json.loads(self._body(request).get("content") or "")
            except ValueError:
                return failed(99992402, "content is not a JSON string")
            message["updates"].append(card)
            return ok({})

        return httpx.Response(404, json={"code": 404, "msg": f"no route {request.url.path}"})

    # ── 内部 ──

    def _fail_send(self) -> httpx.Response | None:
        if self.send_transport_errors:
            raise self.send_transport_errors.pop(0)("simulated network error")
        code = self.send_failures.pop(0) if self.send_failures else 0
        return failed(code) if code else None
