"""飞书长连接客户端（模块自管）：接收卡片回调。

不用平台的 ws_client——lark SDK 的 ws 客户端有单实例守卫，第二个实例会被跳过。
这里用原生 websockets 加 SDK 的帧定义，做法与 quality 模块一致。

飞书的投递语义决定了三件事：
- 事件与卡片回调都要在 3 秒内应答，否则飞书会按 15 秒／5 分钟／1 小时／6 小时重推；
- 投递是「至少一次」，同一个事件可能重复到达——去重交给收件箱（事件 id 唯一）；
- 大事件会被拆成多片（message_id／sum／seq 头），收齐才算一条。

应答只等「事件入库」这一步。入库很慢时也应答，但不取消入库：宁可应答晚一点
让飞书重推（收件箱会去重），也不能把已经拿到的事件丢掉。
"""

from __future__ import annotations

import asyncio
import json
import logging
import ssl
import time
import uuid
from collections.abc import Callable, Mapping
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol
from urllib.parse import parse_qs, urlparse

import websockets
from lark_oapi.ws.const import (
    HEADER_BIZ_RT,
    HEADER_MESSAGE_ID,
    HEADER_SEQ,
    HEADER_SUM,
    HEADER_TYPE,
)
from lark_oapi.ws.enum import FrameType, MessageType
from lark_oapi.ws.pb.pbbp2_pb2 import Frame

from app.core.time import now
from app.modules.safety.feishu.client import FeishuClient, FeishuError

logger = logging.getLogger(__name__)

#: 取长连接地址的接口（不在 /open-apis 下）
WS_ENDPOINT_PATH = "/callback/ws/endpoint"
#: 卡片回调的事件类型（事件头里的写法）
CARD_ACTION_EVENT_TYPE = "card.action.trigger"
#: 旧格式卡片回调（没有事件头）记成的事件类型
CARD_EVENT_TYPE_LEGACY = "card"

#: 服务端没给心跳间隔时的缺省值
DEFAULT_PING_INTERVAL_SECONDS = 120.0
#: 断线后多久重连；不设重试上限，直到显式停止
DEFAULT_RECONNECT_DELAY_SECONDS = 10.0
#: 飞书要求 3 秒内应答，这里留出网络余量
DEFAULT_ACK_BUDGET_SECONDS = 2.5
#: 多久没收到任何帧就检查一次连接是否还活着
DEFAULT_RECV_TIMEOUT_SECONDS = 180.0
#: 多久没收到 PONG 就判定连接僵死、主动重连
DEFAULT_PONG_WATCHDOG_SECONDS = 300.0
#: 分片缓冲的保留时间
SEGMENT_TTL_SECONDS = 5.0
MAX_FRAME_BYTES = 2**23


class Connection(Protocol):
    """长连接上用得到的三件事。"""

    async def recv(self) -> str | bytes: ...

    async def send(self, data: bytes) -> None: ...

    async def close(self) -> None: ...


class CardEventSink(Protocol):
    """收到卡片回调时的去处：把事件交给收件箱，返回受理结果。"""

    async def __call__(self, event: CardCallbackEvent) -> Accepted: ...


#: 连接器：地址 → 连接。生产用 websockets，测试换成内存假连接。
Connect = Callable[[str], AbstractAsyncContextManager[Connection]]


def connect(url: str) -> AbstractAsyncContextManager[Connection]:
    """生产用连接器：直连（不读环境里的代理），禁用库自带的 ping，改用飞书协议的 PING 帧。"""
    return websockets.connect(
        url,
        ssl=ssl.create_default_context(),
        max_size=MAX_FRAME_BYTES,
        ping_interval=None,
        close_timeout=5.0,
        proxy=None,
    )


