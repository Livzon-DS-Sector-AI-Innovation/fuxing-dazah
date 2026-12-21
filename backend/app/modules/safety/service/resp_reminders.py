"""责任书催签与自动发起（safety-resp，设计文档 §5.9／§5.2）。

三件事，共用「当天已跑标记」（resp.reminder_last_run_date）防重：

- 手动催签：管理端对一条任务的「待签」记录批量重发签署卡（去重键升版防刷屏）；
- 每周自动催办：设置开关＋星期几＋当天没跑过才执行，给全部进行中任务的未签
  记录排卡（同重发键语义，各升一版）；
- 年度自动发起：设置开关（默认关）＋到点（resp.auto_annual_date，MM-DD）＋
  当年还没发起过 → 用当前启用模板向全员发起 kind=annual 任务，并给「待补正卡
  收件人」（复用既有解析路径）发通知卡；解析不到收件人只留日志不炸轮。

年度侧对同一个标记的读法：标记日期早于「本年度发起日」才算当年还没发起过——
每周催办写入的日期因此天然不会误挡当年的年度发起（先到点的先写）。跑完写当天
日期；开关关着或未到点时不动标记。
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.time import now
from app.modules.safety.constants import (
    AUDIENCE_SAFETY_OFFICE,
    CARD_RESP_NOTICE,
    RESP_STATUS_PENDING_SIGN,
    RESP_TASK_IN_PROGRESS,
    RESP_TASK_KIND_ANNUAL,
)
from app.modules.safety.models import RespSignature, RespTask
from app.modules.safety.repository import upsert_raw_settings
from app.modules.safety.service import correction_cards, resp_tasks, resp_templates
from app.modules.safety.service.config import (
    KEY_RESP_REMINDER_LAST_RUN_DATE,
    SafetySettings,
    load_settings,
)
from app.modules.safety.service.outbox import enqueue_card, resp_notice_key
from app.modules.safety.service.resp_flow import queue_sign_card
from app.modules.safety.service.transit_sync import SessionFactory

logger = logging.getLogger(__name__)

Clock = Callable[[], datetime]

#: 总开关关着时的跳过原因（口径同建行轮）
RESP_DISABLED_REASON = "责任书签发开关未打开"


@dataclass(slots=True)
class ReminderRoundStats:
    """一轮「每周催办＋年度自动发起」的统计（dispatcher 步骤与日志共用）。"""

    #: 每周催办新排出去的签署卡张数
    reminded: int = 0
    #: 年度任务是否自动发起（0/1）
    annual_created: int = 0
    #: 年度发起的通知卡是否排上（0/1；收件人解析不到时为 0，只留日志）
    annual_notified: int = 0
    #: 整轮没跑的原因（总开关关着等）
    skipped_reason: str = ""

    def as_dict(self) -> dict[str, object]:
        return {
            "reminded": self.reminded,
            "annual_created": self.annual_created,
            "annual_notified": self.annual_notified,
            "skipped_reason": self.skipped_reason,
        }


# ── 手动催签 ──


async def remind_task(db: AsyncSession, task_id: uuid.UUID) -> int:
    """对一条任务的「待签」记录批量重发签署卡，返回新排出去的张数。

    只发已经拿到过首张卡的记录（card_edition≥1 必然走完授权，深链打得开）；
    行还没建出来的记录第一张卡由建行轮照常排，不在这里抢。去重键升版，
    重复催同一个人不会刷屏。不提交事务，由调用方提交。
    """
    task = await resp_tasks.get_task_or_404(db, task_id)
    records = list(
        (
            await db.scalars(
                select(RespSignature)
                .where(
                    RespSignature.task_id == task.id,
                    RespSignature.is_deleted.is_(False),
                    RespSignature.status == RESP_STATUS_PENDING_SIGN,
                    RespSignature.card_edition >= 1,
                )
                .order_by(RespSignature.resp_no)
            )
        ).all()
    )
    queued = 0
    for record in records:
        if await queue_sign_card(db, record):
            queued += 1
    return queued


# ── 每周自动催办＋年度自动发起（调度步骤入口）──


async def run_scheduled_reminders(
    session_factory: SessionFactory,
    *,
    settings: SafetySettings | None = None,
    clock: Clock | None = None,
) -> ReminderRoundStats:
    """调度器的一步：先判年度自动发起、再判每周催办，动过的写当天已跑标记。

    时刻与设置可注入（测试用固定时钟与回滚会话；不注入时用真实时钟现读设置）。
    resp_enabled 关着整步空转（设计文档：关时所有 resp 步骤空转）。
    """
    stats = ReminderRoundStats()
    moment_fn: Clock = clock or now
    moment = moment_fn()
    if settings is None:
        async with session_factory() as db:
            settings = await load_settings(db)
    assert settings is not None
    if not settings.resp_enabled:
        stats.skipped_reason = RESP_DISABLED_REASON
        return stats

    annual = await _maybe_initiate_annual(
        db_factory=session_factory, settings=settings, today=moment.date()
    )
    stats.annual_created = 1 if annual.created else 0
    stats.annual_notified = 1 if annual.notified else 0
    weekly_gated_in = (
        settings.resp_reminder_enabled and moment.isoweekday() == settings.resp_reminder_weekday
    )
    if weekly_gated_in and settings.resp_reminder_last_run_date == moment.date().isoformat():
        logger.debug("safety 责任书每周催办今天已跑过")
        weekly_gated_in = False
    # 催办排卡与「当天已跑」标记同会话提交（出口表与标记要么都落库、要么都不落，
    # 不会出现「标记写了卡却没了」）。年度侧还欠着（到点没模板）时不写标记——
    # 标记一旦越过发起日，当年的年度发起就被关死；重扫无副作用（排卡去重键幂等）。
    if weekly_gated_in:
        async with session_factory() as db:
            stats.reminded = await _queue_weekly_reminders(db)
            if not annual.pending:
                await upsert_raw_settings(
                    db, {KEY_RESP_REMINDER_LAST_RUN_DATE: moment.date().isoformat()}
                )
            await db.commit()
    elif annual.handled:
        async with session_factory() as db:
            await upsert_raw_settings(
                db, {KEY_RESP_REMINDER_LAST_RUN_DATE: moment.date().isoformat()}
            )
            await db.commit()
    return stats


@dataclass(slots=True)
class _AnnualOutcome:
    """年度自动发起的判定结果。

    handled＝标记该写（发起成功，或当年已有进行中的任务视为已处理）；
    pending＝年度侧还欠着（开关开着、已到点、但没模板发不了）——此时不能写标记；
    created/notified＝这一轮真的发起了／通知卡排上了。
    """

    handled: bool = False
    pending: bool = False
    created: bool = False
    notified: bool = False


async def _maybe_initiate_annual(
    *,
    db_factory: SessionFactory,
    settings: SafetySettings,
    today: date,
) -> _AnnualOutcome:
    """到点（今天 ≥ 本年度发起日）且当年还没发起过时，用当前启用模板自动发起年度任务。

    「当年还没发起过」读同一个 last_run 标记：标记日期早于本年度发起日才算没发起过。
    没有启用模板时不写标记（配好模板后的下一轮接着发起）；同年度已有进行中的年度
    任务视为已发起，写标记不再重复发起。
    """
    outcome = _AnnualOutcome()
    if not settings.resp_auto_annual_enabled:
        return outcome
    annual_date_text = f"{today.year:04d}-{settings.resp_auto_annual_date}"
    try:
        annual_date = date.fromisoformat(annual_date_text)
    except ValueError:
        logger.warning(
            "safety 年度自动发起日期 %r 不是合法 MM-DD，跳过本轮判断", settings.resp_auto_annual_date
        )
        return outcome
    if today < annual_date:
        return outcome
    if (settings.resp_reminder_last_run_date or "") >= annual_date_text:
        return outcome  # 本年度发起日之后已经跑过（发起过或手动建过）：不再发起
    outcome.pending = True
    async with db_factory() as db:
        existing = await db.scalar(
            select(RespTask.id).where(
                RespTask.year == today.year,
                RespTask.kind == RESP_TASK_KIND_ANNUAL,
                RespTask.status == RESP_TASK_IN_PROGRESS,
                RespTask.is_deleted.is_(False),
            )
        )
        if existing is not None:
            logger.info("safety 年度自动发起：%d 年已有进行中的年度任务，不再发起", today.year)
            outcome.handled = True
            outcome.pending = False
            return outcome
        template = await resp_templates.latest_active_template(db)
        if template is None:
            logger.warning("safety 年度自动发起：没有启用中的责任书模板，本轮不发起（不写已跑标记）")
            return outcome
        task, skipped = await resp_tasks.initiate_task(
            db,
            title=f"{today.year} 年度安全生产责任书签订（自动发起）",
            year=today.year,
            template_id=template.id,
            scope_kind="all",
            operator_id=None,
        )
        notified = await _notify_annual_initiated(
            db, settings, task=task, skipped=skipped, session_factory=db_factory
        )
        await db.commit()
    outcome.handled = True
    outcome.pending = False
    outcome.created = True
    outcome.notified = notified
    logger.info("safety 年度自动发起：%s（应签 %d 人）", task.title, task.total_count)
    return outcome


async def _notify_annual_initiated(
    db: AsyncSession,
    settings: SafetySettings,
    *,
    task: RespTask,
    skipped: int,
    session_factory: SessionFactory,
) -> bool:
    """年度任务发起后给「待补正卡收件人」排一张通知卡（收件人解析不到只留日志）。"""
    recipient = await correction_cards.office_recipient(
        db, settings, session_factory=session_factory
    )
    if not recipient:
        logger.warning(
            "safety 年度自动发起：待补正卡收件人未配置或解析不到飞书账号，通知卡没发"
        )
        return False
    lines = [
        f"**任务**：{task.title}",
        f"**应签**：{task.total_count} 人",
    ]
    if skipped:
        lines.append(f"**因无飞书账号跳过**：{skipped} 人（可核对账号后补发）")
    lines.append("签署卡将按调度自动送达各应签人，进度见管理端「责任书」台账。")
    queued = await enqueue_card(
        db,
        archive_id=None,
        card_type=CARD_RESP_NOTICE,
        audience=AUDIENCE_SAFETY_OFFICE,
        dedupe_key=resp_notice_key(f"annual:{task.year}"),
        payload={
            "title": f"{task.year} 年度责任书已自动发起",
            "lines": lines,
        },
        recipient_feishu_user_id=recipient,
    )
    return queued.created


async def _queue_weekly_reminders(db: AsyncSession) -> int:
    """给全部进行中任务的未签记录排催签卡（同重发键语义，各升一版），返回张数。"""
    records = list(
        (
            await db.scalars(
                select(RespSignature)
                .join(RespTask, RespSignature.task_id == RespTask.id)
                .where(
                    RespSignature.is_deleted.is_(False),
                    RespSignature.status == RESP_STATUS_PENDING_SIGN,
                    RespSignature.card_edition >= 1,
                    RespTask.is_deleted.is_(False),
                    RespTask.status == RESP_TASK_IN_PROGRESS,
                )
                .order_by(RespSignature.created_at)
            )
        ).all()
    )
    queued = 0
    for record in records:
        if await queue_sign_card(db, record):
            queued += 1
    return queued
