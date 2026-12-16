"""催办发送器（M5，09 卡）：对判定出的卡住情形重发原卡（带「已等待」行）或发通知卡。

重发＝原卡样式加一行「已等待 N 天/小时」，点了能直接干活（约课、确认、去签字）；
通知卡（触达失败、一直不考、取分异常）用待补正卡样式。去重键用独立命名空间
（原键后接 ``:remind:{第几次}``），与手动重发互不干扰；只有真的排进新卡才写催办
留痕（occurrence 从留痕条数推出来，同轮幂等靠出口表去重）。重复催办的间隔由
「最近一条留痕 + repeat_days」控制（0＝只催一次），轮次用 ``is_due_for_reminder``
判断。签字类情形按点细分（每个点各自的间隔与留痕）。
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.modules.safety import repository
from app.modules.safety.constants import (
    AUDIENCE_DEPT_TRAINER,
    AUDIENCE_EMPLOYEE,
    AUDIENCE_SAFETY_OFFICE,
    CARD_CORRECTION,
    CARD_EXAM_INVITE,
    CARD_SIGN,
    CARD_TASK,
    CARD_TEAM_CONFIRM,
    CARD_WORK_CERT,
    DELIVERY_SENT,
    SIGN_PENDING_SIGN,
    STATUS_STALLED,
    STATUS_UNREACHED,
)
from app.modules.safety.constants import (
    TIME_FLOOR as _TIME_FLOOR,
)
from app.modules.safety.models import FollowupLog, TrainingArchive
from app.modules.safety.service import learn_gate
from app.modules.safety.service.change_log import (
    ENTITY_ARCHIVE,
    Operator,
    record_change,
)
from app.modules.safety.service.config import SafetySettings, load_settings
from app.modules.safety.service.correction_cards import office_recipient
from app.modules.safety.service.followup_detect import (
    SITUATION_COMPLETE_NOT_CONFIRMED,
    SITUATION_EXAM_NOT_TAKEN,
    SITUATION_LEARN_REQUIRED_PENDING,
    SITUATION_NO_EXAM,
    SITUATION_SIGN_PENDING,
    SITUATION_TASK_NOT_SCHEDULED,
    SITUATION_TEAM_CONFIRM,
    SITUATION_UNREACHED,
    SITUATION_WORK_CERT_PENDING,
    FollowupCase,
    PendingLearnTask,
    first_stuck_case,
    score_fetch_error_case,
    wait_text,
)
from app.modules.safety.service.outbox import enqueue_card
from app.modules.safety.service.progress import MANAGED_OVERALL_STATUSES, touch_transit
from app.modules.safety.service.transit_sync import SessionFactory

logger = logging.getLogger(__name__)

#: 按情形重发的卡：情形 → 卡片类型
_RESEND_CARD_TYPES: dict[str, str] = {
    SITUATION_TASK_NOT_SCHEDULED: CARD_TASK,
    SITUATION_COMPLETE_NOT_CONFIRMED: CARD_TASK,
    SITUATION_EXAM_NOT_TAKEN: CARD_EXAM_INVITE,
    SITUATION_TEAM_CONFIRM: CARD_TEAM_CONFIRM,
    SITUATION_WORK_CERT_PENDING: CARD_WORK_CERT,
}

NO_GRAY_REASON = "未配置灰度部门名单"

#: 一轮跟进最多扫多少份档案
MAX_FOLLOWUP_ARCHIVES = 500

#: 单飞：同一时刻只跑一轮（检查与加锁之间没有 await，照 dispatcher 的写法）
_followup_lock = asyncio.Lock()


class FollowupAlreadyRunningError(Exception):
    """上一轮跟进还没跑完。"""


@dataclass(slots=True)
class FollowupRoundStats:
    """一轮跟进的统计。"""

    archives_scanned: int = 0
    cases_found: int = 0
    reminders_sent: int = 0
    reminders_suppressed: int = 0  # 推送开关关着：发现了情形但没有催
    global_reminders: int = 0
    stalled_marked: int = 0
    skipped_reason: str = ""

    def as_dict(self) -> dict[str, object]:
        return asdict(self)


async def run_followup_round(
    session_factory: SessionFactory, *, clock: Callable[[], datetime]
) -> FollowupRoundStats:
    """一轮跟进（M5，10 卡）：全局取分异常 → 逐档案判定 → 催办 → 置停滞。

    推送开关＝发卡总开关：关着时任何人都不被催，但「停滞」照常置上（原因记进
    统计）。轮内单飞；未配置灰度名单整轮跳过。档案一有进展时既有总状态刷新会
    把「停滞」带回主线（progress.overall_status_for 放行停滞档案的重算）。
    """
    if _followup_lock.locked():
        raise FollowupAlreadyRunningError()
    async with _followup_lock:
        return await _run_round(session_factory, clock=clock)


async def _run_round(
    session_factory: SessionFactory, *, clock: Callable[[], datetime]
) -> FollowupRoundStats:
    stats = FollowupRoundStats()
    moment = clock()
    async with session_factory() as db:
        settings = await load_settings(db)
        if not settings.gray_departments:
            stats.skipped_reason = NO_GRAY_REASON
            return stats
        statuses = (*sorted(MANAGED_OVERALL_STATUSES), STATUS_STALLED)
        archives = await repository.list_archives_for_followup(
            db, departments=settings.gray_departments, statuses=statuses, limit=MAX_FOLLOWUP_ARCHIVES
        )
        # 线上必修课的未完成情况：整轮批量取一次（L3-06，别逐档案查）
        learn_pending_by_archive = await learn_gate.batch_pending_tasks(
            db, [row.id for row in archives]
        )
        push_enabled = settings.push_enabled
        global_case = score_fetch_error_case(settings, moment)
    # 取分异常的全局提醒也是卡：同样受推送开关约束（关着不催）
    if global_case is not None and push_enabled:
        stats.global_reminders = await remind_score_fetch_error(
            session_factory, settings, global_case, now_fn=clock
        )
    for archive in archives:
        stats.archives_scanned += 1
        try:
            async with session_factory() as db:
                stored = await repository.get_archive(db, archive.id)
                if stored is None:
                    continue
                levels = await repository.list_level_progress(db, archive.id)
                deliveries = await repository.list_card_deliveries(db, archive.id)
                sessions = await repository.list_exam_sessions(db, archive.id)
                signs = await repository.list_sign_records(db, archive.id)
                round_settings = await load_settings(db)
            case = first_stuck_case(
                stored,
                levels,
                deliveries,
                sessions,
                signs,
                round_settings,
                clock(),
                learn_pending={
                    level: [
                        PendingLearnTask(course_title=task.course_title, created_at=task.created_at)
                        for task in tasks
                    ]
                    for level, tasks in learn_pending_by_archive.get(stored.id, {}).items()
                },
            )
            if case is None:
                continue
            stats.cases_found += 1
            if push_enabled:
                stats.reminders_sent += await remind_case(
                    session_factory, round_settings, stored, case, now_fn=clock
                )
            else:
                stats.reminders_suppressed += 1
            if await _mark_stalled(session_factory, archive.id, case, clock()):
                stats.stalled_marked += 1
        except Exception as exc:  # noqa: BLE001 — 单份档案的问题不拖垮整轮
            logger.warning("safety 跟进轮单档案处理失败（%s）：%s", archive.id, exc)
    return stats


async def _mark_stalled(
    session_factory: SessionFactory, archive_id: uuid.UUID, case: FollowupCase, at: datetime
) -> bool:
    """总状态置「停滞」并留痕（已在停滞、或已不在系统管理范围的不动）。

    「触达失败」也不置（整改 #7）：总状态口径是触达失败优先（用户故事 27），
    置上去下一轮刷新又会改回来，每天来回翻、各留一条痕。催办照发（在
    remind_case 里），这里返回 False 不计入 stalled_marked。
    """
    async with session_factory() as db:
        stored = await repository.get_archive(db, archive_id)
        if (
            stored is None
            or stored.overall_status == STATUS_STALLED
            or stored.overall_status == STATUS_UNREACHED
            or stored.overall_status not in MANAGED_OVERALL_STATUSES
        ):
            return False
        old = stored.overall_status
        stored.overall_status = STATUS_STALLED
        await record_change(
            db,
            archive_id=stored.id,
            entity=ENTITY_ARCHIVE,
            entity_id=str(stored.id),
            field_name="overall_status",
            old_value=old,
            new_value=STATUS_STALLED,
            operator=Operator.system(),
            reason=f"停滞：{case.who}，{case.action}",
        )
        touch_transit(stored, at)
        await db.commit()
        return True


def situation_key(
    case: FollowupCase, *, level_code: str | None = None, sign_role: str | None = None
) -> str:
    """留痕与去重的情形键：签字类按点细分（每个点各自的间隔与留痕）；
    线上必修课按级细分（同一档案两级先后卡住时，各自的间隔互不压住）。"""
    if case.situation == SITUATION_SIGN_PENDING and level_code and sign_role:
        return f"{case.situation}:{level_code}:{sign_role}"
    if case.situation == SITUATION_LEARN_REQUIRED_PENDING and case.level_code:
        return f"{case.situation}:{case.level_code}"
    return case.situation


async def is_due_for_reminder(
    db: AsyncSession,
    *,
    archive_id: uuid.UUID | None,
    situation: str,
    now: datetime,
    settings: SafetySettings,
) -> bool:
    """到没到再次催办的时间：没催过→催；repeat_days=0→只催一次；否则看间隔。"""
    last = await repository.latest_followup_log(db, archive_id=archive_id, situation=situation)
    if last is None:
        return True
    if settings.followup_repeat_days <= 0:
        return False
    return now - last.reminded_at >= timedelta(days=settings.followup_repeat_days)


async def remind_case(
    session_factory: SessionFactory,
    settings: SafetySettings,
    archive: TrainingArchive,
    case: FollowupCase,
    *,
    now_fn: Callable[[], datetime],
) -> int:
    """对一个档案的卡住情形发催办；返回新排的卡张数（0＝不到间隔或撞键）。

    重复间隔的闸在这里（手动触发的轮也走它）：同一情形没到 repeat_days 就不再催。
    """
    moment = now_fn()
    async with session_factory() as db:
        if not await is_due_for_reminder(
            db,
            archive_id=archive.id,
            situation=situation_key(case),
            now=moment,
            settings=settings,
        ):
            return 0
    if case.situation == SITUATION_UNREACHED:
        return await _send_notice(
            session_factory,
            archive,
            case,
            moment,
            audience=AUDIENCE_DEPT_TRAINER,
            recipient_user_id=archive.department_trainer_feishu_user_id,
            recipient_name=archive.department_trainer_name,
        )
    if case.situation == SITUATION_LEARN_REQUIRED_PENDING:
        # L3-06：线上必修课催办发给员工本人（Q5 甲），带「我的学习」入口说明；
        # 走通知卡分支而不是重发——不能把学习任务卡误当被重发的卡
        return await _send_notice(
            session_factory,
            archive,
            case,
            moment,
            audience=AUDIENCE_EMPLOYEE,
            recipient_user_id=archive.feishu_user_id,
            recipient_name=archive.name,
            extra_lines=[
                f"在手机飞书打开「我的学习」继续：{get_settings().FRONTEND_URL}/learn",
            ],
        )
    if case.situation == SITUATION_NO_EXAM:
        async with session_factory() as db:
            recipient = await office_recipient(db, settings, session_factory=session_factory)
        if not recipient:
            logger.warning("safety 催办通知跳过：安环科收件人解析不到（档案 %s）", archive.id)
            return 0
        return await _send_notice(
            session_factory,
            archive,
            case,
            moment,
            audience=AUDIENCE_SAFETY_OFFICE,
            recipient_user_id=recipient,
            recipient_name=None,
        )
    if case.situation == SITUATION_SIGN_PENDING:
        return await _remind_sign_points(session_factory, archive, case, moment)
    return await _remind_by_resend(session_factory, archive, case, moment)


async def remind_score_fetch_error(
    session_factory: SessionFactory,
    settings: SafetySettings,
    case: FollowupCase,
    *,
    now_fn: Callable[[], datetime],
) -> int:
    """取分链路异常（全局情形）：给安环科发通知卡，一天最多一次。

    卡片要挂一份档案（出口表非空约束）——锚到最早还在等成绩的那份（照部门代行
    待补正卡挂最早受影响档案的先例）；去重键是全局的，同一次出错只发一张。
    留痕不挂档案（全局情形）。没有待考的档案就没什么可提醒的，跳过。
    """
    moment = now_fn()
    async with session_factory() as db:
        if not await is_due_for_reminder(
            db,
            archive_id=None,
            situation=case.situation,
            now=moment,
            settings=settings,
        ):
            return 0
    wait = wait_text(case.since, moment, case.situation)
    async with session_factory() as db:
        anchor_session = await repository.oldest_pending_exam_session(db)
        archive = (
            await repository.get_archive(db, anchor_session.archive_id)
            if anchor_session is not None
            else None
        )
        recipient = await office_recipient(db, settings, session_factory=session_factory)
        if archive is None or not recipient:
            logger.warning("safety 取分异常提醒跳过：没有待考的档案或收件人解析不到")
            return 0
        occurrence = (
            await repository.count_followup_logs(db, archive_id=None, situation=case.situation)
            + 1
        )
        payload: dict[str, object] = {
            "title": "跟进提醒：取分链路异常",
            "lines": [
                f"{wait}：取分步骤一直在出错。",
                "请检查问卷星 ApiKey 与网络；员工侧的考试邀请不受影响，可正常作答。",
            ],
            "recipient": recipient,
        }
        queued = await enqueue_card(
            db,
            archive_id=archive.id,
            card_type=CARD_CORRECTION,
            audience=AUDIENCE_SAFETY_OFFICE,
            dedupe_key=f"followup:score_fetch_error:{occurrence}",
            payload=payload,
        )
        if queued.created:
            db.add(
                FollowupLog(
                    archive_id=None,
                    situation=case.situation,
                    occurrence=occurrence,
                    wait_text=wait,
                    action=case.action,
                    reminded_at=moment,
                )
            )
            await db.commit()
            return 1
        await db.commit()
        return 0


async def _remind_by_resend(
    session_factory: SessionFactory,
    archive: TrainingArchive,
    case: FollowupCase,
    moment: datetime,
) -> int:
    """重发原来那张能直接操作的卡，参数原样复制、多一行「已等待」。"""
    card_type = _RESEND_CARD_TYPES[case.situation]
    level_code = case.level_code
    wait = wait_text(case.since, moment, case.situation)
    key = situation_key(case)
    async with session_factory() as db:
        deliveries = await repository.list_card_deliveries(db, archive.id)
        occurrence = (
            await repository.count_followup_logs(db, archive_id=archive.id, situation=key) + 1
        )
    copies = [
        card
        for card in deliveries
        if card.card_type == card_type
        and card.status == DELIVERY_SENT
        and (level_code is None or card.level_code == level_code)
    ]
    if not copies:
        logger.warning(
            "safety 催办缺原卡（档案 %s，情形 %s）：%s", archive.id, case.situation, case.action
        )
        return 0
    latest = max(copies, key=lambda card: (card.sent_at or _TIME_FLOOR, card.created_at))
    # 考试卡的等待文案拼在 last_line 上——从最早那份已发的复制，避免前一次催办
    # 的「已等待」越拼越长；其它卡型是覆盖式的 notice，没这个问题
    payload_source = (
        min(copies, key=lambda card: (card.sent_at or _TIME_FLOOR, card.created_at))
        if card_type == CARD_EXAM_INVITE
        else latest
    )
    payload = dict(payload_source.payload or {})
    if case.situation == SITUATION_EXAM_NOT_TAKEN:
        original_last = str(payload.get("last_line") or "")
        payload["last_line"] = f"{original_last}；{wait}" if original_last else wait
    else:
        payload["notice"] = wait
    async with session_factory() as db:
        queued = await enqueue_card(
            db,
            archive_id=archive.id,
            card_type=card_type,
            audience=latest.audience,
            dedupe_key=f"{latest.dedupe_key}:remind:{occurrence}",
            level_code=latest.level_code,
            payload=payload,
        )
        if queued.created:
            db.add(
                FollowupLog(
                    archive_id=archive.id,
                    situation=key,
                    occurrence=occurrence,
                    recipient_name=None,
                    recipient_user_id=latest.recipient_feishu_user_id,
                    wait_text=wait,
                    action=case.action,
                    reminded_at=moment,
                )
            )
            await db.commit()
            return 1
        await db.commit()
        return 0


async def _remind_sign_points(
    session_factory: SessionFactory,
    archive: TrainingArchive,
    case: FollowupCase,
    moment: datetime,
) -> int:
    """签字类：按点逐个重发（员工与培训师各自的间隔与留痕）。"""
    level_code = case.level_code or ""
    wait = wait_text(case.since, moment, case.situation)
    async with session_factory() as db:
        records = await repository.list_sign_records(db, archive.id)
        deliveries = await repository.list_card_deliveries(db, archive.id)
        settings = await load_settings(db)
    sent_cards = [
        card
        for card in deliveries
        if card.card_type == CARD_SIGN and card.status == DELIVERY_SENT
    ]
    count = 0
    for record in records:
        if (
            record.level_code != level_code
            or record.status != SIGN_PENDING_SIGN
            or record.granted_at is None
        ):
            continue
        role = record.sign_role
        key = situation_key(case, level_code=level_code, sign_role=role)
        async with session_factory() as db:
            if not await is_due_for_reminder(
                db, archive_id=archive.id, situation=key, now=moment, settings=settings
            ):
                continue
        own_cards = [
            card
            for card in sent_cards
            if (card.payload or {}).get("level_code") == level_code
            and (card.payload or {}).get("sign_role") == role
        ]
        if not own_cards:
            continue
        latest = max(
            own_cards, key=lambda card: (card.sent_at or _TIME_FLOOR, card.created_at)
        )
        async with session_factory() as db:
            occurrence = (
                await repository.count_followup_logs(db, archive_id=archive.id, situation=key)
                + 1
            )
            payload = dict(latest.payload or {})
            payload["notice"] = wait
            queued = await enqueue_card(
                db,
                archive_id=archive.id,
                card_type=CARD_SIGN,
                audience=latest.audience,
                dedupe_key=f"{latest.dedupe_key}:remind:{occurrence}",
                payload=payload,
            )
            if queued.created:
                db.add(
                    FollowupLog(
                        archive_id=archive.id,
                        situation=key,
                        occurrence=occurrence,
                        recipient_name=record.signee_name,
                        recipient_user_id=record.signee_feishu_user_id,
                        wait_text=wait,
                        action=case.action,
                        reminded_at=moment,
                    )
                )
                count += 1
            await db.commit()
    return count


async def _send_notice(
    session_factory: SessionFactory,
    archive: TrainingArchive,
    case: FollowupCase,
    moment: datetime,
    *,
    audience: str,
    recipient_user_id: str | None,
    recipient_name: str | None,
    extra_lines: Sequence[str] = (),
) -> int:
    """挂档案的通知卡：触达失败→部门级培训师；一直不考→安环科（收件人已先解析）；
    线上必修课→员工本人（L3-06，extra_lines 带学习入口说明）。"""
    wait = wait_text(case.since, moment, case.situation)
    async with session_factory() as db:
        occurrence = (
            await repository.count_followup_logs(db, archive_id=archive.id, situation=case.situation)
            + 1
        )
        payload: dict[str, object] = {
            "title": "跟进提醒",
            "lines": [
                f"{archive.name}（{archive.archive_no} · {archive.department}）",
                f"{wait}：{case.who}。",
                case.action + "。",
                *extra_lines,
            ],
            "recipient": recipient_user_id or "",
        }
        queued = await enqueue_card(
            db,
            archive_id=archive.id,
            card_type=CARD_CORRECTION,
            audience=audience,
            dedupe_key=f"followup:{archive.id}:{case.situation}:{occurrence}",
            payload=payload,
        )
        if queued.created:
            db.add(
                FollowupLog(
                    archive_id=archive.id,
                    situation=case.situation,
                    occurrence=occurrence,
                    recipient_name=recipient_name,
                    recipient_user_id=recipient_user_id,
                    wait_text=wait,
                    action=case.action,
                    reminded_at=moment,
                )
            )
            await db.commit()
            return 1
        await db.commit()
        return 0
