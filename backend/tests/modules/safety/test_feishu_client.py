"""飞书基础客户端：token 缓存/提前刷新/单飞、失效码重试、限流退避、连接类重试、凭证不外泄。

全部站在 HTTP 边界上：httpx.MockTransport 充当飞书，不发真实请求。
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Callable
from typing import Any

import httpx
import pytest

from app.modules.safety.feishu.client import (
    TOKEN_PATH,
    FeishuClient,
    FeishuError,
    get_feishu_client,
)

SECRET = "s3cr3t-must-not-leak"
TOKEN_URL_PATH = "/open-apis" + TOKEN_PATH
BUSINESS = "/bitable/v1/apps/basX/tables"


def token_body(token: str, expire: int = 7200) -> dict[str, Any]:
    return {"code": 0, "msg": "ok", "tenant_access_token": token, "expire": expire}


def echo_handler(calls: list[httpx.Request]) -> Callable[[httpx.Request], httpx.Response]:
    """token 端点发 tok1/tok2/…；业务请求原样回显收到的 Authorization。"""

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if request.url.path == TOKEN_URL_PATH:
            n = sum(1 for c in calls if c.url.path == TOKEN_URL_PATH)
            return httpx.Response(200, json=token_body(f"tok{n}"))
        return httpx.Response(
            200, json={"code": 0, "msg": "ok", "data": {"auth": request.headers["Authorization"]}}
        )

    return handler


async def make_client(
    handler: Callable[[httpx.Request], Any],
    **kwargs: Any,
) -> tuple[FeishuClient, list[float]]:
    """用 MockTransport 装一个客户端；sleep 被记录而不是真的等待。"""
    sleeps: list[float] = []

    async def record_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    client = FeishuClient(app_id="cli_test", app_secret=SECRET, http=http, sleep=record_sleep, **kwargs)
    return client, sleeps


def with_token(
    on_business: Callable[[httpx.Request], httpx.Response],
) -> Callable[[httpx.Request], httpx.Response]:
    """token 端点恒成功，其余请求交给 on_business（只关心业务请求的用例用）。"""
    tokens: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == TOKEN_URL_PATH:
            return echo_handler(tokens)(request)
        return on_business(request)

    return handler


def token_calls(calls: list[httpx.Request]) -> int:
    return sum(1 for c in calls if c.url.path == TOKEN_URL_PATH)


# ── token 缓存 ──


async def test_token_is_fetched_once_and_reused() -> None:
    calls: list[httpx.Request] = []
    client, sleeps = await make_client(echo_handler(calls))

    first = await client.request("GET", BUSINESS, action="列数据表")
    second = await client.request("GET", BUSINESS, action="列数据表")

    assert first["data"]["auth"] == second["data"]["auth"] == "Bearer tok1"
    assert len(calls) == 3  # 取 1 次 token ＋ 2 次业务请求
    assert token_calls(calls) == 1
    token_request = calls[0]
    assert token_request.url.path == TOKEN_URL_PATH
    assert json.loads(token_request.content) == {"app_id": "cli_test", "app_secret": SECRET}
    assert sleeps == []


async def test_token_refreshes_ahead_of_expiry() -> None:
    calls: list[httpx.Request] = []
    now = 1_000.0

    def handler(request: httpx.Request) -> httpx.Response:
        # expire=1000 秒 → 提前量 100 秒（10%），即 900 秒后刷新
        if request.url.path == TOKEN_URL_PATH:
            calls.append(request)
            return httpx.Response(200, json=token_body(f"tok{token_calls(calls)}", expire=1000))
        calls.append(request)
        return httpx.Response(200, json={"code": 0, "msg": "ok", "data": {}})

    client, _ = await make_client(handler, clock=lambda: now)

    await client.request("GET", BUSINESS, action="列数据表")
    now += 899  # 还没到刷新点：继续用缓存
    await client.request("GET", BUSINESS, action="列数据表")
    assert token_calls(calls) == 1

    now += 2  # 过了刷新点：到期前重取
    await client.request("GET", BUSINESS, action="列数据表")
    assert token_calls(calls) == 2


async def test_concurrent_calls_fetch_token_once() -> None:
    calls: list[httpx.Request] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if request.url.path == TOKEN_URL_PATH:
            await asyncio.sleep(0.02)  # 取 token 有延迟，给并发留出抢锁的窗口
            return httpx.Response(200, json=token_body(f"tok{token_calls(calls)}"))
        return httpx.Response(200, json={"code": 0, "msg": "ok", "data": {}})

    client, _ = await make_client(handler)

    results = await asyncio.gather(
        *(client.request("GET", BUSINESS, action="列数据表") for _ in range(5))
    )

    assert len(results) == 5
    assert token_calls(calls) == 1


# ── token 失效码 ──


async def test_invalid_token_code_clears_cache_and_retries_once() -> None:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if request.url.path == TOKEN_URL_PATH:
            return httpx.Response(200, json=token_body(f"tok{token_calls(calls)}"))
        if request.headers["Authorization"] == "Bearer tok1":
            return httpx.Response(400, json={"code": 99991663, "msg": "tenant access token invalid"})
        return httpx.Response(
            200, json={"code": 0, "msg": "ok", "data": {"auth": request.headers["Authorization"]}}
        )

    client, _ = await make_client(handler)

    data = await client.request("GET", BUSINESS, action="列数据表")

    assert data["data"]["auth"] == "Bearer tok2"
    assert token_calls(calls) == 2
    assert len(calls) == 4  # token、失败、token、成功


async def test_invalid_token_on_the_retry_is_an_error() -> None:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if request.url.path == TOKEN_URL_PATH:
            return httpx.Response(200, json=token_body(f"tok{token_calls(calls)}"))
        return httpx.Response(400, json={"code": 99991661, "msg": "Missing access token"})

    client, _ = await make_client(handler)

    with pytest.raises(FeishuError) as caught:
        await client.request("GET", BUSINESS, action="列数据表")

    assert caught.value.code == 99991661
    assert caught.value.msg == "Missing access token"
    assert token_calls(calls) == 2  # 只重试一次


# ── 限流与连接类异常 ──


async def test_rate_limit_backs_off_then_succeeds() -> None:
    calls: list[httpx.Request] = []
    outcomes = iter([99991400, 99991400, 0])

    def on_business(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        code = next(outcomes)
        return httpx.Response(
            200 if code == 0 else 400,
            json={"code": code, "msg": "ok" if code == 0 else "request trigger frequency limit"},
        )

    client, sleeps = await make_client(with_token(on_business))

    data = await client.request("GET", BUSINESS, action="列数据表")

    assert data["code"] == 0
    assert sleeps == [1.0, 2.0]
    assert len(calls) == 3


async def test_persistent_rate_limit_gives_up_after_two_retries() -> None:
    calls: list[httpx.Request] = []

    def on_business(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(400, json={"code": 99991400, "msg": "frequency limit"})

    client, sleeps = await make_client(with_token(on_business))

    with pytest.raises(FeishuError) as caught:
        await client.request("GET", BUSINESS, action="列数据表")

    assert caught.value.code == 99991400
    assert sleeps == [1.0, 2.0]
    assert len(calls) == 3  # 1 次 ＋ 2 次重试


async def test_transport_error_retries_up_to_three_attempts() -> None:
    calls: list[httpx.Request] = []
    remaining = 2

    def on_business(request: httpx.Request) -> httpx.Response:
        nonlocal remaining
        calls.append(request)
        if remaining:
            remaining -= 1
            raise httpx.ConnectError("dns lookup failed", request=request)
        return httpx.Response(200, json={"code": 0, "msg": "ok", "data": {"ok": True}})

    client, sleeps = await make_client(with_token(on_business))

    data = await client.request("GET", BUSINESS, action="列数据表")

    assert data["data"] == {"ok": True}
    assert sleeps == [0.5, 1.5]
    assert len(calls) == 3


async def test_transport_error_on_every_attempt_is_an_error() -> None:
    calls: list[httpx.Request] = []

    def on_business(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        raise httpx.ConnectError("dns lookup failed", request=request)

    client, sleeps = await make_client(with_token(on_business))

    with pytest.raises(FeishuError) as caught:
        await client.request("GET", BUSINESS, action="列数据表")

    assert caught.value.code is None
    assert "ConnectError" in str(caught.value)
    assert sleeps == [0.5, 1.5]
    assert len(calls) == 3  # 最多 3 次，不是 4 次


async def test_non_json_response_counts_as_a_transport_failure() -> None:
    calls: list[httpx.Request] = []

    def on_business(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if len(calls) == 1:
            return httpx.Response(502, text="<html>bad gateway</html>")
        return httpx.Response(200, json={"code": 0, "msg": "ok", "data": {}})

    client, sleeps = await make_client(with_token(on_business))

    data = await client.request("GET", BUSINESS, action="列数据表")

    assert data["code"] == 0
    assert sleeps == [0.5]
    assert len(calls) == 2


# ── 业务码与凭证 ──


async def test_business_error_carries_code_and_msg_without_retry() -> None:
    calls: list[httpx.Request] = []

    def on_business(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(400, json={"code": 1254045, "msg": "FieldNameNotFound"})

    client, sleeps = await make_client(with_token(on_business))

    with pytest.raises(FeishuError) as caught:
        await client.request("GET", BUSINESS, action="列数据表")

    assert caught.value.code == 1254045
    assert caught.value.msg == "FieldNameNotFound"
    assert "列数据表" in str(caught.value)
    assert sleeps == []
    assert len(calls) == 1


async def test_token_endpoint_error_raises(
    app_logs: pytest.LogCaptureFixture,
) -> None:
    client, _ = await make_client(
        lambda request: httpx.Response(400, json={"code": 10003, "msg": "app secret invalid"})
    )

    with app_logs.at_level(logging.DEBUG), pytest.raises(FeishuError) as caught:
        await client.request("GET", BUSINESS, action="列数据表")

    assert caught.value.code == 10003
    assert SECRET not in str(caught.value)
    assert SECRET not in app_logs.text


async def test_transport_error_logging_never_contains_the_secret(
    app_logs: pytest.LogCaptureFixture,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("boom", request=request)

    client, _ = await make_client(handler)

    with app_logs.at_level(logging.DEBUG), pytest.raises(FeishuError):
        await client.request("GET", BUSINESS, action="列数据表")

    assert "飞书请求失败" in app_logs.text  # 正向对照：重试日志确实被捕获了
    assert SECRET not in app_logs.text


async def test_token_response_without_a_token_is_an_error() -> None:
    client, _ = await make_client(lambda request: httpx.Response(200, json={"code": 0, "msg": "ok"}))

    with pytest.raises(FeishuError):
        await client.request("GET", BUSINESS, action="列数据表")


# ── 结果不明的失败（发卡这类不能重复的调用用） ──


async def test_single_attempt_marks_a_read_timeout_as_possibly_delivered() -> None:
    """只试一次：读超时说明请求可能已送达，由调用方决定怎么处理。"""
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if request.url.path == TOKEN_URL_PATH:
            return httpx.Response(200, json=token_body("tok1"))
        raise httpx.ReadTimeout("too slow", request=request)

    client, sleeps = await make_client(handler)

    with pytest.raises(FeishuError) as caught:
        await client.request("POST", BUSINESS, action="发卡片消息", transport_attempts=1)

    assert caught.value.request_sent is True
    assert len(calls) == 2  # 取 token 1 次＋业务请求 1 次：没有重试
    assert sleeps == []


async def test_single_attempt_connect_failure_means_nothing_went_out() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == TOKEN_URL_PATH:
            return httpx.Response(200, json=token_body("tok1"))
        raise httpx.ConnectError("refused", request=request)

    client, _sleeps = await make_client(handler)

    with pytest.raises(FeishuError) as caught:
        await client.request("POST", BUSINESS, action="发卡片消息", transport_attempts=1)

    assert caught.value.request_sent is False


async def test_token_fetch_failure_means_the_request_was_never_sent() -> None:
    """取 token 时读超时：业务请求根本没发出，不能算「结果不明」。"""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == TOKEN_URL_PATH:
            raise httpx.ReadTimeout("slow token", request=request)
        raise AssertionError("业务请求不该发出")

    client, _sleeps = await make_client(handler)

    with pytest.raises(FeishuError) as caught:
        await client.request("POST", BUSINESS, action="发卡片消息", transport_attempts=1)

    assert caught.value.request_sent is False


async def test_business_errors_are_not_marked_as_possibly_delivered() -> None:
    client, _sleeps = await make_client(
        with_token(lambda request: httpx.Response(200, json={"code": 99992360, "msg": "no such user"}))
    )

    with pytest.raises(FeishuError) as caught:
        await client.request("POST", BUSINESS, action="发卡片消息", transport_attempts=1)

    assert caught.value.code == 99992360
    assert caught.value.request_sent is None


# ── 进程内共享 ──


async def test_shared_client_is_reused_per_app_id_within_the_event_loop() -> None:
    first = get_feishu_client(app_id="cli_a", app_secret="x")
    again = get_feishu_client(app_id="cli_a", app_secret="x")
    other = get_feishu_client(app_id="cli_b", app_secret="x")

    assert first is again
    assert other is not first
