"""安全模块专属飞书客户端：tenant_access_token 与带重试的 JSON 请求。

- token 进程内缓存，按实际 expire 到期前刷新；并发取 token 单飞
- 业务请求命中 token 失效码：清缓存、重取、重试一次
- 限流码退避重试；连接类异常（含 DNS 抖动）最多 3 次；非 JSON 响应按传输失败重试
- 非 0 业务码抛 FeishuError（带 code 与 msg）
- App Secret 只在内存里用：不进日志、异常信息和返回值

与 app.platform.integrations.feishu.http 的区别：这里的 httpx 客户端可注入
（测试用 httpx.MockTransport 站在 HTTP 边界上），token 按实际有效期提前刷新并单飞。
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from typing import Any
from urllib.parse import urlsplit

import httpx

logger = logging.getLogger(__name__)

OPEN_APIS = "https://open.feishu.cn/open-apis"
TOKEN_PATH = "/auth/v3/tenant_access_token/internal"
TOKEN_ACTION = "获取 tenant_access_token"

#: 飞书 token 失效/过期码：命中后清缓存、重取、重试一次（仅一次）
TOKEN_INVALID_CODES = frozenset(
    {99991661, 99991663, 99991664, 99991665, 99991666, 99991668}
)
#: 触发频率限制
RATE_LIMITED_CODE = 99991400
RATE_LIMIT_BACKOFF_SECONDS: tuple[float, ...] = (1.0, 2.0)
#: 连接类异常（含 DNS 抖动、超时、非 JSON 响应）的总尝试次数与退避
CONNECT_ATTEMPTS = 3
CONNECT_BACKOFF_SECONDS: tuple[float, ...] = (0.5, 1.5)
#: 这些异常发生时请求根本没发出去（没连上、没拿到连接）；其余传输类异常
#: （读超时、连接中途断开、非 JSON 响应）请求可能已送达，结果不明
_NOT_SENT_ERRORS: tuple[type[Exception], ...] = (
    httpx.ConnectError,
    httpx.ConnectTimeout,
    httpx.PoolTimeout,
)
#: token 提前刷新的余量：expire 的 10%，下限 60 秒、封顶 300 秒
_TOKEN_MARGIN_MIN_SECONDS = 60.0
_TOKEN_MARGIN_MAX_SECONDS = 300.0
_TOKEN_MARGIN_RATIO = 0.1

Sleep = Callable[[float], Awaitable[None]]


class FeishuError(Exception):
    """飞书调用失败（网络层或业务码）；信息里只有动作、code 与 msg，不含凭证。"""

    def __init__(self, action: str, code: int | None, msg: str | None) -> None:
        self.action = action
        self.code = code
        self.msg = msg
        #: 仅传输类失败时有意义：请求是否可能已经送达（结果不明）。
        #: 发卡这类不能重复的调用据此把卡标成「丢失」而不是重发
        self.request_sent: bool | None = None
        super().__init__(f"飞书接口调用失败（{action}）：code={code} msg={msg}")


class _TokenInvalidError(Exception):
    """内部信号：飞书返回 token 失效码，触发清缓存重试。"""

    def __init__(self, code: int, msg: str | None) -> None:
        self.code = code
        self.msg = msg
        super().__init__(f"token 失效 code={code} msg={msg}")


def _coerce_code(raw: Any) -> int | None:
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


def _site_of(base_url: str) -> str:
    """从接口根地址取站点根：https://open.feishu.cn/open-apis → https://open.feishu.cn。"""
    parts = urlsplit(base_url)
    return f"{parts.scheme}://{parts.netloc}"


def _parse_json(response: httpx.Response) -> dict[str, Any]:
    """把响应体解析成 dict；非 JSON（网关 HTML 页、空体）按传输失败处理。"""
    try:
        data = response.json()
    except ValueError:
        data = None
    if not isinstance(data, dict):
        raise ValueError(f"非 JSON 响应 HTTP {response.status_code}")
    return data