@dataclass(frozen=True, slots=True)
class CardCallbackEvent:
    """一条卡片回调：从飞书的事件里取出的关键字段，外加原始载荷。"""

    event_id: str | None
    event_type: str
    message_id: str | None
    token: str | None
    operator_user_id: str | None
    operator_open_id: str | None
    action_name: str | None
    action_value: dict[str, Any]
    form_value: dict[str, Any]
    payload: dict[str, Any]
    #: 进了收件箱之后的主键；刚从长连接解析出来时为空
    event_pk: uuid.UUID | None = None

    @classmethod
    def parse(cls, message: Mapping[str, Any]) -> CardCallbackEvent | None:
        """从飞书事件里解析出卡片回调；不是卡片回调返回 None。

        两种形状：带事件头的 2.0 事件（卡片回调在 event 字段里），和不带事件头的
        旧格式卡片回调（字段直接在最外层）。按钮 value 可能是对象，也可能是被
        编码了一两次的 JSON 字符串，这里都归一成对象。
        """
        header = message.get("header")
        if isinstance(header, Mapping):
            if header.get("event_type") != CARD_ACTION_EVENT_TYPE:
                return None
            body = message.get("event")
            event_id = _text(header.get("event_id"))
            event_type = CARD_ACTION_EVENT_TYPE
        else:
            body = message
            event_id = None
            event_type = CARD_EVENT_TYPE_LEGACY
        if not isinstance(body, Mapping) or not isinstance(body.get("action"), Mapping):
            return None

        action: Mapping[str, Any] = body["action"]
        context = body.get("context")
        operator = body.get("operator")
        message_id = _text(
            context.get("open_message_id") if isinstance(context, Mapping) else None
        ) or _text(body.get("open_message_id"))
        if message_id is None:
            return None
        value = _as_object(action.get("value"))
        return cls(
            event_id=event_id,
            event_type=event_type,
            message_id=message_id,
            token=_text(body.get("token")),
            operator_user_id=_text(
                operator.get("user_id") if isinstance(operator, Mapping) else None
            )
            or _text(body.get("user_id")),
            operator_open_id=_text(
                operator.get("open_id") if isinstance(operator, Mapping) else None
            )
            or _text(body.get("open_id")),
            action_name=_text(action.get("name")) or _text(value.get("a")),
            action_value=value,
            form_value=_as_object(action.get("form_value")),
            payload=dict(message),
        )


@dataclass(frozen=True, slots=True)
class Accepted:
    """收件箱的受理结果；duplicated 为真表示同一事件已经收过。"""

    event_pk: uuid.UUID | None
    duplicated: bool


@dataclass(frozen=True, slots=True)
class Endpoint:
    """取长连接地址接口的返回：连接地址、服务编号、心跳间隔。"""

    url: str
    service_id: int
    ping_interval: float


def _text(value: object) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _as_object(value: object) -> dict[str, Any]:
    """按钮 value / 表单值归一成对象；解不出就当空。"""
    current: object = value
    for _ in range(3):
        if isinstance(current, Mapping):
            return dict(current)
        if not isinstance(current, str) or not current.strip():
            return {}
        try:
            current = json.loads(current)
        except ValueError:
            return {}
    return {}


def _ping_frame(service_id: int) -> bytes:
    """心跳帧：飞书按 service_id 路由事件，PING 要带上它。"""
    frame = Frame()
    header = frame.headers.add()
    header.key = HEADER_TYPE
    header.value = MessageType.PING.value
    frame.service = service_id
    frame.method = FrameType.CONTROL.value
    frame.SeqID = 0
    frame.LogID = 0
    return bytes(frame.SerializeToString())


def _header(frame: Frame, key: str) -> str | None:
    for header in frame.headers:
        if header.key == key:
            # protobuf 生成的字段在类型检查器眼里是 Any：只认字符串
            value = header.value
            return value if isinstance(value, str) else None
    return None


def _brief(exc: BaseException) -> str:
    return f"{type(exc).__name__}: {exc}"


