"""内存假长连接：测试往连接里塞帧，客户端发出的帧记在 sent 里。

帧用 lark SDK 的 Frame 定义构造和解析，与真实长连接的字节格式一致。
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from typing import Any
from urllib.parse import parse_qs, urlparse

from lark_oapi.ws.const import (
    HEADER_BIZ_RT,
    HEADER_MESSAGE_ID,
    HEADER_SEQ,
    HEADER_SUM,
    HEADER_TYPE,
)
from lark_oapi.ws.enum import FrameType
from lark_oapi.ws.pb.pbbp2_pb2 import Frame

#: 取长连接地址的接口（不在 /open-apis 下）
WS_ENDPOINT_PATH = "/callback/ws/endpoint"
DEFAULT_SERVICE_ID = 7


class FakeDisconnectedError(Exception):
    """对端断开了连接。"""


class FakeWsConnection:
    """一条假连接：一端是测试（push／drop），另一端是被测客户端（recv／send）。"""

    def __init__(self) -> None:
        self.incoming: asyncio.Queue[bytes | None] = asyncio.Queue()
        self.sent: list[bytes] = []
        self.closed_by_client = False

    def push(self, data: bytes) -> None:
        self.incoming.put_nowait(data)

    def drop(self) -> None:
        """模拟对端断开：下一次 recv 抛异常。"""
        self.incoming.put_nowait(None)

    async def recv(self) -> bytes:
        item = await self.incoming.get()
        if item is None:
            raise FakeDisconnectedError
        return item

    async def send(self, data: bytes) -> None:
        self.sent.append(data)

    async def close(self) -> None:
        """客户端主动关闭：记下标记，并让阻塞中的 recv 抛异常退出（与真实连接一致）。"""
        self.closed_by_client = True
        self.incoming.put_nowait(None)

    # ── 测试侧观察 ──

    def frames(self, method: int) -> list[Frame]:
        return [parse(data) for data in self.sent if parse(data).method == method]

    def acks(self) -> list[dict[str, Any]]:
        """客户端回的应答（数据帧的载荷解析成对象）。"""
        return [json.loads(frame.payload) for frame in self.frames(FrameType.DATA.value)]

    def control_types(self) -> list[str | None]:
        return [header_value(frame, HEADER_TYPE) for frame in self.frames(FrameType.CONTROL.value)]


class _ConnectionScope:
    def __init__(self, connection: FakeWsConnection) -> None:
        self.connection = connection

    async def __aenter__(self) -> FakeWsConnection:
        return self.connection

    async def __aexit__(self, *exc_info: object) -> None:
        return None


class FakeWsNetwork:
    """可注入的连接器：记下每次连接用的地址，每次给一条新连接。"""

    def __init__(self) -> None:
        self.urls: list[str] = []
        self.connections: list[FakeWsConnection] = []
        self.connected: asyncio.Event = asyncio.Event()

    def connect(self, url: str) -> _ConnectionScope:
        self.urls.append(url)
        connection = FakeWsConnection()
        self.connections.append(connection)
        self.connected.set()
        return _ConnectionScope(connection)

    async def wait_connection(self, index: int, timeout: float = 2.0) -> FakeWsConnection:
        """等到第 index 条连接建立（从 0 数）。"""
        await wait_until(lambda: len(self.connections) > index, timeout=timeout)
        self.connected.clear()
        return self.connections[index]


def service_id_of(url: str) -> int:
    return int(parse_qs(urlparse(url).query).get("service_id", ["0"])[0])


# ── 帧 ──


def data_frame(
    payload: bytes,
    *,
    kind: str = "event",
    total: int = 1,
    seq: int = 0,
    message_id: str = "m-1",
    service: int = DEFAULT_SERVICE_ID,
) -> bytes:
    """一条数据帧。total > 1 表示大事件被拆成了多片，按 seq 顺序发。"""
    frame = Frame()
    frame.method = FrameType.DATA.value
    frame.service = service
    frame.SeqID = 1
    frame.LogID = 1
    frame.payload = payload
    type_header = frame.headers.add()
    type_header.key = HEADER_TYPE
    type_header.value = kind
    if total > 1:
        for key, value in ((HEADER_SUM, str(total)), (HEADER_SEQ, str(seq)), (HEADER_MESSAGE_ID, message_id)):
            header = frame.headers.add()
            header.key = key
            header.value = value
    return bytes(frame.SerializeToString())


def control_frame(kind: str, payload: bytes = b"") -> bytes:
    """控制帧：ping 或 pong（pong 可以带一份新的连接配置）。"""
    frame = Frame()
    frame.method = FrameType.CONTROL.value
    frame.service = DEFAULT_SERVICE_ID
    frame.SeqID = 0
    frame.LogID = 0
    frame.payload = payload
    header = frame.headers.add()
    header.key = HEADER_TYPE
    header.value = kind
    return bytes(frame.SerializeToString())


def event_frame(message: dict[str, Any], **kwargs: Any) -> bytes:
    """把一个事件对象封装成数据帧。"""
    return data_frame(json.dumps(message, ensure_ascii=False).encode(), **kwargs)


def parse(data: bytes) -> Frame:
    frame = Frame()
    frame.ParseFromString(data)
    return frame


def header_value(frame: Frame, key: str) -> str | None:
    for header in frame.headers:
        if header.key == key:
            value = header.value
            return value if isinstance(value, str) else None
    return None


def biz_rt_of(frame: Frame) -> str | None:
    return header_value(frame, HEADER_BIZ_RT)


async def wait_until(predicate: Callable[[], bool], timeout: float = 2.0) -> None:
    """轮询到条件成立；超时按断言失败处理。"""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while not predicate():
        if loop.time() > deadline:
            raise AssertionError("等待条件超时")
        await asyncio.sleep(0.005)
