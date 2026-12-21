"""发卡发送器：按出口表把到期的卡发给对的人（调度器每轮调一次）。

- 推送开关（push.enabled）是发卡总开关：关着时一张都不发，出口表照常入队；打开后
  排队中的卡发出，并给灰度部门里没有欢迎卡记录的档案补建欢迎卡。
- 收件人在发送时按档案当下的账号解析：没有账号、或飞书回「账号不存在」都标「无法触达」，
  不消耗重试次数，每 15 分钟再看一次；员工联系不上不影响培训师一侧。
- 其它失败按退避间隔重试，用尽标「失败」；请求发出后结果不明标「丢失」，不自动重发。
- 欢迎卡受静默时段约束；档案的部门已移出灰度名单的卡继续排队。
- 任务卡送达后该级「待启动 → 待约课」并留痕（系统）。

发卡不幂等：调用飞书之前先把出口行改成「发送中」并提交，结果再按行记账。
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from datetime import time as dtime
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppException
from app.core.time import APP_TZ, now
from app.modules.safety import repository
from app.modules.safety.constants import (
    AUDIENCE_EMPLOYEE,
    CARD_EXAM_INVITE,
    CARD_LEARN_TASK,
    CARD_NAMES,
    CARD_RESP_NOTICE,
    CARD_RESP_RETURNED,
    CARD_RESP_SIGN,
    CARD_WELCOME,
    DELIVERY_FAILED,
    DELIVERY_LOST,
    DELIVERY_PENDING,
    DELIVERY_SENT,
    DELIVERY_UNREACHABLE,
    EMPLOYEE_CARD_TYPES,
    MAX_SEND_ATTEMPTS,
    PUSH_OFF_REASON,
    SEND_CLAIM_TIMEOUT,
    SEND_RETRY_BACKOFF,
    UNKNOWN_USER_CODE,
    UNREACHABLE_RECHECK_INTERVAL,
    UNREACHED_DELIVERY_STATUSES,
)
from app.modules.safety.feishu.card_client import CardClient, open_card_client
from app.modules.safety.feishu.client import FeishuError
from app.modules.safety.models import CardDelivery, TrainingArchive
from app.modules.safety.service import learn_gate
from app.modules.safety.service.card_builder import build_card, resolve_recipient
from app.modules.safety.service.config import SafetySettings, load_settings
from app.modules.safety.service.outbox import enqueue_card, welcome_key
from app.modules.safety.service.progress import (
    MANAGED_OVERALL_STATUSES,
    employee_can_open_archive,
    mark_exam_invite_delivered,
    refresh_overall_status,
)
from app.modules.safety.service.transit_sync import SessionFactory

logger = logging.getLogger(__name__)

Clock = Callable[[], datetime]

#: 一轮最多发多少张
MAX_SENDS_PER_ROUND = 200
#: 欢迎卡最多等多久让中转表那一行建好——建好才有「查看我的档案」的链接
WELCOME_LINK_WAIT = timedelta(hours=1)

NO_ACCOUNT_MESSAGE = "收件人没有飞书账号"
LOST_STUCK_MESSAGE = "发送结果不明：发卡途中进程中断，为避免重复发卡不自动重发"

#: 与档案无关的卡：参数在入队时快照、收件人在入队时就定好（发送时不需要档案）
NO_ARCHIVE_CARD_TYPES = (
    CARD_LEARN_TASK,
    CARD_RESP_SIGN,
    CARD_RESP_RETURNED,
    CARD_RESP_NOTICE,
)


@dataclass(slots=True)
class SendStats:
    """一轮发卡的统计。"""

    sent: int = 0  # 发出去了
    unreachable: int = 0  # 无法触达（没账号／账号不存在），等 15 分钟后复查
    retrying: int = 0  # 发送失败，等退避后重试
    failed: int = 0  # 重试用尽，标「失败」
    lost: int = 0  # 请求发出后结果不明，标「丢失」
    deferred: int = 0  # 静默时段、等中转表的行、部门不在灰度名单：继续排队
    backfilled: int = 0  # 本轮补建的欢迎卡
    #: 整轮没跑的原因（推送开关没开、没配凭证）
    skipped_reason: str = ""

    def as_dict(self) -> dict[str, object]:
        return asdict(self)


def quiet_deadline(start: dtime, end: dtime, moment: datetime) -> datetime | None:
    """时刻 moment 落在静默时段 [start, end) 内时返回时段结束的时刻，否则 None。

    start 晚于 end 表示跨夜（如 21:00–次日 09:00）；两个时刻相同＝不设静默时段。
    """
    if start == end:
        return None
    local = moment.astimezone(APP_TZ)
    clock = local.time().replace(tzinfo=None)
    if start < end:
        inside = start <= clock < end
        ends_today = True
    else:
        inside = clock >= start or clock < end
        ends_today = clock < end  # 前半夜落在时段里 → 明天结束；后半夜 → 今天结束
    if not inside:
        return None
    day = local.date() if ends_today else local.date() + timedelta(days=1)
    return datetime.combine(day, end, tzinfo=APP_TZ)


class CardSender:
    """按出口表发卡。每张卡各开各的会话、各自提交，一张卡出问题不影响其它卡。"""

    def __init__(
        self,
        sessions: SessionFactory,
        *,
        cards: CardClient | None = None,
        clock: Clock = now,
    ) -> None:
        self._sessions = sessions
        self._cards = cards  # 缺省按 Settings 凭证取共享客户端
        self._clock = clock

    async def run(self) -> SendStats:
        """跑一轮：补建欢迎卡 → 清理卡死在「发送中」的卡 → 发到期的卡。"""
        async with self._sessions() as db:
            settings = await load_settings(db)
        if not settings.push_enabled:
            return SendStats(skipped_reason=PUSH_OFF_REASON)
        cards = self._cards
        if cards is None:
            try:
                cards = open_card_client()
            except AppException as exc:  # 凭证缺失：不外呼，卡留在表里等
                return SendStats(skipped_reason=exc.message)

        stats = SendStats()
        await self._backfill_welcome_cards(settings, stats)
        await self._expire_stuck(stats)
        async with self._sessions() as db:
            due = await repository.list_card_deliveries_due(
                db, due_before=self._clock(), limit=MAX_SENDS_PER_ROUND
            )
            # 任务卡上的「线上必修课」进度行：一轮按档案批量取（L3-07）
            progress_lines: dict[UUID, dict[str, str]] = {}
            if settings.learn_gate_required:
                progress_lines = await learn_gate.card_progress_lines_for_archives(
                    db,
                    [delivery.archive_id for delivery in due if delivery.archive_id is not None],
                )
        for delivery in due:
            try:
                await self._send_one(cards, delivery.id, settings, stats, progress_lines)
            except Exception:  # noqa: BLE001 — 一张卡记账出错不能拖垮本轮
                logger.exception("safety 发卡记账出错：delivery_id=%s", delivery.id)
        return stats

    # ── 发一张 ──

    async def _send_one(
        self,
        cards: CardClient,
        delivery_id: UUID,
        settings: SafetySettings,
        stats: SendStats,
        progress_lines: dict[UUID, dict[str, str]] | None = None,
    ) -> None:
        moment = self._clock()
        recipient: str | None
        card: dict[str, Any]
        async with self._sessions() as db:
            delivery = await repository.get_card_delivery(db, delivery_id)
            # archive_id 可空（L2 学习任务卡没有档案）；无档案的卡在 build_card 里按
            # 卡型分支，这里只为「围着档案写的」既有卡型预取档案
            archive = (
                await repository.get_archive(db, delivery.archive_id)
                if delivery is not None and delivery.archive_id is not None
                else None
            )
            if delivery is None:
                return
            try:
                if delivery.card_type in NO_ARCHIVE_CARD_TYPES:
                    # 学习任务卡（L2）/责任书签署卡：收件人在入队时就定好。Q6 甲：与
                    # 其它卡一致——守静默时段；挂了档案的还要守灰度名单（建档即发卡，
                    # 深夜不扰人）
                    if archive is not None and archive.department not in settings.gray_departments:
                        stats.deferred += 1  # 部门已移出灰度名单：继续排队
                        return
                    until = quiet_deadline(settings.quiet_start, settings.quiet_end, moment)
                    if until is not None:
                        delivery.next_attempt_at = until
                        await db.commit()
                        stats.deferred += 1
                        return
                    card = build_card(delivery, None, [], settings)
                    recipient = delivery.recipient_feishu_user_id or None
                else:
                    if archive is None:
                        return
                    if archive.department not in settings.gray_departments:
                        stats.deferred += 1  # 部门已移出灰度名单：继续排队
                        return
                    if delivery.card_type == CARD_WELCOME:
                        if _waiting_for_transit_row(delivery, archive, settings, moment):
                            stats.deferred += 1
                            return
                        until = quiet_deadline(settings.quiet_start, settings.quiet_end, moment)
                        if until is not None:
                            delivery.next_attempt_at = until
                            await db.commit()
                            stats.deferred += 1
                            return
                    recipient = resolve_recipient(delivery, archive)
                    card = build_card(
                        delivery,
                        archive,
                        await repository.list_level_progress(db, archive.id),
                        settings,
                        learn_progress=(
                            (progress_lines or {}).get(archive.id, {}).get(delivery.level_code or "")
                            or None
                        ),
                    )
            except FeishuError as exc:
                # 生成不了这张卡（受众、类型、级次进度不对）：不外呼，按一次失败记账
                await self._record_failure(delivery_id, exc, stats)
                return
            if not recipient:
                delivery.status = DELIVERY_UNREACHABLE
                delivery.error = NO_ACCOUNT_MESSAGE
                delivery.next_attempt_at = moment + UNREACHABLE_RECHECK_INTERVAL
                if archive is not None:  # 学习任务卡没有档案可反映，状态在出口行上
                    await self._reflect_reach(db, delivery, archive, moment, unreachable=True)
                await db.commit()
                stats.unreachable += 1
                return
            # 先占住这张卡再调飞书：状态已经变了说明别的进程抢先，不再发
            claimed = await repository.claim_card_delivery(
                db, delivery.id, claimed_at=moment, recipient=recipient
            )
            await db.commit()
        if not claimed:
            return

        try:
            message_id = await cards.send_card(recipient, card)
        except FeishuError as exc:
            await self._record_failure(delivery_id, exc, stats)
        except Exception as exc:  # noqa: BLE001 — 请求发出去之后出的意外：结果不明，按丢失处理
            logger.exception("safety 发卡时出现意外错误：delivery_id=%s", delivery.id)
            unknown = FeishuError("发卡片消息", None, f"{type(exc).__name__}: {exc}")
            unknown.request_sent = True
            await self._record_failure(delivery_id, unknown, stats)
        else:
            await self._record_sent(delivery_id, message_id, stats)

    async def _record_sent(
        self, delivery_id: UUID, message_id: str, stats: SendStats
    ) -> None:
        moment = self._clock()
        async with self._sessions() as db:
            delivery = await repository.get_card_delivery(db, delivery_id)
            if delivery is None:
                return
            delivery.status = DELIVERY_SENT
            delivery.attempts += 1
            delivery.message_id = message_id
            delivery.sent_at = moment
            delivery.error = None
            delivery.next_attempt_at = None
            archive = (
                await repository.get_archive(db, delivery.archive_id)
                if delivery.archive_id is not None
                else None
            )
            if archive is not None:
                # M6：确定培训时间卡送达不改级次状态（建档即「待确认时间」，确认与否
                # 只看 trainer_confirmed_at）；考试邀请卡送达照旧置「待成绩回流」
                if delivery.card_type == CARD_EXAM_INVITE and delivery.level_code:
                    await mark_exam_invite_delivered(
                        db, archive, delivery.level_code, at=moment
                    )
                    await self._reflect_reach(db, delivery, archive, moment, unreachable=False)
                elif delivery.card_type in EMPLOYEE_CARD_TYPES:
                    await self._reflect_reach(db, delivery, archive, moment, unreachable=False)
            await db.commit()
        stats.sent += 1

    async def _record_failure(
        self, delivery_id: UUID, exc: FeishuError, stats: SendStats
    ) -> None:
        """发送失败：按原因决定标「丢失」「无法触达」，还是退避重试。"""
        moment = self._clock()
        async with self._sessions() as db:
            delivery = await repository.get_card_delivery(db, delivery_id)
            if delivery is None:
                return
            delivery.error = str(exc)
            if exc.request_sent:
                # 请求可能已经发出去了：再发就是重复发卡，只能人工重发
                delivery.status, delivery.next_attempt_at = DELIVERY_LOST, None
                delivery.attempts += 1
                stats.lost += 1
            elif exc.code == UNKNOWN_USER_CODE:
                # 账号不存在：不算一次发送尝试，15 分钟后再看账号补上没有
                delivery.status = DELIVERY_UNREACHABLE
                delivery.next_attempt_at = moment + UNREACHABLE_RECHECK_INTERVAL
                stats.unreachable += 1
            else:
                delivery.attempts += 1
                if delivery.attempts >= MAX_SEND_ATTEMPTS:
                    delivery.status, delivery.next_attempt_at = DELIVERY_FAILED, None
                    stats.failed += 1
                else:
                    delivery.status = DELIVERY_PENDING
                    delivery.next_attempt_at = moment + SEND_RETRY_BACKOFF[delivery.attempts - 1]
                    stats.retrying += 1
            archive = (
                await repository.get_archive(db, delivery.archive_id)
                if delivery.archive_id is not None
                else None
            )
            unreachable = delivery.status in UNREACHED_DELIVERY_STATUSES
            if archive is not None and unreachable:
                await self._reflect_reach(db, delivery, archive, moment, unreachable=True)
            await db.commit()

    async def _reflect_reach(
        self,
        db: AsyncSession,
        delivery: CardDelivery,
        archive: TrainingArchive,
        moment: datetime,
        *,
        unreachable: bool,
    ) -> None:
        """发给员工的卡触达不了、或后来又送达了：刷新总状态上的「触达失败」。"""
        if delivery.card_type not in EMPLOYEE_CARD_TYPES:
            return
        name = CARD_NAMES.get(delivery.card_type, delivery.card_type)
        reason = f"{name}无法触达" if unreachable else f"{name}已送达"
        levels = await repository.list_level_progress(db, archive.id)
        await refresh_overall_status(db, archive, levels, at=moment, reason=reason)

    # ── 一轮的前置 ──

    async def _backfill_welcome_cards(self, settings: SafetySettings, stats: SendStats) -> None:
        """灰度部门里还没有欢迎卡记录的档案补建欢迎卡（开关刚打开时给老档案补上）。"""
        async with self._sessions() as db:
            archives = await repository.list_archives_without_card(
                db,
                card_type=CARD_WELCOME,
                departments=settings.gray_departments,
                limit=MAX_SENDS_PER_ROUND,
                statuses=MANAGED_OVERALL_STATUSES,
            )
            created = 0
            for archive in archives:
                card = await enqueue_card(
                    db,
                    archive_id=archive.id,
                    card_type=CARD_WELCOME,
                    audience=AUDIENCE_EMPLOYEE,
                    dedupe_key=welcome_key(archive.id),
                )
                created += card.created
            await db.commit()
            stats.backfilled = created

    async def _expire_stuck(self, stats: SendStats) -> None:
        """停在「发送中」超过 10 分钟的卡：发卡途中进程中断，结果不明，标「丢失」。"""
        async with self._sessions() as db:
            stuck = await repository.list_stuck_card_deliveries(
                db, claimed_before=self._clock() - SEND_CLAIM_TIMEOUT, limit=MAX_SENDS_PER_ROUND
            )
            for delivery in stuck:
                delivery.status, delivery.next_attempt_at = DELIVERY_LOST, None
                delivery.error = LOST_STUCK_MESSAGE
            await db.commit()
            stats.lost += len(stuck)


def _waiting_for_transit_row(
    delivery: CardDelivery,
    archive: TrainingArchive,
    settings: SafetySettings,
    moment: datetime,
) -> bool:
    """欢迎卡要不要再等等——卡上才有「查看我的档案」的链接。

    等两件事：进度总表那一行建好；做了权限初始化的，还要等给本人授权。
    中转表没配置、两样都齐了、或者已经等了一个小时，就不等了。
    """
    if not settings.transit_ready or moment - delivery.created_at >= WELCOME_LINK_WAIT:
        return False
    return not archive.transit_progress_record_id or not employee_can_open_archive(archive, settings)
