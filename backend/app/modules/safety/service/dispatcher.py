"""调度器：定时把「该做的事」推进一轮，也是收件箱里失败回调的重试入口。

一轮按固定顺序走各个步骤：补正回填 → 给新档案开通查看权限 → 发到期的卡 → 排待补正卡 →
同步中转表 → 重试失败的回调。一步出错只记日志、不影响后面的步骤。
进程内同一时刻只跑一轮：上一轮没结束就不再开新一轮。
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass
from datetime import datetime
from typing import Protocol

from app.core.database import async_session_factory
from app.core.time import now
from app.modules.safety.feishu.bitable_client import BitableClient
from app.modules.safety.service import (
    card_actions,
    exam_config,
    exam_fetch,
    exam_flow,
    resp_capture,
    resp_flow,
    resp_freeze,
    resp_reminders,
    sign_capture,
    sign_flow,
)
from app.modules.safety.service.base_access import AccessStats, grant_pending_access
from app.modules.safety.service.card_events import EventProcessor, retry_failed_events
from app.modules.safety.service.card_sender import CardSender, SendStats
from app.modules.safety.service.config import load_settings
from app.modules.safety.service.correction_cards import (
    CorrectionStats,
    queue_correction_cards,
)
from app.modules.safety.service.repair import RepairStats, repair_pending
from app.modules.safety.service.schedule_flow import promote_arrived_training
from app.modules.safety.service.transit_sync import SessionFactory, sync_pending

logger = logging.getLogger(__name__)

Clock = Callable[[], datetime]


@dataclass(slots=True)
class DispatchStats:
    """一轮调度的统计（接口与日志共用）；各步骤往里累加。"""

    events_retried: int = 0
    archives_repaired: int = 0
    levels_promoted: int = 0
    cards_sent: int = 0
    cards_unreachable: int = 0
    cards_retrying: int = 0
    cards_failed: int = 0
    cards_lost: int = 0
    cards_deferred: int = 0
    welcome_backfilled: int = 0
    correction_cards: int = 0
    skipped_reason: str = ""
    access_granted: int = 0
    access_failed: int = 0
    access_exhausted: int = 0
    transit_synced: int = 0
    transit_failed: int = 0
    transit_breaker_tripped: bool = False
    exam_papers_pulled: int = 0
    exam_scored: int = 0
    exam_passed: int = 0
    exam_failed: int = 0
    exam_fetch_errors: int = 0
    exam_fetch_skipped_reason: str = ""
    exam_retakes_scheduled: int = 0
    sign_points_opened: int = 0
    sign_rows_built: int = 0
    sign_cards_queued: int = 0
    sign_failed: int = 0
    sign_exhausted: int = 0
    sign_breaker_tripped: bool = False
    sign_checked: int = 0
    sign_captured: int = 0
    sign_returned: int = 0
    sign_mismatched: int = 0
    sign_levels_completed: int = 0
    sign_work_certs_signed: int = 0
    sign_errors: int = 0
    sign_capture_breaker: bool = False
    sign_watch_date_updates: int = 0
    sign_watch_mismatches: int = 0
    resp_rows_built: int = 0
    resp_cards_queued: int = 0
    resp_failed: int = 0
    resp_exhausted: int = 0
    resp_breaker_tripped: bool = False
    resp_checked: int = 0
    resp_captured: int = 0
    resp_returned: int = 0
    resp_mismatched: int = 0
    resp_errors: int = 0
    resp_capture_breaker: bool = False
    resp_frozen: int = 0
    resp_freeze_failed: int = 0
    resp_reminded: int = 0
    resp_annual_created: int = 0
    resp_annual_notified: int = 0

    def as_dict(self) -> dict[str, object]:
        return asdict(self)

    def add_capture(self, capture: sign_capture.CaptureStats) -> None:
        """把一轮取证的统计累加进来。"""
        self.sign_checked += capture.checked
        self.sign_captured += capture.captured
        self.sign_returned += capture.returned
        self.sign_mismatched += capture.mismatched
        self.sign_levels_completed += capture.levels_completed
        self.sign_work_certs_signed += capture.work_certs_signed
        self.sign_errors += capture.errors
        self.sign_capture_breaker = capture.breaker_tripped
        self.sign_watch_date_updates += capture.watch_date_updates
        self.sign_watch_mismatches += capture.watch_mismatches

    def add_sign(self, sign: sign_flow.SignBuildStats) -> None:
        """把一轮建签字行的统计累加进来。"""
        self.sign_points_opened += sign.points_opened
        self.sign_rows_built += sign.rows_built
        self.sign_cards_queued += sign.cards_queued
        self.sign_failed += sign.failed
        self.sign_exhausted += sign.exhausted
        self.sign_breaker_tripped = sign.breaker_tripped

    def add_resp(self, resp: resp_flow.RespBuildStats) -> None:
        """把一轮责任书建行的统计累加进来。"""
        self.resp_rows_built += resp.rows_built
        self.resp_cards_queued += resp.cards_queued
        self.resp_failed += resp.failed
        self.resp_exhausted += resp.exhausted
        self.resp_breaker_tripped = resp.breaker_tripped

    def add_resp_capture(self, capture: resp_capture.RespCaptureStats) -> None:
        """把一轮责任书取证的统计累加进来。"""
        self.resp_checked += capture.checked
        self.resp_captured += capture.captured
        self.resp_returned += capture.returned
        self.resp_mismatched += capture.mismatched
        self.resp_errors += capture.errors
        self.resp_capture_breaker = capture.breaker_tripped

    def add_send(self, send: SendStats) -> None:
        """把一轮发卡的统计累加进来。"""
        self.cards_sent += send.sent
        self.cards_unreachable += send.unreachable
        self.cards_retrying += send.retrying
        self.cards_failed += send.failed
        self.cards_lost += send.lost
        self.cards_deferred += send.deferred
        self.welcome_backfilled += send.backfilled
        self.skipped_reason = send.skipped_reason

    def add_access(self, access: AccessStats) -> None:
        """把一轮授权的统计累加进来。"""
        self.access_granted = access.granted
        self.access_failed = access.failed
        self.access_exhausted = access.exhausted

    def add_fetch(self, fetch: exam_fetch.FetchStats) -> None:
        """把一轮取分的统计累加进来。"""
        self.exam_papers_pulled += fetch.papers_pulled
        self.exam_scored += fetch.scored
        self.exam_passed += fetch.passed
        self.exam_failed += fetch.failed
        self.exam_fetch_errors += fetch.errors
        self.exam_fetch_skipped_reason = fetch.skipped_reason

    def anything_done(self) -> bool:
        """这一轮有没有动静；「整轮跳过」不算（定时任务据此决定记不记日志）。"""
        return any(value for name, value in asdict(self).items() if name != "skipped_reason")


class DispatchAlreadyRunningError(RuntimeError):
    """上一轮调度还没跑完。"""


class RoundRunner(Protocol):
    """能跑一轮的东西（调度器；定时任务与接口测试中也可以是替身）。"""

    async def run(self) -> DispatchStats: ...


class Sender(Protocol):
    """一轮发卡（CardSender；测试中可以是替身）。"""

    async def run(self) -> SendStats: ...


Step = Callable[[DispatchStats], Awaitable[None]]


class Dispatcher:
    """调度器：按固定顺序推进一轮，同一时刻只跑一轮。"""

    def __init__(
        self,
        sessions: SessionFactory,
        *,
        processor: EventProcessor = card_actions.process_card_action,
        sender: Sender | None = None,
        transit: BitableClient | None = None,
        access: BitableClient | None = None,
        resp: BitableClient | None = None,
        clock: Clock = now,
    ) -> None:
        self._sessions = sessions
        self._processor = processor
        self._sender = sender  # 缺省每轮现建一个（按 Settings 凭证取共享客户端）
        self._transit = transit  # 缺省由同步逻辑按 Settings 凭证取共享客户端
        self._access = access  # 缺省由授权逻辑按 Settings 凭证取共享客户端
        self._resp = resp  # 缺省由责任书建行逻辑按 Settings 凭证取共享客户端
        self._clock = clock
        self._lock = asyncio.Lock()
        #: 正在跑的那一轮结束时被 set；没有轮次在跑时为 None
        self._idle: asyncio.Event | None = None
        self._kicked: asyncio.Task[None] | None = None

    @property
    def running(self) -> bool:
        return self._lock.locked()

    async def run(self) -> DispatchStats:
        """跑一轮；上一轮还没结束时抛 DispatchAlreadyRunningError。"""
        # 检查与加锁之间没有 await，单线程事件循环下不会被插队
        if self._lock.locked():
            raise DispatchAlreadyRunningError("上一轮调度还在进行")
        async with self._lock:
            idle = asyncio.Event()
            self._idle = idle
            try:
                stats = DispatchStats()
                for step in self._steps():
                    try:
                        await step(stats)
                    except Exception:  # noqa: BLE001 — 一步出错不能拖垮整轮
                        logger.exception("safety 调度步骤 %s 出错", step.__name__)
                return stats
            finally:
                self._idle = None
                idle.set()

    def kick(self) -> None:
        """立刻异步跑一轮（按钮回调处理完之后调），让下一张卡马上发出。

        上一轮还没结束就等它结束再跑；已经有排着的就不重复排。定时任务是兜底。
        """
        if self._kicked is not None and not self._kicked.done():
            return
        self._kicked = asyncio.create_task(self._run_kicked())

    async def wait_kicked(self) -> None:
        """等触发的那一轮跑完（测试与优雅退出用）；没触发过就立即返回。"""
        if self._kicked is not None:
            await self._kicked

    async def _run_kicked(self) -> None:
        try:
            while True:
                idle = self._idle
                if idle is not None:
                    await idle.wait()
                try:
                    await self.run()
                except DispatchAlreadyRunningError:
                    continue  # 刚被别的入口（定时任务、手动接口）抢先：等它结束再来
                return
        except Exception:  # noqa: BLE001 — 后台触发，不能把异常漏到事件循环
            logger.exception("safety 卡片回调触发的调度出错")

    def _steps(self) -> tuple[Step, ...]:
        """一轮的步骤，按执行顺序排列。

        M4 起取分排在发卡之前、建签字行紧随其后：这一轮取到的合格成绩，这一轮
        就把签字行建出来、签字卡排进队列；发卡一步把这一轮新排的卡一起送出。
        M6 起确认过的级次在发卡前到点升级「培训中」（卡片的形态跟着级次状态走）。
        safety-resp 起责任书建行也排在发卡之前：这一轮建好的行、授好的权、排的
        签署卡，这一轮就送出去（开关关着时该步空转）；取证与固化紧跟发卡之后：
        工人这一轮签的字这一轮就取证、固化（设计文档 §5.5「单条取证即固化」）。
        每周催办与年度自动发起放在 resp 步骤组的末尾：新发起的任务与催办重排的
        卡，下一轮建行/发送步骤自然接手（当天已跑标记防重，设置可运行时改）。
        """
        return (
            self._repair_archives,
            self._promote_schedules,
            self._grant_access,
            self._fetch_scores,
            self._build_sign_rows,
            self._build_resp_rows,
            self._send_cards,
            self._capture_resp_signatures,
            self._freeze_resp,
            self._resp_weekly_reminder,
            self._capture_signatures,
            self._schedule_retakes,
            self._queue_corrections,
            self._sync_transit,
            self._retry_failed_events,
        )

    async def _capture_resp_signatures(self, stats: DispatchStats) -> None:
        """轮询责任书签字表取证：下载存图、三道校验、退回或放行（resp_enabled 关着时整步空转）。"""
        stats.add_resp_capture(
            await resp_capture.capture_resp_signatures(
                self._sessions, client=self._resp, clock=self._clock
            )
        )

    async def _freeze_resp(self, stats: DispatchStats) -> None:
        """把已取证的责任书记录固化（resp_enabled 关着时整步空转；失败留 error 重试轮再试）。"""
        async with self._sessions() as db:
            settings = await load_settings(db)
            if not settings.resp_enabled:
                return
            frozen, failed = await resp_freeze.freeze_pending_resp_signatures(
                db, at=self._clock(), settings=settings, client=self._resp
            )
            await db.commit()
        stats.resp_frozen += frozen
        stats.resp_freeze_failed += failed

    async def _resp_weekly_reminder(self, stats: DispatchStats) -> None:
        """每周自动催办＋年度任务定时自动发起（resp_enabled 关着时整步空转）。

        当天已跑标记（resp.reminder_last_run_date）防重；年度发起后给待补正卡
        收件人排通知卡，催办重排的签署卡走下一轮发卡步骤送出。
        """
        result = await resp_reminders.run_scheduled_reminders(
            self._sessions, clock=self._clock
        )
        stats.resp_reminded += result.reminded
        stats.resp_annual_created += result.annual_created
        stats.resp_annual_notified += result.annual_notified

    async def _build_resp_rows(self, stats: DispatchStats) -> None:
        """责任书建行、授权、排签署卡（resp_enabled 关着时整步空转）。"""
        stats.add_resp(
            await resp_flow.build_resp_rows(self._sessions, client=self._resp, clock=self._clock)
        )

    async def _build_sign_rows(self, stats: DispatchStats) -> None:
        """签字点建行、授权、排签字卡（推送开关关着时不授权不排卡）。"""
        stats.add_sign(
            await sign_flow.build_sign_rows(
                self._sessions, client=self._access, clock=self._clock
            )
        )

    async def _capture_signatures(self, stats: DispatchStats) -> None:
        """轮询签字表取证：下载存图、三道校验、退回或放行（签字表未配置时整步跳过）。"""
        stats.add_capture(
            await sign_capture.capture_signatures(
                self._sessions, client=self._access, clock=self._clock
            )
        )

    async def _repair_archives(self, stats: DispatchStats) -> None:
        """配置或账号后来补齐了的档案，自动回填（只读平台这一侧，不动飞书）。
        排在最前面：这一轮接着发的卡就能发给对的人。"""
        repair: RepairStats = await repair_pending(self._sessions)
        stats.archives_repaired = repair.repaired

    async def _promote_schedules(self, stats: DispatchStats) -> None:
        """确认过的级次到点了进「培训中」（M6：培训师提前确认的，起始日到达自动开工）。"""
        stats.levels_promoted = await promote_arrived_training(self._sessions, at=self._clock())

    async def _grant_access(self, stats: DispatchStats) -> None:
        """给还没授权的档案开通「只看本人那一行」，排在做权限初始化之后的欢迎卡才带得上链接
        （推送开关关着、或没做权限初始化时整步跳过）。"""
        stats.add_access(await grant_pending_access(self._sessions, client=self._access))

    async def _send_cards(self, stats: DispatchStats) -> None:
        """发到期的卡（推送开关关着时整步跳过）。"""
        sender = self._sender or CardSender(self._sessions, clock=self._clock)
        stats.add_send(await sender.run())

    async def _fetch_scores(self, stats: DispatchStats) -> None:
        """按卷增量拉答卷、按 token 对号落分（问卷星未配置时整步跳过）。"""
        fetcher = exam_fetch.ScoreFetcher(
            self._sessions, client=exam_config.open_wjx_client(), clock=self._clock
        )
        fetched = await fetcher.run()
        stats.add_fetch(fetched)
        # 运行状态键：出错时刻给跟进轮的「取分链路异常」情形用（成功清掉、跳过不动）
        await exam_fetch.track_fetch_error(self._sessions, fetched, now_fn=self._clock)

    async def _schedule_retakes(self, stats: DispatchStats) -> None:
        """把冷却已到的「待补考」场次安排补考（次数用完的转人工，不在这里）。"""
        stats.exam_retakes_scheduled = await exam_flow.schedule_due_retakes(
            self._sessions, clock=self._clock
        )

    async def _queue_corrections(self, stats: DispatchStats) -> None:
        """把该提醒安环科的待补正卡排进出口表（排在发卡之后：这一轮刚发现发不出去的也算）。"""
        corrections: CorrectionStats = await queue_correction_cards(self._sessions)
        stats.correction_cards = corrections.queued

    async def _sync_transit(self, stats: DispatchStats) -> None:
        """把没同步过、或同步过后又有变化的档案写进中转表。"""
        transit = await sync_pending(self._sessions, client=self._transit)
        stats.transit_synced = transit.synced
        stats.transit_failed = transit.failed
        stats.transit_breaker_tripped = transit.breaker_tripped

    async def _retry_failed_events(self, stats: DispatchStats) -> None:
        """重试处理失败、退避已到的卡片回调。"""
        stats.events_retried = await retry_failed_events(
            self._sessions, processor=self._processor, clock=self._clock
        )


#: 进程内共用一个调度器（锁要跨请求、跨定时任务生效）
card_dispatcher = Dispatcher(async_session_factory)
