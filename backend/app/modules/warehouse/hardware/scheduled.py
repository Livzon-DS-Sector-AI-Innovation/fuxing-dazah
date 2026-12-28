"""五金库定时任务（M3：审批轮询；M5：25 日月度计划/季度呆滞/温湿度提醒）。

TaskDefinition 模式照 warehouse/scheduled.py；main.py lifespan 注册。
- 月度计划 25 日 09:00（CRON——FIXED_TIME 仅每日，月度须 CRON）
- 呆滞季度扫描 1/4/7/10 月 1 日 09:00（CRON）
- 温湿度提醒每日 17:00（FIXED_TIME，当天未填才推）

（紧急领用补办巡检 2026-11-20 退役：紧急单改审批单据打标+先发后批，无补办跟进。）
"""

from __future__ import annotations

import logging
import time
from datetime import datetime
from zoneinfo import ZoneInfo

from sqlalchemy import select

from app.core.database import async_session_factory
from app.platform.scheduler.registry import (
    ScheduleConfig,
    ScheduleStrategy,
    TaskDefinition,
)

logger = logging.getLogger(__name__)

CN_TZ = ZoneInfo("Asia/Shanghai")


async def _run_scheduled_approval_poll() -> None:
    """feishu 审批结果轮询兜底（15 分钟一轮；未配置通道时空转）。

    2026-11-25 起并轮报废审批；2026-11-26 起并轮退料审批（待审批单）。"""
    from app.modules.warehouse.hardware.approval_channel import (
        poll_pending_approvals,
        poll_pending_returns,
        poll_pending_scraps,
    )

    async with async_session_factory() as session:
        stats = await poll_pending_approvals(session)
        scrap_stats = await poll_pending_scraps(session)
        return_stats = await poll_pending_returns(session)
        await session.commit()
    if any(stats.get(k) for k in ("approved", "rejected", "cancelled")):
        logger.info("五金领料审批轮询同步: %s", stats)
    if (
        scrap_stats.get("approved")
        or scrap_stats.get("rejected")
        or scrap_stats.get("cancelled")
    ):
        # 2026-12-28 前误写成 stats.get("rejected")（查的是领料的统计），
        # 报废驳回/撤回从来不记日志
        logger.info("五金报废审批轮询同步: %s", scrap_stats)
    if any(return_stats.get(k) for k in ("approved", "rejected", "cancelled")):
        logger.info("五金退料审批轮询同步: %s", return_stats)


HARDWARE_APPROVAL_POLL_TASK = TaskDefinition(
    name="warehouse.hardware_approval_poll",
    schedule=ScheduleConfig(strategy=ScheduleStrategy.INTERVAL, interval_seconds=900),
    coro=_run_scheduled_approval_poll,
    timeout_seconds=300,
    module="warehouse",
)


async def _run_scheduled_approval_reconcile() -> None:
    """领/退料/报废审批实例对账兜底：事件丢失补摄取 + pending 单状态对齐（幂等）。

    主通道是 approval.instance.* WS 事件（approval_ingest），本任务**每 5 分钟**
    扫近 2 小时实例防长连接丢单；审批定义编码未配置时自空转。

    2026-12-01 由每小时改为每 5 分钟：实测 WS 会偶发丢失 started 事件
    （15:49 的报废-填报单只收到 approved 事件、没收到 started），原来 1 小时
    才补一次，用户看到的是「审批通过了但库存没减、平台查不到单」。5 分钟
    与镜像同步同频，用户几乎无感。扫描范围固定 2 小时，单次成本可控。

    系统配置 hardware_approval_reconcile_enabled=0 时整任务自空转（本地
    联调：防生产实例被摄取进本地库污染测试数据；轮询/WS 事件不受影响）。
    """
    from app.modules.warehouse.ops_config.runtime_store import runtime_store

    enabled = runtime_store.get_value("hardware_approval_reconcile_enabled")
    if int(0 if enabled is None else enabled) != 1:
        return
    from app.modules.warehouse.hardware.approval_ingest import (
        reconcile_recent_instances,
    )

    async with async_session_factory() as session:
        stats = await reconcile_recent_instances(session)
        await session.commit()
    if stats.get("enabled"):
        logger.info("五金领/退料/报废审批对账: %s", stats)


