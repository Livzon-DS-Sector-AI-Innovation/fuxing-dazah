"""档案相关 HTTP 接口的契约与鉴权。

service 在这里打桩（真实行为见 test_archive_scan.py）：只验证路由、响应包、
权限码与「进行中」的状态码。
"""

from __future__ import annotations

from collections.abc import Callable, Iterator

import pytest
from httpx import AsyncClient

from app.main import app
from app.modules.safety.router import get_scanner
from app.modules.safety.service.archive_scan import (
    ScanAlreadyRunningError,
    ScanStats,
)


class _StubScanner:
    def __init__(self, result: ScanStats | None = None, error: Exception | None = None):
        self._result = result
        self._error = error
        self.calls = 0

    async def run(self) -> ScanStats:
        self.calls += 1
        if self._error is not None:
            raise self._error
        assert self._result is not None
        return self._result


@pytest.fixture
def install_scanner() -> Iterator[Callable[[_StubScanner], _StubScanner]]:
    """把扫描器依赖换成测试给的桩；返回同一个桩便于断言调用次数。"""

    def _install(stub: _StubScanner) -> _StubScanner:
        app.dependency_overrides[get_scanner] = lambda: stub
        return stub

    yield _install
    app.dependency_overrides.pop(get_scanner, None)


NOT_READY_STATS = {
    "enabled": False,
    "skipped_reason": "未配置启用日期",
    "scanned": 0,
    "built": 0,
    "failed": 0,
    "duplicates": 0,
    "transit_synced": 0,
    "transit_failed": 0,
}


async def test_scan_endpoint_returns_stats_envelope(
    client: AsyncClient, install_scanner: Callable[[_StubScanner], _StubScanner]
) -> None:
    stub = install_scanner(
        _StubScanner(result=ScanStats(enabled=False, skipped_reason="未配置启用日期"))
    )

    res = await client.post("/api/v1/safety/archives/scan")

    assert res.status_code == 200, res.text
    body = res.json()
    assert body["code"] == 200
    assert body["data"] == NOT_READY_STATS
    assert stub.calls == 1


async def test_scan_endpoint_reports_conflict_while_scan_is_running(
    client: AsyncClient, install_scanner: Callable[[_StubScanner], _StubScanner]
) -> None:
    install_scanner(_StubScanner(error=ScanAlreadyRunningError()))

    res = await client.post("/api/v1/safety/archives/scan")

    assert res.status_code == 409
    assert "进行中" in res.json()["message"]


async def test_scan_endpoint_requires_archive_manage_permission(
    client: AsyncClient, no_safety_permissions: Iterator[None]
) -> None:
    res = await client.post("/api/v1/safety/archives/scan")

    assert res.status_code == 403