class SafetyWsClient:
    """一条长连接的完整生命周期：取地址 → 连接 → 心跳 → 收帧应答 → 断线重连 → 停止。"""

    def __init__(
        self,
        *,
        feishu: FeishuClient,
        app_id: str,
        app_secret: str,
        sink: CardEventSink,
        network: Connect = connect,
        reconnect_delay: float = DEFAULT_RECONNECT_DELAY_SECONDS,
        ack_budget: float = DEFAULT_ACK_BUDGET_SECONDS,
        recv_timeout: float = DEFAULT_RECV_TIMEOUT_SECONDS,
        pong_watchdog: float = DEFAULT_PONG_WATCHDOG_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._feishu = feishu
        self._app_id = app_id
        self._app_secret = app_secret
        self._sink = sink
        self._network = network
        self._reconnect_delay = reconnect_delay
        self._ack_budget = ack_budget
        self._recv_timeout = recv_timeout
        self._pong_watchdog = pong_watchdog
        self._clock = clock

        self._stop: asyncio.Event | None = None
        self._running = False
        self._connection: Connection | None = None
        self._service_id: int | None = None
        self._started_at: datetime | None = None
        self._connected_at: datetime | None = None
        self._last_event_at: datetime | None = None
        self._last_pong_at: datetime | None = None
        #: 连接最近一次确认存活的时刻（单调时钟）：连上时与每次收到 PONG 时刷新
        self._last_alive = 0.0
        #: 当前心跳间隔（秒）：取地址时拿到，服务端可在 PONG 里调整
        self._ping_interval = DEFAULT_PING_INTERVAL_SECONDS
        self._reconnects = 0
        self._frames: dict[str, int] = {
            "received": 0,
            "card_callbacks": 0,
            "duplicates": 0,
            "other_events": 0,
            "errors": 0,
        }
        self._segments: dict[str, list[bytes]] = {}
        self._segment_stamps: dict[str, float] = {}
        self._pending: set[asyncio.Task[None]] = set()

    # ── 生命周期 ──

    async def run(self) -> None:
        """一直跑到 stop()；断线或取地址失败都按固定间隔重连。"""
        self._stop = asyncio.Event()
        self._running = True
        self._started_at = now()
        logger.info("safety 飞书长连接启动（app_id=%s）", self._app_id)
        try:
            while not self._stop.is_set():
                try:
                    endpoint = await self._fetch_endpoint()
                except Exception as exc:  # noqa: BLE001 — 取地址失败只重试，不能让循环退出
                    logger.warning(
                        "safety 取飞书长连接地址失败，%.0f 秒后重试：%s",
                        self._reconnect_delay,
                        _brief(exc),
                    )
                else:
                    await self._serve(endpoint)
                if self._stop.is_set():
                    break
                try:
                    await asyncio.wait_for(self._stop.wait(), timeout=self._reconnect_delay)
                except TimeoutError:
                    pass
        finally:
            self._running = False
            logger.info("safety 飞书长连接已停止")

    async def stop(self) -> None:
        """置停止标志并关掉当前连接，让收帧循环立刻退出。"""
        if self._stop is not None:
            self._stop.set()
        connection = self._connection
        if connection is not None:
            try:
                await asyncio.wait_for(connection.close(), timeout=2.0)
            except Exception:  # noqa: BLE001 — 关闭失败不影响退出
                pass

    def status(self) -> dict[str, Any]:
        """给状态接口用的快照。"""
        return {
            "running": self._running,
            "connected": self._connection is not None,
            "service_id": self._service_id,
            "started_at": self._started_at,
            "connected_at": self._connected_at,
            "last_event_at": self._last_event_at,
            "last_pong_at": self._last_pong_at,
            "ping_interval": self._ping_interval,
            "reconnects": self._reconnects,
            "frames": dict(self._frames),
        }

    # ── 内部 ──

    async def _fetch_endpoint(self) -> Endpoint:
        data = await self._feishu.request_public(
            WS_ENDPOINT_PATH,
            action="取长连接地址",
            json_body={"AppID": self._app_id, "AppSecret": self._app_secret},
        )
        body = data.get("data") or {}
        url = str(body.get("URL") or "")
        if not url:
            raise FeishuError("取长连接地址", None, "响应里没有 URL")
        config = body.get("ClientConfig")
        interval = config.get("PingInterval") if isinstance(config, dict) else None
        if not isinstance(interval, (int, float)) or interval <= 0:
            interval = DEFAULT_PING_INTERVAL_SECONDS
        service = parse_qs(urlparse(url).query).get("service_id", ["0"])[0]
        return Endpoint(
            url=url,
            service_id=int(service) if service.isdigit() else 0,
            ping_interval=float(interval),
        )

    async def _serve(self, endpoint: Endpoint) -> None:
        """连一次：收帧直到断开或停止。任何异常都只记日志，由外层循环重连。"""
        if self._connected_at is not None:  # 首次连接不算重连
            self._reconnects += 1
        try:
            async with self._network(endpoint.url) as ws:
                self._connection = ws
                self._service_id = endpoint.service_id
                self._connected_at = now()
                self._last_alive = self._clock()
                self._ping_interval = endpoint.ping_interval
                logger.info(
                    "safety 飞书长连接已连接（service_id=%s，心跳 %.0f 秒）",
                    endpoint.service_id,
                    endpoint.ping_interval,
                )
                ping_task = asyncio.create_task(self._ping_loop(ws, endpoint.service_id))
                try:
                    await self._receive_loop(ws)
                finally:
                    ping_task.cancel()
                    self._connection = None
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 — 断线是常态，交给外层重连
            if self._stop is not None and self._stop.is_set():
                logger.info("safety 飞书长连接已关闭：%s", _brief(exc))
            else:
                logger.warning("safety 飞书长连接断开：%s", _brief(exc))

    async def _receive_loop(self, ws: Connection) -> None:
        stop = self._stop
        while stop is not None and not stop.is_set():
            try:
                message = await asyncio.wait_for(ws.recv(), timeout=self._recv_timeout)
            except TimeoutError:
                # PONG 看门狗：连接还在、却很久没收到 PONG，多半已经僵死，主动断开重连
                silent = self._clock() - self._last_alive
                if silent > self._pong_watchdog:
                    logger.error("safety 飞书长连接 %.0f 秒没有 PONG，判定僵死，重连", silent)
                    return
                continue
            if isinstance(message, bytes):
                await self._handle_frame(ws, message)

    async def _ping_loop(self, ws: Connection, service_id: int) -> None:
        stop = self._stop
        while stop is not None and not stop.is_set():
            try:
                await ws.send(_ping_frame(service_id))
            except Exception:  # noqa: BLE001 — 发不出去说明连接已断，收帧循环会处理
                return
            try:
                await asyncio.wait_for(stop.wait(), timeout=self._ping_interval)
                return
            except TimeoutError:
                pass

    def _adopt_config(self, payload: bytes) -> None:
        """PONG 可以带一份新的连接配置：目前只用心跳间隔（与官方 SDK 一致）。"""
        if not payload:
            return
        try:
            config = json.loads(payload.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            return
        interval = config.get("PingInterval") if isinstance(config, dict) else None
        if isinstance(interval, (int, float)) and interval > 0:
            self._ping_interval = float(interval)

    async def _handle_frame(self, ws: Connection, data: bytes) -> None:
        self._frames["received"] += 1
        started = time.perf_counter()
        try:
            frame = Frame()
            frame.ParseFromString(data)
        except Exception:  # noqa: BLE001 — 坏帧丢弃，不能拖垮连接
            self._frames["errors"] += 1
            logger.warning("safety 飞书长连接收到无法解析的帧（%d 字节）", len(data))
            return

        if frame.method == FrameType.CONTROL.value:
            if _header(frame, HEADER_TYPE) == MessageType.PONG.value:
                self._last_pong_at = now()
                self._last_alive = self._clock()
                self._adopt_config(bytes(frame.payload))
            return
        if frame.method != FrameType.DATA.value:
            return

        kind = _header(frame, HEADER_TYPE)
        if kind not in (MessageType.EVENT.value, MessageType.CARD.value):
            return
        payload = self._join_segments(frame)
        if payload is None:
            return  # 分片没到齐
        response = await self._dispatch(payload)
        # 应答：沿用收到的帧，只换载荷、加一个耗时头（biz_rt，毫秒）
        frame.payload = json.dumps(response, ensure_ascii=False).encode()
        cost = frame.headers.add()
        cost.key = HEADER_BIZ_RT
        cost.value = str(int((time.perf_counter() - started) * 1000))
        await ws.send(frame.SerializeToString())

    async def _dispatch(self, payload: bytes) -> dict[str, Any]:
        """处理一条完整的事件，返回应答体。任何异常都按「已收到」应答。"""
        try:
            message = json.loads(payload.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            self._frames["errors"] += 1
            logger.warning("safety 飞书长连接收到解不开的事件载荷")
            return {"code": 200}
        if not isinstance(message, dict):
            return {"code": 200}

        event = CardCallbackEvent.parse(message)
        if event is None:
            self._frames["other_events"] += 1
            header = message.get("header")
            logger.debug(
                "safety 飞书长连接收到非卡片回调事件：%s",
                header.get("event_type") if isinstance(header, dict) else "?",
            )
            return {"code": 200}

        self._frames["card_callbacks"] += 1
        self._last_event_at = now()
        task = asyncio.create_task(self._accept(event))
        self._pending.add(task)
        task.add_done_callback(self._pending.discard)
        done, _pending = await asyncio.wait({task}, timeout=self._ack_budget)
        if not done:
            # 入库超过应答预算：先应答，入库继续在后台跑完；飞书若重推，收件箱会去重
            logger.warning(
                "safety 卡片回调入库超过 %.1f 秒，先应答（message_id=%s）",
                self._ack_budget,
                event.message_id,
            )
        return {"code": 200}

    async def _accept(self, event: CardCallbackEvent) -> None:
        try:
            accepted = await self._sink(event)
        except Exception:  # noqa: BLE001 — 入库失败只记日志；飞书没收到应答会重推
            logger.exception("safety 卡片回调入库失败（message_id=%s）", event.message_id)
            return
        if accepted.duplicated:
            self._frames["duplicates"] += 1
            logger.info("safety 卡片回调重复到达，已忽略：event_id=%s", event.event_id)

    def _join_segments(self, frame: Frame) -> bytes | None:
        """分片合包：没分片原样返回；分片没到齐返回 None（这一帧不应答）。"""
        total = _header(frame, HEADER_SUM)
        try:
            count = int(total) if total else 1
        except ValueError:
            count = 1
        if count <= 1:
            return bytes(frame.payload)
        message_id = _header(frame, HEADER_MESSAGE_ID)
        seq = _header(frame, HEADER_SEQ)
        if not message_id or seq is None or not seq.isdigit():
            logger.warning("safety 飞书长连接分片帧缺头，丢弃（sum=%s）", total)
            return None
        self._expire_segments()
        parts = self._segments.setdefault(message_id, [b""] * count)
        parts[int(seq)] = bytes(frame.payload)
        self._segment_stamps[message_id] = self._clock()
        if any(not part for part in parts):
            return None
        self._segments.pop(message_id, None)
        self._segment_stamps.pop(message_id, None)
        return b"".join(parts)

    def _expire_segments(self) -> None:
        current = self._clock()
        expired = [
            message_id
            for message_id, stamp in self._segment_stamps.items()
            if current - stamp > SEGMENT_TTL_SECONDS
        ]
        for message_id in expired:
            self._segments.pop(message_id, None)
            self._segment_stamps.pop(message_id, None)
