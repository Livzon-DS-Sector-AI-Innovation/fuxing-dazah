"""安全模块的定时任务。

- 自动建档扫描：每 15 分钟一轮，发现人事台账里尚无三级档案的新员工并建档。
- 卡片调度：每 2 分钟一轮，发送到期的卡、同步中转表、重试失败的回调等。
- 跟进轮（M5）：每 5 分钟醒一次，读设置判断「今天到点没有、跑过没有」。
任务都无条件注册，运行时读数据库配置决定做多少，无需环境变量开关。
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import datetime
from typing import TYPE_CHECKING, Any

from app.core.time import now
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
from app.modules.safety.service.transit_sync import SessionFactory
from app.platform.scheduler import ScheduleConfig, ScheduleStrategy, TaskDefinition

if TYPE_CHECKING:
    from app.modules.safety.service.followup import FollowupRoundStats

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

FOLLOWUP_INTERVAL_SECONDS = 300
FOLLOWUP_TASK_NAME = "safety.followup.scan"


async def run_scheduled_followup(
    *,
    sessions: SessionFactory | None = None,
    clock: Callable[[], datetime] | None = None,
) -> None:
    """定时跟进：每几分钟醒一次，读设置判断「今天到点没有、今天跑过没有」。

    时刻是运行时可改的设置项，平台调度只在注册时定时刻——所以用短间隔任务加
    这两个判断。手动触发（POST /followup/run）不走这里的到点判断，重复间隔的
    闸在发送器里，同一天手动跑也不会重复催同一个人。会话工厂与时钟可注入（测试
    用回滚会话；不注入时用应用的全局工厂与真实时钟）。
    """
    from app.core.database import async_session_factory
    from app.modules.safety import repository
    from app.modules.safety.service.config import (
        KEY_FOLLOWUP_LAST_RUN_DATE,
        load_settings,
    )
    from app.modules.safety.service.followup import (
        FollowupAlreadyRunningError,
        run_followup_round,
    )

    sessions = sessions or async_session_factory
    moment_fn = clock or now
    moment = moment_fn()
    async with sessions() as db:
        settings = await load_settings(db)
        if moment.time() < settings.followup_daily_time:
            logger.debug(
                "safety 跟进轮未到点（设置 %s）", settings.followup_daily_time.strftime("%H:%M")
            )
            return
        if settings.followup_last_run_date == moment.date().isoformat():
            logger.debug("safety 跟进轮今天已跑过")
            return
    try:
        stats = await run_followup_round(sessions, clock=moment_fn)
    except FollowupAlreadyRunningError:
        logger.info("safety 跟进轮：上一轮仍在进行，跳过本轮")
        return
    if not stats.skipped_reason:
        async with sessions() as db:
            await repository.upsert_raw_settings(
                db, {KEY_FOLLOWUP_LAST_RUN_DATE: moment.date().isoformat()}
            )
            await db.commit()
    _log_followup_stats(stats)


def _log_followup_stats(stats: FollowupRoundStats) -> None:
    if stats.skipped_reason:
        logger.debug("safety 跟进轮跳过：%s", stats.skipped_reason)
        return
    if stats.reminders_sent or stats.global_reminders or stats.stalled_marked:
        logger.info("safety 跟进轮完成：%s", stats.as_dict())


FOLLOWUP_SCAN_TASK = TaskDefinition(
    name=FOLLOWUP_TASK_NAME,
    schedule=ScheduleConfig(
        strategy=ScheduleStrategy.INTERVAL,
        interval_seconds=FOLLOWUP_INTERVAL_SECONDS,
    ),
    coro=run_scheduled_followup,
    timeout_seconds=600,
    module="safety",
)


# ── 归档固化的每日时间戳锚定 ──
FREEZE_ANCHOR_INTERVAL_SECONDS = 300
FREEZE_ANCHOR_TASK_NAME = "safety.sign.freeze_anchor"


async def run_scheduled_freeze_anchor(
    *,
    sessions: SessionFactory | None = None,
    clock: Callable[[], datetime] | None = None,
    stamper_factory: Callable[[str], Any] | None = None,
) -> None:
    """定时锚定：每几分钟醒一次，读设置判断「到点没有、今天跑过没有」。

    链头哈希送配置的 TSA 换 RFC3161 凭证、落 day_anchored 事件；TSA 失败不写
    已跑标记，当天内下一轮自动重试。固化开关没开、TSA 地址没配时整轮跳过。
    会话工厂、时钟与 TSA 工厂可注入（测试用回滚会话与离线假 TSA；不注入时用
    应用全局工厂、真实时钟与真实 HTTP 客户端）。
    """
    from app.core.database import async_session_factory
    from app.modules.safety import repository
    from app.modules.safety.service.archive_freeze import run_daily_anchor
    from app.modules.safety.service.config import (
        KEY_FREEZE_LAST_RUN_DATE,
        load_settings,
    )

    sessions = sessions or async_session_factory
    moment_fn = clock or now
    moment = moment_fn()
    async with sessions() as db:
        settings = await load_settings(db)
        if not settings.freeze_enabled or not settings.freeze_tsa_url:
            logger.debug("safety 每日锚定未启用（固化开关或 TSA 地址未配）")
            return
        if moment.time() < settings.freeze_daily_time:
            logger.debug(
                "safety 每日锚定未到点（设置 %s）",
                settings.freeze_daily_time.strftime("%H:%M"),
            )
            return
        if settings.freeze_last_run_date == moment.date().isoformat():
            logger.debug("safety 每日锚定今天已跑过")
            return
    anchored = await run_daily_anchor(
        sessions, settings=settings, stamper_factory=stamper_factory
    )
    if anchored:
        async with sessions() as db:
            await repository.upsert_raw_settings(
                db, {KEY_FREEZE_LAST_RUN_DATE: moment.date().isoformat()}
            )
            await db.commit()


FREEZE_ANCHOR_TASK = TaskDefinition(
    name=FREEZE_ANCHOR_TASK_NAME,
    schedule=ScheduleConfig(
        strategy=ScheduleStrategy.INTERVAL,
        interval_seconds=FREEZE_ANCHOR_INTERVAL_SECONDS,
    ),
    coro=run_scheduled_freeze_anchor,
    timeout_seconds=300,
    module="safety",
)


# ── 媒体处理（L1 在线学习）──
MEDIA_PROCESS_INTERVAL_SECONDS = 30
MEDIA_PROCESS_TASK_NAME = "safety.learn.media.process"


async def run_scheduled_media_process() -> None:
    """定时一轮媒体处理：认领一个交给后台任务，协程本身不等处理完。

    平台调度器超时会取消协程——真正的转码在后台任务里，这里只护认领。
    会话工厂与时钟可注入（``media_processor`` 构造参数，测试用假件）。
    """
    from app.modules.safety.service.learn_media_process import (
        RoundAlreadyRunningError,
        media_processor,
    )

    try:
        stats = await media_processor.run_round()
    except RoundAlreadyRunningError:
        logger.info("safety 媒体处理：上一轮认领仍在进行，跳过本轮")
        return
    if stats.claimed:
        logger.info("safety 媒体处理：认领并已交后台任务 %s", stats.as_dict())


MEDIA_PROCESS_TASK = TaskDefinition(
    name=MEDIA_PROCESS_TASK_NAME,
    schedule=ScheduleConfig(
        strategy=ScheduleStrategy.INTERVAL,
        interval_seconds=MEDIA_PROCESS_INTERVAL_SECONDS,
    ),
    coro=run_scheduled_media_process,
    timeout_seconds=60,
    module="safety",
)
