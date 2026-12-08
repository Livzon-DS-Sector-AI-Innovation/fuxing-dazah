"""发卡相关 HTTP 接口的契约与鉴权：手动调度、长连接状态。

service 在这里打桩：只验证路由、响应包、权限码与「进行中」的状态码。
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from datetime import datetime
from typing import Any

import pytest
from httpx import AsyncClient

from app.core.time import APP_TZ
from app.main import app
from app.modules.safety.router import get_card_dispatcher, get_ws_status
from app.modules.safety.service.dispatcher import (
    DispatchAlreadyRunningError,
    DispatchStats,
)


class _StubDispatcher:
    def __init__(self, result: DispatchStats | None = None, error: Exception | None = None):
        self._result = result
        self._error = error
        self.calls = 0

    async def run(self) -> DispatchStats:
        self.calls += 1
        if self._error is not None:
            raise self._error
        assert self._result is not None
        return self._result


@pytest.fixture
def install_dispatcher() -> Iterator[Callable[[_StubDispatcher], _StubDispatcher]]:
    """把调度器依赖换成测试给的桩；返回同一个桩便于断言调用次数。"""

    def _install(stub: _StubDispatcher) -> _StubDispatcher:
        app.dependency_overrides[get_card_dispatcher] = lambda: stub
        return stub

    yield _install
    app.dependency_overrides.pop(get_card_dispatcher, None)


@pytest.fixture
def install_ws_status() -> Iterator[Callable[[dict[str, Any]], dict[str, Any]]]:
    def _install(status: dict[str, Any]) -> dict[str, Any]:
        app.dependency_overrides[get_ws_status] = lambda: status
        return status

    yield _install
    app.dependency_overrides.pop(get_ws_status, None)


# ── 手动调度 ──


async def test_dispatch_endpoint_returns_stats_envelope(
    client: AsyncClient, install_dispatcher: Callable[[_StubDispatcher], _StubDispatcher]
) -> None:
    stub = install_dispatcher(_StubDispatcher(result=DispatchStats(events_retried=2)))

    res = await client.post("/api/v1/safety/cards/dispatch")

    assert res.status_code == 200, res.text
    body = res.json()
    assert body["code"] == 200
    assert body["data"]["events_retried"] == 2
    assert stub.calls == 1


async def test_dispatch_endpoint_reports_conflict_while_a_round_is_running(
    client: AsyncClient, install_dispatcher: Callable[[_StubDispatcher], _StubDispatcher]
) -> None:
    install_dispatcher(_StubDispatcher(error=DispatchAlreadyRunningError("上一轮还在跑")))

    res = await client.post("/api/v1/safety/cards/dispatch")

    assert res.status_code == 409
    assert "进行中" in res.json()["message"]


async def test_dispatch_endpoint_requires_archive_manage_permission(
    client: AsyncClient, no_safety_permissions: Iterator[None]
) -> None:
    res = await client.post("/api/v1/safety/cards/dispatch")

    assert res.status_code == 403


async def test_dispatch_endpoint_rejects_read_only_users(
    client: AsyncClient, read_only_permissions: Iterator[None]
) -> None:
    res = await client.post("/api/v1/safety/cards/dispatch")

    assert res.status_code == 403


# ── 长连接状态 ──

CONNECTED_AT = datetime(2026, 12, 7, 10, 0, tzinfo=APP_TZ)
EVENT_AT = datetime(2026, 12, 7, 10, 3, tzinfo=APP_TZ)


async def test_ws_status_endpoint_reports_the_connection_state(
    client: AsyncClient, install_ws_status: Callable[..., dict[str, Any]]
) -> None:
    install_ws_status(
        {
            "configured": True,
            "running": True,
            "connected": True,
            "service_id": 7,
            "started_at": CONNECTED_AT,
            "connected_at": CONNECTED_AT,
            "last_event_at": EVENT_AT,
            "last_pong_at": None,
            "reconnects": 0,
            "frames": {"received": 3, "card_callbacks": 1},
        }
    )

    res = await client.get("/api/v1/safety/cards/ws-status")

    assert res.status_code == 200, res.text
    data = res.json()["data"]
    assert data["configured"] is True
    assert data["running"] is True
    assert data["connected"] is True
    assert data["service_id"] == 7
    assert data["connected_at"] == "2026-12-07T10:00:00+08:00"
    assert data["last_event_at"] == "2026-12-07T10:03:00+08:00"
    assert data["last_pong_at"] is None
    assert data["reconnects"] == 0
    assert data["frames"] == {"received": 3, "card_callbacks": 1}


async def test_ws_status_endpoint_spells_out_an_idle_connection(
    client: AsyncClient, install_ws_status: Callable[..., dict[str, Any]]
) -> None:
    install_ws_status({"configured": True, "running": False, "connected": False})

    res = await client.get("/api/v1/safety/cards/ws-status")

    assert res.status_code == 200, res.text
    data = res.json()["data"]
    assert data["running"] is False
    assert data["connected"] is False
    assert data["service_id"] is None
    assert data["last_event_at"] is None


async def test_ws_status_endpoint_is_readable_with_read_only_permissions(
    client: AsyncClient,
    read_only_permissions: Iterator[None],
    install_ws_status: Callable[..., dict[str, Any]],
) -> None:
    install_ws_status({"configured": False, "running": False, "connected": False})

    res = await client.get("/api/v1/safety/cards/ws-status")

    assert res.status_code == 200
    assert res.json()["data"]["configured"] is False


async def test_ws_status_endpoint_requires_config_read_permission(
    client: AsyncClient, no_safety_permissions: Iterator[None]
) -> None:
    res = await client.get("/api/v1/safety/cards/ws-status")

    assert res.status_code == 403
