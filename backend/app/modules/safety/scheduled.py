"""安全模块的定时任务。

- 自动建档扫描：每 15 分钟一轮，发现人事台账里尚无三级档案的新员工并建档。
- 卡片调度：每 2 分钟一轮，发送到期的卡、同步中转表、重试失败的回调等。
两个任务都无条件注册，运行时读数据库配置决定做多少，无需环境变量开关。
"""

from __future__ import annotations

import logging

from app.modules.safety.service.archive_scan import (
    ArchiveScanner,
    ScanAlreadyRunningError,
    ScanStats,
    scanner,
)
from app.modules.safety.service.dispatcher import (
    DispatchAlreadyRunningError,
    RoundRunner,
    card_dispatcher,
)
from app.platform.scheduler import ScheduleConfig, ScheduleStrategy, TaskDefinition

logger = logging.getLogger(__name__)

SCAN_INTERVAL_SECONDS = 900
SCAN_TASK_NAME = "safety.archive.auto_scan"
DISPATCH_INTERVAL_SECONDS = 120
DISPATCH_TASK_NAME = "safety.cards.dispatch"


async def run_scheduled_scan(target: ArchiveScanner = scanner) -> None:
    """定时一轮扫描；上一轮还没跑完时静默跳过本轮。"""
    try:
        stats = await target.run()
    except ScanAlreadyRunningError:
        logger.info("safety 建档扫描：上一轮仍在进行，跳过本轮")
        return
    _log_stats(stats)


def _log_stats(stats: ScanStats) -> None:
    if not stats.enabled:
        logger.debug("safety 建档扫描未启用：%s", stats.skipped_reason)
        return
    if stats.built or stats.failed or stats.duplicates:
        logger.info("safety 建档扫描完成：%s", stats.as_dict())


async def run_scheduled_dispatch(target: RoundRunner = card_dispatcher) -> None:
    """定时一轮调度；上一轮还没跑完时静默跳过本轮。"""
    try:
        stats = await target.run()
    except DispatchAlreadyRunningError:
        logger.info("safety 卡片调度：上一轮仍在进行，跳过本轮")
        return
    if stats.anything_done():
        logger.info("safety 卡片调度完成：%s", stats.as_dict())
    elif stats.skipped_reason:
        logger.debug("safety 卡片调度未发卡：%s", stats.skipped_reason)


ARCHIVE_SCAN_TASK = TaskDefinition(
    name=SCAN_TASK_NAME,
    schedule=ScheduleConfig(
        strategy=ScheduleStrategy.INTERVAL,
        interval_seconds=SCAN_INTERVAL_SECONDS,
    ),
    coro=run_scheduled_scan,
    timeout_seconds=600,
    module="safety",
)

CARD_DISPATCH_TASK = TaskDefinition(
    name=DISPATCH_TASK_NAME,
    schedule=ScheduleConfig(
        strategy=ScheduleStrategy.INTERVAL,
        interval_seconds=DISPATCH_INTERVAL_SECONDS,
    ),
    coro=run_scheduled_dispatch,
    timeout_seconds=300,
    module="safety",
)
