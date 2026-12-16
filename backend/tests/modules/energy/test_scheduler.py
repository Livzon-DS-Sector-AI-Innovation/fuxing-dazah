"""调度器采集失败上报的回归守卫。

这些失败以前只出现在服务端日志里，采集日志页上只剩「部分成功 / 失败」，
看不到是哪台设备、哪些小时、为什么。
"""

from __future__ import annotations

from datetime import datetime
from uuid import uuid4

import pytest
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.energy import scheduler
from app.modules.energy.adapters import ADAPTERS
from app.modules.energy.models import EnergyCollectLog, EnergyDeviceConfig


class _FailingAdapter:
    """模拟故障的三方平台：failing_hours 里的小时抛错，日模式在 fail_daily 时抛错，其余返回空列表。"""

    def __init__(
        self, *, failing_hours: frozenset[int] = frozenset(), fail_daily: bool = False
    ) -> None:
        self._failing_hours = failing_hours
        self._fail_daily = fail_daily

    async def fetch_energy_data(
        self,
        device_codes: list[str],
        target_hour: datetime,
        api_endpoint: str,
        is_daily: bool = False,
    ) -> list[object]:
        if is_daily:
            if self._fail_daily:
                raise RuntimeError("智恒 API 所有水表均请求失败，跳过本次采集")
            return []
        if target_hour.hour in self._failing_hours:
            raise RuntimeError("智能电气 API 所有 formulaId 均请求失败，跳过本次采集")
        return []


def _make_device(platform_code: str, device_name: str) -> EnergyDeviceConfig:
    """构造一台逐小时采集的设备。

    能源类型用未配置的编码，采集粒度回落到 hourly，不受开发库里已有类型配置的影响。
    """
    return EnergyDeviceConfig(
        platform_code=platform_code,
        platform_device_code="292",
        device_name=device_name,
        energy_type="hourly-test",
        api_endpoint="",
        workshop="测试车间",
        monitor_level="normal",
        unit="kWh",
    )


async def test_hourly_failures_are_reported_with_device_hours_and_reason(
    db_session: AsyncSession,
) -> None:
    """逐小时采集里失败的小时，要连同设备、哪几个小时、原因一起上报。

    以前 _fetch_one_hour 把异常吞掉只打日志，采集日志里只剩「部分成功」，
    运维在页面上看不到精制大楼哪些小时没采到、为什么。
    """
    device = _make_device("t-hourly", "精制大楼")
    adapter = _FailingAdapter(failing_hours=frozenset({1, 2}))

    count, total, errors = await scheduler._collect_device_hours(
        db_session, device, datetime(2026, 12, 3), "kWh", adapter
    )

    assert (count, total) == (0, 0.0)
    assert len(errors) == 1
    (message,) = errors
    assert "精制大楼" in message
    assert "01:00" in message
    assert "02:00" in message
    assert "formulaId" in message
    # 没失败的小时不能被列进去
    assert "00:00" not in message
    assert "03:00" not in message


async def test_daily_mode_failure_is_reported(db_session: AsyncSession) -> None:
    """日汇总模式整次失败同样要上报原因，不能只打一条日志就算作 0 条成功。"""
    device = _make_device("t-daily", "一号水表")
    adapter = _FailingAdapter(fail_daily=True)

    count, total, errors = await scheduler._collect_device_hours(
        db_session, device, datetime(2026, 12, 3), "m3", adapter, use_daily_mode=True
    )

    assert (count, total) == (0, 0.0)
    assert len(errors) == 1
    assert "一号水表" in errors[0]
    assert "水表" in errors[0]


async def test_collect_log_records_hourly_failure_reason(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """设备有小时采失败时，采集日志要记下设备与原因，状态为失败。

    这是运维在「采集日志」页唯一能看到的失败信息，以前 error_message 是空的。
    """
    platform_code = f"tf-{uuid4().hex[:8]}"
    db_session.add(_make_device(platform_code, "精制大楼"))
    # 调度器用独立 session 读设备，必须先提交
    await db_session.commit()
    monkeypatch.setitem(
        ADAPTERS, platform_code, _FailingAdapter(failing_hours=frozenset(range(24)))
    )
    try:
        result = await scheduler._collect_platform_devices(
            platform_code, datetime(2026, 12, 3), datetime(2026, 12, 4)
        )

        assert result is not None
        assert result["status"] == "failed"
        log = (
            await db_session.execute(
                select(EnergyCollectLog).where(
                    EnergyCollectLog.platform_code == platform_code
                )
            )
        ).scalar_one()
        assert log.status == "failed"
        assert log.error_message is not None
        assert "精制大楼" in log.error_message
        assert "formulaId" in log.error_message
    finally:
        await db_session.rollback()
        for table in (EnergyCollectLog, EnergyDeviceConfig):
            await db_session.execute(
                delete(table).where(table.platform_code == platform_code)
            )
        await db_session.commit()
