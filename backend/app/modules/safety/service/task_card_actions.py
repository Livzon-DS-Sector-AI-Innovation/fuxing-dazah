"""确定培训时间卡上的按钮（M6 取代任务卡动作）：确定培训时间、培训已完成。

M6 流程：建档即预选三级培训日（schedule_flow），培训师在这张卡上改日期提交
（confirm_schedule，学时＝天数×8 自动算、后续级自动顺延）；培训结束后点
「培训已完成」——考试开关开着且试卷配全的级次立即建场次＋推考试邀请卡，
关着的走 M4 签字闸门。
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.time import now
from app.modules.safety.constants import (
    ACTION_COMPLETE,
    ACTION_CONFIRM_SCHEDULE,
    AUDIENCE_DEPT_TRAINER,
    CARD_TEAM_CONFIRM,
    LEVEL_NAMES,
    LEVEL_PENDING_CONFIRM,
    LEVEL_PENDING_EXAM,
    LEVEL_PENDING_SIGN,
    LEVEL_TRAINING,
    Level,
)
from app.modules.safety.feishu.cards import date_range_text, date_set_text
from app.modules.safety.feishu.ws_client import CardCallbackEvent
from app.modules.safety.models import TrainingArchive, TrainingLevelProgress
from app.modules.safety.service import learn_gate, schedule_flow
from app.modules.safety.service.action_registry import action
from app.modules.safety.service.action_support import (
    Click,
    Fallback,
    find_click,
    show_card,
)
from app.modules.safety.service.card_builder import task_card_for
from app.modules.safety.service.card_events import EventOutcome
from app.modules.safety.service.change_log import (
    ENTITY_ARCHIVE,
    ENTITY_LEVEL_PROGRESS,
    Operator,
    record_change,
)
from app.modules.safety.service.config import load_settings
from app.modules.safety.service.exam_flow import queue_exam_invite, start_exam_session
from app.modules.safety.service.outbox import enqueue_card, team_confirm_key
from app.modules.safety.service.progress import refresh_overall_status, touch_transit
from app.modules.safety.service.sign_flow import begin_signing
from app.modules.safety.service.transit_sync import SessionFactory

CONFIRM_SCHEDULE_REASON = schedule_flow.CONFIRM_SCHEDULE_REASON
COMPLETE_REASON = "培训师确认培训完成"
STALE_MESSAGE = "这一步已处理"
NO_LEVEL_MESSAGE = "找不到这一级的培训记录"

#: 本级完成之后放行哪一级（再往后由 M3 的考试、M4 的签字接手）
NEXT_LEVEL: dict[str, str] = {
    Level.COMPANY.value: Level.DEPARTMENT.value,
    Level.DEPARTMENT.value: Level.TEAM.value,
}


@dataclass(frozen=True, slots=True)
class Applied:
    """一次成功的按钮操作：处理结果、写回卡片的说明行、卡片更新不了时补发的结果卡。"""

    outcome: EventOutcome
    notice: str | None = None
    fallback: Fallback | None = None


def _current_state_line(row: TrainingLevelProgress) -> str:
    dates = schedule_flow.dates_of(row)
    if dates:
        return f"培训日期：{date_set_text(dates)}"
    return "还没确定培训时间。"


async def _handle_task_click[T](
    sessions: SessionFactory,
    event: CardCallbackEvent,
    *,
    expected_status: str,
    read: Callable[[CardCallbackEvent, TrainingLevelProgress], T | str],
    apply: Callable[[AsyncSession, Click, TrainingLevelProgress, T], Awaitable[Applied]],
) -> EventOutcome:
    """卡上表单提交的通用流程：核对本人 → 看这一级是不是在等这个操作 → 读表单 → 落库 → 更新卡片。"""
    async with sessions() as db:
        found = await find_click(db, event)
        if isinstance(found, EventOutcome):
            return found
        row = found.row
        if row is None:
            return EventOutcome.rejected(NO_LEVEL_MESSAGE)
        level_name = LEVEL_NAMES[Level(row.level_code)]
        settings = await load_settings(db)
        learn_progress = (
            await learn_gate.card_progress_line(db, archive=found.archive, level_code=row.level_code)
            if settings.learn_gate_required
            else None
        )
        if row.level_status != expected_status:
            # 状态已经往前走（连点、或更正后重发的旧卡）：不改进度，把卡片更新成当前样子
            outcome = EventOutcome.rejected(STALE_MESSAGE)
            applied = Applied(
                outcome,
                notice=STALE_MESSAGE,
                fallback=Fallback(
                    f"{level_name}培训：{row.level_status}",
                    [STALE_MESSAGE, _current_state_line(row)],
                ),
            )
        else:
            parsed = read(event, row)
            if isinstance(parsed, str):
                # 填错或没填：档案不动，把提示写在表单上方
                outcome = EventOutcome.rejected(parsed)
                applied = Applied(outcome, notice=parsed)
            else:
                applied = await apply(db, found, row, parsed)
                outcome = applied.outcome
        await db.commit()
    await show_card(
        sessions,
        found,
        event,
        task_card_for(
            found.delivery, found.archive, row, notice=applied.notice, learn_progress=learn_progress
        ),
        fallback=applied.fallback,
    )
    return outcome


async def _confirm_schedule(
    db: AsyncSession,
    found: Click,
    row: TrainingLevelProgress,
    dates: list[date],
) -> Applied:
    """确认选中的培训日：写回、算学时、级联顺延、排下一级确认卡与上课通知。"""
    moment = now()
    archive = found.archive
    operator = Operator.from_feishu(found.operator_name, found.operator_feishu_user_id)
    what_next = await schedule_flow.apply_confirmed_dates(
        db, archive, row, found.levels, dates, operator=operator, at=moment
    )
    await refresh_overall_status(db, archive, found.levels, at=moment, reason=CONFIRM_SCHEDULE_REASON)
    ordered = sorted(set(dates))
    return Applied(
        EventOutcome.done(f"培训时间已确定：{date_set_text(ordered)}"),
        notice=what_next,
        fallback=Fallback(
            f"{LEVEL_NAMES[Level(row.level_code)]}培训时间已确定",
            [
                f"员工：{archive.name}（{archive.department}）",
                f"培训日期：{date_set_text(ordered)}",
                f"实际学时：{len(ordered) * 8} 学时",
                "员工会收到上课通知。",
                what_next,
            ],
        ),
    )


@action(ACTION_CONFIRM_SCHEDULE)
async def confirm_schedule(
    sessions: SessionFactory, event: CardCallbackEvent
) -> EventOutcome:
    """确定培训时间卡上「确定培训时间」：写回选中的天集合，该级到点进「培训中」。"""
    return await _handle_task_click(
        sessions,
        event,
        expected_status=LEVEL_PENDING_CONFIRM,
        read=lambda event, row: schedule_flow.read_submitted_dates(event.form_value),
        apply=_confirm_schedule,
    )


async def release_next_level(
    db: AsyncSession,
    archive: TrainingArchive,
    row: TrainingLevelProgress,
    *,
    operator: Operator,
) -> str:
    """本级完成后的下一张卡：公司级完成 → 部门级（时间已在确认时排好卡，不重排）；
    部门级完成 → 班组级负责人确认卡。同时把「当前级次」挪到下一级。

    M6 起三级的时间在确认链路里就定了：公司级完成不再发部门级的卡，
    班组级仍要等部门级培训师在这张确认卡上定负责人。
    """
    following = NEXT_LEVEL.get(row.level_code)
    if following is None:
        return "三级培训全部完成。"
    if archive.current_level != following:
        old = archive.current_level
        archive.current_level = following
        await record_change(
            db,
            archive_id=archive.id,
            entity=ENTITY_ARCHIVE,
            entity_id=str(archive.id),
            field_name="current_level",
            old_value=old,
            new_value=following,
            operator=operator,
            reason=COMPLETE_REASON,
        )
    if following == Level.DEPARTMENT.value:
        return "接下来是部门级培训（时间已确认）。"
    await enqueue_card(
        db,
        archive_id=archive.id,
        card_type=CARD_TEAM_CONFIRM,
        audience=AUDIENCE_DEPT_TRAINER,
        dedupe_key=team_confirm_key(archive.id),
        level_code=following,
    )
    return "接下来是班组级培训，负责人确认卡已排队发出。"


async def _complete(
    db: AsyncSession, found: Click, row: TrainingLevelProgress, _parsed: None
) -> Applied:
    """本级完成：确认培训师与时间（学时在确认时间时已按天数×8 写好）。

    该级考试开关开着且试卷配全：级次停「待考试」，建场次、给员工排考试邀请卡，
    不放行下一级（合格后由取分流程放行）；否则按 M4 原路进签字闸门。
    """
    moment = now()
    archive = found.archive
    operator = Operator.from_feishu(found.operator_name, found.operator_feishu_user_id)
    settings = await load_settings(db)
    # L3-07 推卷门槛：必修线上课没学完 → 拒绝（卡顶原因），级次状态不变。
    # 撤回的任务不算（管理员主动作废的不挡流程）；没有必修课的级次直接放行。
    if settings.learn_gate_required:
        pending = await learn_gate.pending_required_tasks(
            db, archive=archive, level_code=row.level_code
        )
        if pending:
            reason = learn_gate.rejection_text(pending)
            return Applied(EventOutcome.rejected(reason), notice=reason)
    exam_on = settings.exam_ready_for(row.level_code)
    hours = row.actual_hours if row.actual_hours is not None else Decimal(row.required_hours)
    changes: list[tuple[str, object]] = [
        # 完成日不在这里写：级次要到签字齐（M4）才算完成，日期记签字齐那天
        ("level_status", LEVEL_PENDING_EXAM if exam_on else LEVEL_PENDING_SIGN),
        ("trainer_confirmed_name", found.operator_name),
        ("trainer_confirmed_feishu_user_id", found.operator_feishu_user_id),
        ("trainer_confirmed_at", moment),
    ]
    for field, new in changes:
        old = getattr(row, field)
        if old == new:
            continue
        setattr(row, field, new)
        await record_change(
            db,
            archive_id=archive.id,
            entity=ENTITY_LEVEL_PROGRESS,
            entity_id=str(row.id),
            field_name=field,
            old_value=old,
            new_value=new,
            operator=operator,
            reason=COMPLETE_REASON,
        )
    if exam_on:
        session = await start_exam_session(
            db, archive=archive, row=row, settings=settings, operator=operator, at=moment
        )
        await queue_exam_invite(db, archive=archive, session=session, settings=settings)
        what_next = (
            f"接下来是{LEVEL_NAMES[Level(row.level_code)]}考试，考试邀请卡已排队发给员工。"
        )
    else:
        # M4 签字闸门：开关关的级次培训完成即进「待签字」，签齐取证后才放行
        what_next = await begin_signing(
            db,
            archive=archive,
            row=row,
            levels=found.levels,
            at=moment,
            operator=operator,
            reason=COMPLETE_REASON,
            status_already_set=True,
        )
    await refresh_overall_status(db, archive, found.levels, at=moment, reason=COMPLETE_REASON)
    touch_transit(archive, moment)
    level_name = LEVEL_NAMES[Level(row.level_code)]
    return Applied(
        EventOutcome.done(f"{level_name}培训已完成，实际 {hours:f} 学时"),
        notice=what_next,
        fallback=Fallback(
            f"{level_name}培训已完成",
            [
                f"员工：{archive.name}（{archive.department}）",
                f"实际学时：{hours:f} 学时",
                f"培训日期：{date_range_text(row.training_start_date, row.training_end_date)}",
                what_next,
            ],
        ),
    )


@action(ACTION_COMPLETE)
async def complete_training(
    sessions: SessionFactory, event: CardCallbackEvent
) -> EventOutcome:
    """确定培训时间卡上「培训已完成」：立即推卷（考试开着时），下一级的卡自动排队发出。"""
    return await _handle_task_click(
        sessions,
        event,
        expected_status=LEVEL_TRAINING,
        read=lambda event, row: None,
        apply=_complete,
    )