HARDWARE_APPROVAL_RECONCILE_TASK = TaskDefinition(
    name="warehouse.hardware_approval_reconcile",
    schedule=ScheduleConfig(strategy=ScheduleStrategy.INTERVAL, interval_seconds=300),
    coro=_run_scheduled_approval_reconcile,
    timeout_seconds=600,
    module="warehouse",
)


# 镜像任务节拍：dirty 三值快刷 1 分钟一轮；全量对账每 30 分钟一次。
# 2026-12-01 由 5 分钟改为 1 分钟：飞书审批表单的「可领量」列读的就是这张
# 镜像表，5 分钟滞后会让用户填单时看到过期库存（实测填单显示 1100、实际 900）。
# dirty 快刷只更新被业务改动过的行（take_dirty_ids），成本与行数相关、很轻。
#
# 2026-12-02 修：全量对账的触发由「每 N 轮计数」改为「距上次执行的墙钟间隔」。
# 原实现用模块级 _mirror_tick 累加，**每次进程重启归零**——开发期一天重启十
# 几次，计数器永远数不到 30，全量对账一次都没跑过，Bitable 里的孤儿行一路
# 堆积（实测 394 条平台物资 vs 924 条镜像记录）。改为时间戳后重启只会让
# 「距上次对账」继续累加，绝不会因为重启而无限推迟。
_MIRROR_FULL_RECONCILE_INTERVAL_SECONDS = 1800  # 30 分钟
_last_full_reconcile_at: float = 0.0  # monotonic 时间戳；0=进程启动后首轮即对账


def _should_run_full_reconcile() -> bool:
    """距上次全量对账是否已超过间隔（进程启动后首轮返回 True）。"""
    global _last_full_reconcile_at
    now = time.monotonic()
    if now - _last_full_reconcile_at < _MIRROR_FULL_RECONCILE_INTERVAL_SECONDS:
        return False
    _last_full_reconcile_at = now
    return True


async def _run_scheduled_mirror_reconcile() -> None:
    """物资目录镜像同步（1 分钟）：清 dirty 三值队列；每 30 分钟全量对账兜底。

    平台→Bitable 单向；软删/停用行的镜像清理由全量对账承担（无即时删钩子）。
    HARDWARE_MIRROR_BASE_TOKEN/TABLE_ID 清空或仓储凭证缺失时自空转。
    """
    from app.modules.warehouse.hardware import mirror_sync

    full = _should_run_full_reconcile()
    stats: dict[str, int] = {}
    async with async_session_factory() as session:
        dirty = mirror_sync.take_dirty_ids()
        if dirty:
            refreshed = await mirror_sync.refresh_stock_values(session, sorted(dirty))
            if refreshed:
                logger.info("五金镜像三值已刷: %d 行", refreshed)
        if full:
            stats = await mirror_sync.reconcile_mirror(session)
            await session.commit()
    if stats.get("created") or stats.get("updated") or stats.get("deleted"):
        logger.info("五金物资目录镜像对账: %s", stats)


HARDWARE_MIRROR_RECONCILE_TASK = TaskDefinition(
    name="warehouse.hardware_mirror_reconcile",
    schedule=ScheduleConfig(strategy=ScheduleStrategy.INTERVAL, interval_seconds=60),
    coro=_run_scheduled_mirror_reconcile,
    timeout_seconds=600,
    module="warehouse",
)


async def _run_scheduled_monthly_plan() -> None:
    """每月 25 日 09:00 生成次月计划草案（P7 公式+AI 注释；同月幂等）。

    superagent hardware_plan_draft 执行器（M6）复用同一 service——
    SUPERAGENT_ENABLED=false 时本任务为主通道，功能不受损。
    """
    from app.modules.warehouse.hardware import planning as pl

    async with async_session_factory() as session:
        plan = await pl.generate_monthly_plan(session, pl.next_month())
        await session.commit()
    logger.info("五金月度计划草案已生成: %s", plan.plan_month)


HARDWARE_MONTHLY_PLAN_TASK = TaskDefinition(
    name="warehouse.hardware_monthly_plan",
    schedule=ScheduleConfig(
        strategy=ScheduleStrategy.CRON,
        expression="0 9 25 * *",
        timezone="Asia/Shanghai",
    ),
    coro=_run_scheduled_monthly_plan,
    timeout_seconds=600,
    module="warehouse",
)


