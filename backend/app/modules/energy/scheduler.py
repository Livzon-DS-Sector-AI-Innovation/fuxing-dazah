"""Energy data collection background scheduler."""

from __future__ import annotations

import asyncio
import logging
from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import async_session_factory
from app.modules.energy import repository as repo
from app.modules.energy.adapters import ADAPTERS
from app.modules.energy.collect_settings import (
    CST,
    get_auto_collect_enabled,
    get_default_daily_collect_time,
)
from app.modules.energy.models import EnergyDeviceConfig, EnergyTypeConfig
from app.modules.energy.service import _get_unit_by_energy_type
from app.platform.scheduler import (
    ScheduleConfig,
    SchedulerRegistry,
    ScheduleStrategy,
    TaskDefinition,
)

logger = logging.getLogger(__name__)

# 上次每日采集日期（本进程内防长采集期间重复触发）
_last_daily_collect_date: date | None = None

# 每日采集检查间隔：60 秒
COLLECT_TICK_SECONDS = 60

# 预警/推送任务轮询间隔：300 秒（5 分钟）
# 用户配置的 notify_time 到点后最迟 5 分钟内触发（见 evaluate_* 的 current>=target 判断），
# DB 防重（last_sent_at/last_checked_at 日期判断）保证不重复发送
NOTIFY_TICK_SECONDS = 300

# 各平台 API 并发上限（避免冲垮三方接口）
_PLATFORM_SEMAPHORES: dict[str, asyncio.Semaphore] = {
    "zhiheng": asyncio.Semaphore(2),     # 智恒分页 API 较重
    "platform_b": asyncio.Semaphore(5),  # 智能电气 6 设备×24h 回退
}


def _get_platform_semaphore(platform_code: str) -> asyncio.Semaphore:
    """获取平台并发信号量，未配置的平台默认上限 3。"""
    if platform_code not in _PLATFORM_SEMAPHORES:
        _PLATFORM_SEMAPHORES[platform_code] = asyncio.Semaphore(3)
    return _PLATFORM_SEMAPHORES[platform_code]


async def _collect_device_hours(
    db: AsyncSession,
    device: EnergyDeviceConfig,
    target_day: datetime,
    unit: str,
    adapter: object,
    *,
    use_daily_mode: bool = False,
) -> tuple[int, float, list[str]]:
    """对单台设备拉取指定天 0-23 小时的每小时数据。

    日汇总设备（use_daily_mode=True）优先使用 is_daily=True 一次拿全天，
    适配器不支持时回退到逐小时并发调用。
    小时设备直接走逐小时并发调用。

    返回 (成功写入的记录数, 本次写入的值合计, 采集失败描述)。合计值供日汇总直接使用，
    避免再去数据库 SUM（那里既有旧数据也有刚写入的小时数据）。
    采集过程中的失败不抛出，而是以描述返回，由调用方写进采集日志——
    否则页面上只有「部分成功」，原因只留在服务端日志里。
    所有 adapter.fetch_energy_data 调用受平台级 Semaphore 管控。
    """
    sem = _get_platform_semaphore(device.platform_code)

    if use_daily_mode:
        try:
            async with sem:
                results = await adapter.fetch_energy_data(
                    [device.platform_device_code], target_day, device.api_endpoint, is_daily=True
                )
            success_count = 0
            total_value = 0.0
            for cr in results:
                if cr.device_code == device.platform_device_code:
                    await repo.upsert_energy_data(
                        db, device_config_id=device.id, timestamp=cr.timestamp,
                        value=cr.value, unit=unit, platform_raw_data=cr.raw_data,
                    )
                    success_count += 1
                    total_value += float(cr.value)
            return success_count, total_value, []
        except NotImplementedError:
            pass  # 回退到逐小时调用
        except Exception as exc:
            logger.exception("每日采集异常(日模式): device=%s", device.device_name)
            return 0, 0.0, [f"{device.device_name}: {_failure_reason(exc)}"]

    # ── 逐小时并发采集 ──
    logger.debug("平台 %s 逐小时并发采集: device=%s", device.platform_code, device.device_name)
    # 失败原因 → 失败的小时；24 个协程都会往里写，最后由 _format_hour_failures 汇总
    hour_errors: dict[str, list[int]] = {}

    async def _fetch_one_hour(hour: int) -> list:
        target_hour = target_day.replace(hour=hour)
        try:
            async with sem:
                results = await adapter.fetch_energy_data(
                    [device.platform_device_code], target_hour, device.api_endpoint
                )
            return [
                r for r in results
                if r.device_code == device.platform_device_code
            ]
        except Exception as exc:
            logger.exception(
                "采集异常: device=%s, hour=%s",
                device.device_name, target_hour.strftime("%Y-%m-%d %H:00"),
            )
            hour_errors.setdefault(_failure_reason(exc), []).append(hour)
            return []

    tasks = [_fetch_one_hour(h) for h in range(24)]
    all_results = await asyncio.gather(*tasks)

    success_count = 0
    total_value = 0.0
    for results in all_results:
        for cr in results:
            await repo.upsert_energy_data(
                db, device_config_id=device.id, timestamp=cr.timestamp,
                value=cr.value, unit=unit, platform_raw_data=cr.raw_data,
            )
            success_count += 1
            total_value += float(cr.value)

    return (
        success_count,
        total_value,
        _format_hour_failures(device.device_name, hour_errors),
    )


