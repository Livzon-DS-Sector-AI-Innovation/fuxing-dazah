"""安全模块的定时任务。

自动建档扫描：每 15 分钟一轮，发现人事台账里尚无三级档案的新员工并建档。
任务无条件注册，运行时读数据库配置决定是否执行，无需环境变量开关。
"""

from __future__ import annotations

import logging

from app.modules.safety.service.archive_scan import (
    ArchiveScanner,
    ScanAlreadyRunningError,
    ScanStats,
    scanner,
)
from app.platform.scheduler import ScheduleConfig, ScheduleStrategy, TaskDefinition

logger = logging.getLogger(__name__)

SCAN_INTERVAL_SECONDS = 900
SCAN_TASK_NAME = "safety.archive.auto_scan"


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