async def _run_scheduled_stale_scan() -> None:
    """每季首月 1 日 09:00 呆滞扫描（连续 91 天无 outbound 且有库存）→ 清单卡推送。"""
    from app.modules.warehouse.hardware import planning as pl
    from app.modules.warehouse.push_center.events import fire_push_event

    async with async_session_factory() as session:
        stale = await pl.scan_stale_materials(session)
        if stale:
            try:
                await fire_push_event(
                    session,
                    "hardware_stale_list",
                    {"count": len(stale), "items": stale[:20]},
                )
                await session.commit()
            except Exception:  # noqa: BLE001
                logger.exception("呆滞清单卡推送失败（不影响扫描）")
    if stale:
        logger.info("五金呆滞扫描: %d 项（清单卡已推送）", len(stale))


HARDWARE_STALE_SCAN_TASK = TaskDefinition(
    name="warehouse.hardware_stale_scan",
    schedule=ScheduleConfig(
        strategy=ScheduleStrategy.CRON,
        expression="0 9 1 1,4,7,10 *",
        timezone="Asia/Shanghai",
    ),
    coro=_run_scheduled_stale_scan,
    timeout_seconds=600,
    module="warehouse",
)


async def _run_scheduled_env_remind() -> None:
    """每日 17:00 温湿度日检提醒（当天未填才推，幂等）。"""
    from app.modules.warehouse.hardware.models import HardwareEnvLog
    from app.modules.warehouse.push_center.events import fire_push_event

    today = datetime.now(CN_TZ).date()
    async with async_session_factory() as session:
        filled = await session.scalar(
            select(HardwareEnvLog.id).where(
                HardwareEnvLog.log_date == today,
                HardwareEnvLog.is_deleted.is_(False),
            )
        )
        if filled is None:
            try:
                await fire_push_event(
                    session,
                    "hardware_env_remind",
                    {"date": today.isoformat()},
                )
                await session.commit()
            except Exception:  # noqa: BLE001
                logger.exception("温湿度提醒推送失败")


HARDWARE_ENV_REMIND_TASK = TaskDefinition(
    name="warehouse.hardware_env_remind",
    # 2026-11-06 菜单改造：温湿度日检页面下线（/warehouse/hardware/daily 301），
    # 提醒卡片无落地页，任务随之停用；历史填报数据保留，恢复页面时改回 True 即可。
    enabled=False,
    schedule=ScheduleConfig(
        strategy=ScheduleStrategy.FIXED_TIME,
        time_of_day="17:00",
        timezone="Asia/Shanghai",
    ),
    coro=_run_scheduled_env_remind,
    timeout_seconds=120,
    module="warehouse",
)

async def _run_scheduled_usage_sync() -> None:
    """每日 06:00 月度用量管控表回填（当月+上月，月初自然定格上月）。

    月需求量=物资清单基线，实际用量=领用出库流水聚合；行 upsert 幂等，
    处置状态/备注人工列不触碰。HARDWARE_USAGE_TABLE_ID 未配置自空转。
    """
    from app.modules.warehouse.hardware.usage_control import run_usage_sync

    await run_usage_sync()


HARDWARE_USAGE_SYNC_TASK = TaskDefinition(
    name="warehouse.hardware_usage_sync",
    schedule=ScheduleConfig(
        strategy=ScheduleStrategy.FIXED_TIME,
        time_of_day="06:00",
        timezone="Asia/Shanghai",
    ),
    coro=_run_scheduled_usage_sync,
    timeout_seconds=600,
    module="warehouse",
)


_HARDWARE_TASKS = (
    HARDWARE_APPROVAL_POLL_TASK,
    HARDWARE_APPROVAL_RECONCILE_TASK,
    HARDWARE_MIRROR_RECONCILE_TASK,
    HARDWARE_MONTHLY_PLAN_TASK,
    HARDWARE_STALE_SCAN_TASK,
    HARDWARE_ENV_REMIND_TASK,
    HARDWARE_USAGE_SYNC_TASK,
)


def register_hardware_tasks(registry) -> None:
    """main.py lifespan 一行注册（safety 批量注册同款）。

    M6 起一并挂 superagent 桥（kind/executor 注册幂等；SUPERAGENT_ENABLED
    总开关与 per-source enabled 沿用底座闸，默认 false）。
    """
    from app.modules.warehouse.hardware.superagent.bridge import (
        register_hardware_superagent,
    )

    register_hardware_superagent()
    for task in _HARDWARE_TASKS:
        registry.register_task(task)