def _failure_reason(exc: BaseException) -> str:
    """异常的描述文本；消息为空时退回异常类名，避免日志里只剩「设备名: 」。"""
    return str(exc) or type(exc).__name__


def _format_hour_failures(
    device_name: str, hour_errors: dict[str, list[int]]
) -> list[str]:
    """把逐小时失败整理成采集日志里的描述：每种原因一条，写明设备、哪些小时、原因。"""
    errors: list[str] = []
    for reason, hours in hour_errors.items():
        if len(hours) == 24:
            subject = "全部 24 个小时采集失败"
        else:
            subject = "、".join(f"{h:02d}:00" for h in sorted(hours)) + " 采集失败"
        errors.append(f"{device_name}: {subject}：{reason}")
    return errors


async def _collect_platform_devices(
    platform_code: str,
    yesterday: datetime,
    collect_time: datetime,
) -> dict | None:
    """采集单个平台下所有设备（设备并发，各自独立 session）。

    三阶段：① 预清理日汇总设备旧数据 → ② 并发采集所有设备 →
    ③ 日汇总聚合 + 写采集日志。
    """
    adapter = ADAPTERS.get(platform_code)
    if adapter is None:
        logger.warning("未找到平台适配器: %s，跳过", platform_code)
        return None

    async with async_session_factory() as db:
        devices = await repo.get_enabled_devices_by_platform(db, platform_code)
        if not devices:
            return {
                "platform_code": platform_code,
                "device_count": 0,
                "success_count": 0,
                "expected_count": 0,
                "status": "success",
            }

        # 预加载元数据
        unit_map: dict[str, str] = {}
        for et in {d.energy_type for d in devices}:
            try:
                unit_map[et] = await _get_unit_by_energy_type(db, et)
            except Exception:
                unit_map[et] = ""

        granularity_map: dict[str, str] = {}
        type_configs_result = await db.execute(
            select(EnergyTypeConfig.type_code, EnergyTypeConfig.collect_granularity).where(
                EnergyTypeConfig.is_deleted == False,  # noqa: E712
            )
        )
        for row in type_configs_result.all():
            granularity_map[row.type_code] = row.collect_granularity

    # ── 阶段 ①：所有设备并发采集（各用独立 session）──
    # 日汇总设备的旧数据不在这里预删除：先删后采会让一次失败的采集把当天已有数据
    # 清空且无法回滚（该平台其他设备还会把回填起点推过这一天，导致永不重采）。
    # 改为采集到数据后由阶段②删旧写新。
    failures: list[str] = []

    async def _collect_one(device: EnergyDeviceConfig, unit: str):
        async with async_session_factory() as db:
            try:
                is_daily = granularity_map.get(device.energy_type, "hourly") == "daily"
                count, total_value, errors = await _collect_device_hours(
                    db, device, yesterday, unit, adapter, use_daily_mode=is_daily
                )
                # 适配器层面的失败不会抛到这里，要显式带进采集日志
                failures.extend(errors)
                await db.commit()
                return device, unit, count, total_value
            except Exception as exc:
                logger.exception(
                    "采集异常: device=%s, day=%s",
                    device.device_name,
                    yesterday.strftime("%Y-%m-%d"),
                )
                failures.append(f"{device.device_name}: {exc}")
                return device, unit, 0, 0.0

    active = [
        (d, unit_map.get(d.energy_type, ""))
        for d in devices
        if d.stat_role != "excluded"
    ]
    device_results = await asyncio.gather(
        *[_collect_one(d, u) for d, u in active]
    )

    # ── 阶段 ②：日汇总聚合 + 写采集日志 ──
    async with async_session_factory() as db:
        platform_expected = 0
        platform_success = 0
        daily_devices: list[tuple[EnergyDeviceConfig, str, int, float]] = []

        for device, unit, count, total_value in device_results:
            coll_gran = granularity_map.get(device.energy_type, "hourly")
            if coll_gran == "daily":
                daily_devices.append((device, unit, count, total_value))
                platform_expected += 1
            else:
                platform_success += count
                platform_expected += 24

        for device, unit, count, total_val in daily_devices:
            try:
                # 采集到数据才覆盖旧值：count=0（平台不可达或全失败）时保留当天已有数据。
                # 合计值直接取自本次写入，不再回查数据库求和——那里既含旧数据也含刚写入的小时数据。
                if count > 0:
                    await repo.delete_hourly_data_for_device_on_date(
                        db, device.id, yesterday
                    )
                    await repo.upsert_energy_data(
                        db,
                        device_config_id=device.id,
                        timestamp=yesterday,
                        value=total_val,
                        unit=unit,
                        platform_raw_data={"daily_aggregated": True},
                    )
                    platform_success += 1
            except Exception:
                logger.exception(
                    "日汇总聚合失败: device=%s, date=%s",
                    device.device_name,
                    yesterday.strftime("%Y-%m-%d"),
                )

        status = (
            "success"
            if platform_success >= platform_expected
            else "partial"
            if platform_success > 0
            else "failed"
        )

        # 先提交采集数据，再单独写日志：日志插入失败不能把同日已聚合的数据一起回滚。
        await db.commit()
        if platform_expected > 0:
            try:
                await repo.create_collect_log(
                    db,
                    {
                        "platform_code": platform_code,
                        "collect_time": collect_time,
                        "status": status,
                        "device_count": len(devices),
                        "success_count": platform_success,
                        "expected_count": platform_expected,
                        # 失败原因要落库，否则运维在采集日志页只看到「失败」，原因只在服务端日志里
                        "error_message": "\n".join(failures)[:2000] or None,
                    },
                )
                await db.commit()
            except Exception:
                await db.rollback()
                logger.exception("采集日志写入失败: platform=%s", platform_code)

    return {
        "platform_code": platform_code,
        "status": status,
        "device_count": len(devices),
        "success_count": platform_success,
        "expected_count": platform_expected,
    }