class FeishuClient:
    """一个飞书应用的 HTTP 客户端；http 可注入（测试站到 HTTP 边界上）。"""

    def __init__(
        self,
        *,
        app_id: str,
        app_secret: str,
        http: httpx.AsyncClient | None = None,
        sleep: Sleep = asyncio.sleep,
        clock: Callable[[], float] = time.monotonic,
        base_url: str = OPEN_APIS,
    ) -> None:
        self._app_id = app_id
        self._app_secret = app_secret
        self._http = http or httpx.AsyncClient(timeout=httpx.Timeout(15.0))
        self._sleep = sleep
        self._clock = clock
        self._base_url = base_url.rstrip("/")
        self._site = _site_of(self._base_url)
        self._token: str | None = None
        self._token_refresh_at = 0.0
        self._token_lock = asyncio.Lock()

    @property
    def closed(self) -> bool:
        return self._http.is_closed

    def invalidate_token(self) -> None:
        self._token = None
        self._token_refresh_at = 0.0

    async def get_token(self) -> str:
        """取 tenant_access_token；并发时只有一个协程真的去取。"""
        cached = self._token
        if cached is not None and self._clock() < self._token_refresh_at:
            return cached
        async with self._token_lock:
            cached = self._token  # 等锁期间可能已被别的协程刷新
            if cached is not None and self._clock() < self._token_refresh_at:
                return cached
            try:
                data = await self._send(
                    "POST",
                    TOKEN_PATH,
                    action=TOKEN_ACTION,
                    json_body={"app_id": self._app_id, "app_secret": self._app_secret},
                )
            except _TokenInvalidError as exc:
                raise FeishuError(TOKEN_ACTION, exc.code, exc.msg) from exc
            token = data.get("tenant_access_token")
            if not token:
                raise FeishuError(TOKEN_ACTION, None, "响应里没有 tenant_access_token")
            expire = _coerce_code(data.get("expire")) or 7200
            margin = min(
                _TOKEN_MARGIN_MAX_SECONDS, max(expire * _TOKEN_MARGIN_RATIO, _TOKEN_MARGIN_MIN_SECONDS)
            )
            self._token = str(token)
            self._token_refresh_at = self._clock() + max(expire - margin, 1.0)
            return self._token

    async def request(
        self,
        method: str,
        path: str,
        *,
        action: str,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        data: dict[str, str] | None = None,
        files: dict[str, Any] | None = None,
        transport_attempts: int = CONNECT_ATTEMPTS,
    ) -> dict[str, Any]:
        """带 token 的业务请求：返回整个响应体；token 失效码清缓存后重试一次。

        transport_attempts：传输类失败最多试几次。不能重复的调用（发卡）传 1，
        失败时看 FeishuError.request_sent 判断请求有没有可能已经送达。
        json_body 是 JSON 请求体；multipart/form-data（媒体上传）用 data（表单字段）
        加 files（文件段），两者与 json_body 互斥。
        """
        try:
            return await self._authorized(
                method,
                path,
                action=action,
                params=params,
                json_body=json_body,
                data=data,
                files=files,
                transport_attempts=transport_attempts,
            )
        except _TokenInvalidError as exc:
            logger.warning("飞书 token 失效(code=%s)，清缓存后重试一次", exc.code)
            self.invalidate_token()
            try:
                return await self._authorized(
                    method,
                    path,
                    action=action,
                    params=params,
                    json_body=json_body,
                    data=data,
                    files=files,
                    transport_attempts=transport_attempts,
                )
            except _TokenInvalidError as again:
                raise FeishuError(action, again.code, again.msg) from again

    async def request_public(
        self, path: str, *, action: str, json_body: dict[str, Any]
    ) -> dict[str, Any]:
        """不带 token、也不在 /open-apis 下的接口（目前只有取长连接地址）；path 相对站点根。"""
        return await self._send(
            "POST", path, action=action, json_body=json_body, root=True
        )

    async def _authorized(
        self,
        method: str,
        path: str,
        *,
        action: str,
        params: dict[str, Any] | None,
        json_body: dict[str, Any] | None,
        data: dict[str, str] | None = None,
        files: dict[str, Any] | None = None,
        transport_attempts: int,
    ) -> dict[str, Any]:
        try:
            token = await self.get_token()
        except FeishuError as exc:
            exc.request_sent = False  # 没拿到 token：业务请求根本没发出
            raise
        return await self._send(
            method,
            path,
            action=action,
            params=params,
            json_body=json_body,
            data=data,
            files=files,
            headers={"Authorization": f"Bearer {token}"},
            transport_attempts=transport_attempts,
        )

    async def _send(
        self,
        method: str,
        path: str,
        *,
        action: str,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        data: dict[str, str] | None = None,
        files: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        root: bool = False,
        transport_attempts: int = CONNECT_ATTEMPTS,
    ) -> dict[str, Any]:
        """一次 JSON 调用的重试循环：连接类最多 transport_attempts 次，限流退避两次，业务码失败即抛。"""
        url = f"{self._site if root else self._base_url}{path}"
        transport_left = transport_attempts - 1
        rate_limit_left = len(RATE_LIMIT_BACKOFF_SECONDS)
        while True:
            try:
                response = await self._http.request(
                    method,
                    url,
                    params=params,
                    json=json_body,
                    data=data,
                    files=files,
                    headers=headers,
                )
                data = _parse_json(response)
            except (httpx.TransportError, ValueError) as exc:
                if transport_left <= 0:
                    error = FeishuError(action, None, f"网络异常 {type(exc).__name__}")
                    error.request_sent = not isinstance(exc, _NOT_SENT_ERRORS)
                    raise error from exc
                delay = CONNECT_BACKOFF_SECONDS[(CONNECT_ATTEMPTS - 1) - transport_left]
                transport_left -= 1
                logger.warning(
                    "飞书请求失败(%s)，%.1f 秒后重试：%s %s", type(exc).__name__, delay, method, path
                )
                await self._sleep(delay)
                continue
            code = _coerce_code(data.get("code"))
            if code is not None and code in TOKEN_INVALID_CODES:
                raise _TokenInvalidError(code, str(data.get("msg")))
            if code == RATE_LIMITED_CODE and rate_limit_left > 0:
                delay = RATE_LIMIT_BACKOFF_SECONDS[len(RATE_LIMIT_BACKOFF_SECONDS) - rate_limit_left]
                rate_limit_left -= 1
                logger.warning("飞书限流，%.1f 秒后重试：%s %s", delay, method, path)
                await self._sleep(delay)
                continue
            if code != 0:
                raise FeishuError(action, code, str(data.get("msg")))
            return data


    async def download(
        self,
        path: str,
        *,
        action: str,
        params: dict[str, str] | None = None,
    ) -> bytes:
        """下载二进制（附件），带鉴权头；连接类失败重试，非 200 按业务失败抛。"""
        url = f"{self._base_url}{path}"
        transport_left = CONNECT_ATTEMPTS - 1
        while True:
            try:
                response = await self._http.get(
                    url,
                    params=params,
                    headers={"Authorization": f"Bearer {await self.get_token()}"},
                )
            except httpx.TransportError as exc:
                if transport_left <= 0:
                    error = FeishuError(action, None, f"网络异常 {type(exc).__name__}")
                    error.request_sent = not isinstance(exc, _NOT_SENT_ERRORS)
                    raise error from exc
                delay = CONNECT_BACKOFF_SECONDS[(CONNECT_ATTEMPTS - 1) - transport_left]
                transport_left -= 1
                logger.warning("飞书下载失败(%s)，%.1f 秒后重试：%s", type(exc).__name__, delay, path)
                await self._sleep(delay)
                continue
            if response.status_code != 200:
                raise FeishuError(action, response.status_code, response.text[:120])
            return response.content

    async def download_url(self, url: str, *, action: str) -> bytes:
        """按记录里返回的附件 url 原样下载（url 已带正确的鉴权参数编码）。"""
        target = url if url.startswith("http") else f"{self._base_url}{url}"
        transport_left = CONNECT_ATTEMPTS - 1
        while True:
            try:
                response = await self._http.get(
                    target,
                    headers={"Authorization": f"Bearer {await self.get_token()}"},
                )
            except httpx.TransportError as exc:
                if transport_left <= 0:
                    error = FeishuError(action, None, f"网络异常 {type(exc).__name__}")
                    error.request_sent = not isinstance(exc, _NOT_SENT_ERRORS)
                    raise error from exc
                delay = CONNECT_BACKOFF_SECONDS[(CONNECT_ATTEMPTS - 1) - transport_left]
                transport_left -= 1
                logger.warning("飞书下载失败(%s)，%.1f 秒后重试：%s", type(exc).__name__, delay, url[:80])
                await self._sleep(delay)
                continue
            if response.status_code != 200:
                raise FeishuError(action, response.status_code, response.text[:120])
            return response.content


# ── 进程内共享 ──

# app_id → (所属事件循环, 客户端)。锁与连接池都绑定事件循环，换了循环就重建。
_shared_clients: dict[str, tuple[asyncio.AbstractEventLoop, FeishuClient]] = {}


def get_feishu_client(*, app_id: str, app_secret: str) -> FeishuClient:
    """取进程内共享的客户端（按 app_id 缓存，token 随之复用）。"""
    loop = asyncio.get_running_loop()
    cached = _shared_clients.get(app_id)
    if cached is not None and cached[0] is loop and not cached[1].closed:
        return cached[1]
    client = FeishuClient(app_id=app_id, app_secret=app_secret)
    _shared_clients[app_id] = (loop, client)
    return client
