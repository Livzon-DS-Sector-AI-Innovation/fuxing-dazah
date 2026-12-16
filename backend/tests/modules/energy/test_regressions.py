"""本次修复的回归守卫：这些 bug 复现时都是静默的数据错误，不会报错。"""

from __future__ import annotations

import functools
import json
import logging
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import httpx
import pytest

from app.modules.energy.adapters import platform_a
from app.modules.energy.adapters.platform_a import (
    ZhihengWaterAdapter,
    _fetch_meter_data,
)
from app.modules.energy.repository import _soft_delete_rename
from app.modules.energy.service import _cst_date


class _FakeResponse:
    def __init__(self, text: str) -> None:
        self.text = text

    def raise_for_status(self) -> None:
        return None


class _FakeClient:
    """只实现 _fetch_meter_data 需要的 post()，固定返回一页数据。"""

    def __init__(self, records: list[dict[str, Any]]) -> None:
        self._records = records

    async def post(self, url: str, data: dict[str, str]) -> _FakeResponse:
        payload = {"syncData": self._records, "nCount": len(self._records)}
        return _FakeResponse(f"<string>{json.dumps(payload)}</string>")


def _use_zhiheng_records(
    monkeypatch: pytest.MonkeyPatch, records: list[dict[str, Any]]
) -> None:
    """把智恒适配器的 HTTP 出口换成 MockTransport：请求和响应解析走真实 httpx，只伪造网络。

    响应体按真实接口的样子构造：XML <string> 包着 JSON，nCount 是字符串。
    """

    def _handler(request: httpx.Request) -> httpx.Response:
        payload = {"nCount": str(len(records)), "syncData": records}
        return httpx.Response(
            200,
            text=f'<string xmlns="http://tempuri.org/">{json.dumps(payload)}</string>',
        )

    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        functools.partial(httpx.AsyncClient, transport=httpx.MockTransport(_handler)),
    )


def _record_warnings(
    monkeypatch: pytest.MonkeyPatch, logger: logging.Logger
) -> list[str]:
    """收走 logger.warning 的格式化文本。

    应用的 logging_config 给 app.* 设了 propagate=False，pytest 的 caplog 收不到业务日志，
    所以直接挂在模块 logger 上。
    """
    messages: list[str] = []

    def _warning(msg: str, *args: object) -> None:
        messages.append(msg % args if args else msg)

    monkeypatch.setattr(logger, "warning", _warning)
    return messages


async def test_hour_mode_only_takes_the_target_date_and_hour() -> None:
    """小时模式拉的是 3 天窗口，必须只取目标日那一条。

    只比小时（不比日期）会把三天的同一小时累加，使每小时读数约 3 倍虚高。
    """
    records = [
        {"POSTDATE": "2026/9/21 10:00:00", "AANALOGFLOW": 1.0},
        {"POSTDATE": "2026/9/22 10:00:00", "AANALOGFLOW": 2.0},
        {"POSTDATE": "2026/9/23 10:00:00", "AANALOGFLOW": 3.0},
        {"POSTDATE": "2026/9/23 11:00:00", "AANALOGFLOW": 99.0},
    ]
    values = await _fetch_meter_data(
        _FakeClient(records),  # type: ignore[arg-type]
        "M1",
        "2026-09-21",
        "2026-09-24",
        target_hour=datetime(2026, 9, 23, 10),
        api_url="http://example.invalid",
    )
    assert values == {10: 3.0}


def test_soft_delete_rename_never_overflows_the_column() -> None:
    """改名列宽：即使业务键已经顶满列宽也不能溢出（曾用完整 uuid 撑爆 varchar(50)）。"""
    row_id = uuid4()
    for max_length in (50, 100):
        renamed = _soft_delete_rename("x" * max_length, row_id, max_length)
        assert len(renamed) <= max_length
    assert _soft_delete_rename("electricity", row_id, 50).startswith("electricity__del_")


def test_cst_date_converts_utc_back_to_china_date() -> None:
    """timestamptz 读回来是 UTC：00:30 CST 必须算作当天，而不是前一天。"""
    # 2026-09-24 00:30 CST == 2026-09-23 16:30 UTC
    assert _cst_date(datetime(2026, 9, 23, 16, 30, tzinfo=UTC)) == datetime(2026, 9, 24).date()
    # naive 值按 UTC 解释，不能当作已经是 CST
    assert _cst_date(datetime(2026, 9, 23, 16, 30)) == datetime(2026, 9, 24).date()


async def test_daily_mode_drops_next_day_midnight_record(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """日汇总模式不能把次日 00:00 那条记进当天 0 点。

    智恒接口的 endDate 是闭区间：采 12-03 会连带返回 12-04 00:00 这一条，
    采 12-04 时它还会再出现。不排除就重复计数，还记到了错误的日期。
    """
    _use_zhiheng_records(
        monkeypatch,
        [
            {"POSTDATE": "2026/12/3 0:00:00", "AANALOGFLOW": 1.0},
            {"POSTDATE": "2026/12/3 5:00:00", "AANALOGFLOW": 2.0},
            {"POSTDATE": "2026/12/3 23:55:00", "AANALOGFLOW": 0.5},
            {"POSTDATE": "2026/12/4 0:00:00", "AANALOGFLOW": 9.0},
        ],
    )

    results = await ZhihengWaterAdapter().fetch_energy_data(
        ["M1"], datetime(2026, 12, 3), "", is_daily=True
    )

    values = {r.timestamp.hour: r.value for r in results}
    assert len(values) == 24
    assert values[0] == 1.0
    assert values[5] == 2.0
    assert values[23] == 0.5
    assert sum(values.values()) == 3.5


@pytest.mark.parametrize(
    ("is_daily", "records", "expected_hint", "unexpected_hint"),
    [
        pytest.param(True, [], "离线", "对齐", id="平台没有这块表的记录"),
        pytest.param(
            False,
            [{"POSTDATE": "2026/11/1 10:00:00", "AANALOGFLOW": 3.0}],
            "对齐",
            "离线",
            id="有记录但没有一条落在目标时间",
        ),
    ],
)
async def test_zero_value_warning_matches_the_actual_cause(
    monkeypatch: pytest.MonkeyPatch,
    is_daily: bool,
    records: list[dict[str, Any]],
    expected_hint: str,
    unexpected_hint: str,
) -> None:
    """采集值为 0 时的提示要对应真实原因：没数据提示表可能离线，有时间没匹配上才提示查对齐。

    两种情况运维的下一步完全不同：前者找计量确认表是否还在上传，后者查时间字段或格式。
    「有时间没匹配上」只在逐小时模式出现（日汇总看整天），所以第二例用逐小时模式。
    """
    _use_zhiheng_records(monkeypatch, records)
    warnings = _record_warnings(monkeypatch, platform_a.logger)

    await ZhihengWaterAdapter().fetch_energy_data(
        ["M1"], datetime(2026, 12, 3, 10), "", is_daily=is_daily
    )

    assert len(warnings) == 1
    assert expected_hint in warnings[0]
    assert unexpected_hint not in warnings[0]