def _day_at_midnight(day: date) -> datetime:
    """构造某天 00:00 的 CST datetime，用于数据采集与采集日志。"""
    return datetime(day.year, day.month, day.day, tzinfo=CST)


async def collect_platform_days(
    platform_code: str, now: datetime
) -> dict[str, Any] | None:
    """采集某平台从回溯起始日到昨天的所有缺失日，返回汇总结果。

    每个目标日写一条采集日志，collect_time 记为「目标日 + 1 天」，
    与既有 get_collect_log_detail 的「collect_time 前一天 = 数据日」约定一致。
    无缺失日（已补齐）时仍采集昨天，保证每日都产生采集日志；
    平台无适配器时返回 None。
    """
    if ADAPTERS.get(platform_code) is None:
        logger.warning("未找到平台适配器: %s，跳过", platform_code)
        return None

    yesterday = (now - timedelta(days=1)).date()

    async with async_session_factory() as db:
        start_day = await repo.get_platform_backfill_start_day(
            db, platform_code, yesterday
        )

    if start_day > yesterday:
        return None

    device_count = 0
    total_success = 0
    total_expected = 0
    days: list[str] = []

    day = start_day
    while day <= yesterday:
        target = _day_at_midnight(day)
        collect_at = _day_at_midnight(day + timedelta(days=1))
        r = await _collect_platform_devices(platform_code, target, collect_at)
        if r is not None:
            device_count = r["device_count"]
            total_success += r["success_count"]
            total_expected += r["expected_count"]
            days.append(day.strftime("%Y-%m-%d"))
        day += timedelta(days=1)

    if total_expected == 0:
        status = "success"
    elif total_success >= total_expected:
        status = "success"
    elif total_success > 0:
        status = "partial"
    else:
        status = "failed"

    return {
        "platform_code": platform_code,
        "status": status,
        "device_count": device_count,
        "success_count": total_success,
        "expected_count": total_expected,
        "days": days,
    }


async def _daily_collect_all_platforms() -> None:
    """每日统一采集：所有平台并发 + 平台内所有设备并发，并补齐缺失历史日。"""
    now = datetime.now(CST)

    async with async_session_factory() as db:
        platforms = await repo.get_distinct_enabled_platforms(db)

    if not platforms:
        return

    tasks = [collect_platform_days(pc, now) for pc in platforms]
    results = await asyncio.gather(*tasks, return_exceptions=True)

    total_devices = 0
    total_success = 0
    total_expected = 0
    for r in results:
        if isinstance(r, Exception):
            logger.exception("平台采集异常: %s", r)
            continue
        if r is None:
            continue
        total_devices += r["device_count"]
        total_success += r["success_count"]
        total_expected += r["expected_count"]

    if total_devices > 0:
        logger.info(
            "每日采集完成: platforms=%d, devices=%d, success=%d/%d",
            len(platforms),
            total_devices,
            total_success,
            total_expected,
        )


async def energy_daily_collect_coro() -> None:
    """每日统一采集协程。

    由 SchedulerEngine 以 INTERVAL(60s) 策略驱动。
    仅在预设触发时间（精确到分钟）到达时采集；
    后端重启后若已过触发时间则跳过当天，等次日触发由补采一并补回，
    或由手动触发补齐。当天已采过则不再重复。
    """
    global _last_daily_collect_date

    if not get_auto_collect_enabled():
        return

    now = datetime.now(CST)
    today = now.date()

    async with async_session_factory() as db:
        # 用户配置的触发时间持久化在 DB，未配置时回退默认值
        trigger_time = await repo.get_collect_setting_value(
            db, repo.COLLECT_SETTING_DAILY_COLLECT_TIME
        ) or get_default_daily_collect_time()

        # 到达预设时间后触发，而不是要求 tick 恰好落在那一分钟：tick 相位一旦滑过
        # 边界，精确相等会让当天完全不采集、不写日志也不报警。当天只跑一次由下面的
        # 进程内闩锁和跨进程的采集日志双重保证。
        try:
            target_hour, target_minute = trigger_time.split(":")
            target_minutes = int(target_hour) * 60 + int(target_minute)
        except (ValueError, AttributeError):
            logger.warning("每日采集时间格式异常，跳过本次触发: %s", trigger_time)
            return
        if now.hour * 60 + now.minute < target_minutes:
            return

        # 本进程内已触发过（防长采集期间本进程重复触发）
        if _last_daily_collect_date == today:
            return

        # 跨进程 / 重启去重：当天已产生采集日志则跳过
        if await repo.has_collect_log_for_date(db, today):
            _last_daily_collect_date = today
            return

    _last_daily_collect_date = today  # 先置位，防长采集期间重复
    logger.info("触发每日统一采集: time=%s, date=%s", trigger_time, today)

    try:
        await _daily_collect_all_platforms()
    except Exception:
        logger.exception("每日统一采集异常")


ENERGY_DAILY_COLLECT_TASK = TaskDefinition(
    name="energy.daily_collect",
    schedule=ScheduleConfig(
        strategy=ScheduleStrategy.INTERVAL, interval_seconds=COLLECT_TICK_SECONDS,
    ),
    coro=energy_daily_collect_coro,
    settings_toggle_key="ENERGY_AUTO_COLLECT_ENABLED",
    module="energy",
    # 默认 300s 会在多日回填（逐日逐小时拉取）中被中途取消，且该日不会重试
    timeout_seconds=1800,
)


# ═══════════════════════════════════════════════════════════════
# 车间能耗预警定时检查
# ═══════════════════════════════════════════════════════════════


async def energy_workshop_alert_coro() -> None:
    """检查车间能耗预警。"""
    try:
        async with async_session_factory() as db:
            from app.modules.energy.service import evaluate_workshop_alerts

            result = await evaluate_workshop_alerts(db)
            await db.commit()

            if result["triggered"] > 0 or result["errors"] > 0:
                logger.info(
                    "车间能耗预警检查完成: checked=%d, triggered=%d, errors=%d",
                    result["checked"], result["triggered"], result["errors"],
                )
    except Exception:
        logger.exception("车间能耗预警检查异常")


ENERGY_WORKSHOP_ALERT_TASK = TaskDefinition(
    name="energy.workshop_alert",
    schedule=ScheduleConfig(
        strategy=ScheduleStrategy.INTERVAL, interval_seconds=NOTIFY_TICK_SECONDS,
    ),
    coro=energy_workshop_alert_coro,
    settings_toggle_key="ENERGY_WORKSHOP_ALERT_ENABLED",
    module="energy",
    timeout_seconds=600,
)


# ═══════════════════════════════════════════════════════════════
# 能源日耗推送定时检查
# ═══════════════════════════════════════════════════════════════


async def energy_daily_push_coro() -> None:
    """检查能源日耗推送配置。"""
    try:
        async with async_session_factory() as db:
            from app.modules.energy.service import evaluate_daily_push

            result = await evaluate_daily_push(db)
            await db.commit()

            if result["sent"] > 0:
                logger.info(
                    "能源日耗推送检查完成: checked=%d, sent=%d",
                    result["checked"], result["sent"],
                )
    except Exception:
        logger.exception("能源日耗推送检查异常")


ENERGY_DAILY_PUSH_TASK = TaskDefinition(
    name="energy.daily_push",
    schedule=ScheduleConfig(
        strategy=ScheduleStrategy.INTERVAL, interval_seconds=NOTIFY_TICK_SECONDS,
    ),
    coro=energy_daily_push_coro,
    settings_toggle_key="ENERGY_DAILY_PUSH_ENABLED",
    module="energy",
    timeout_seconds=600,
)


# ═══════════════════════════════════════════════════════════════
# 氮气月度推送定时检查
# ═══════════════════════════════════════════════════════════════


async def energy_nitrogen_push_coro() -> None:
    """检查氮气月度推送配置。"""
    try:
        async with async_session_factory() as db:
            from app.modules.energy.service import evaluate_nitrogen_push

            result = await evaluate_nitrogen_push(db)
            await db.commit()

            if result["sent"] > 0:
                logger.info(
                    "氮气月度推送检查完成: checked=%d, sent=%d",
                    result["checked"], result["sent"],
                )
    except Exception:
        logger.exception("氮气月度推送检查异常")


ENERGY_NITROGEN_PUSH_TASK = TaskDefinition(
    name="energy.nitrogen_push",
    schedule=ScheduleConfig(
        strategy=ScheduleStrategy.INTERVAL, interval_seconds=NOTIFY_TICK_SECONDS,
    ),
    coro=energy_nitrogen_push_coro,
    settings_toggle_key="ENERGY_NITROGEN_PUSH_ENABLED",
    module="energy",
)


def register_tasks(registry: SchedulerRegistry) -> None:
    """向调度引擎注册 energy 模块的所有定时任务。"""
    registry.register_task(ENERGY_DAILY_COLLECT_TASK)
    registry.register_task(ENERGY_WORKSHOP_ALERT_TASK)
    registry.register_task(ENERGY_DAILY_PUSH_TASK)
    registry.register_task(ENERGY_NITROGEN_PUSH_TASK)
