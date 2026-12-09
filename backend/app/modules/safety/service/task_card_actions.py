"""任务卡上的按钮：约课、培训已完成（培训完成即本级完成并放行下一级）。"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.time import now
from app.modules.safety.constants import (
    ACTION_COMPLETE,
    ACTION_SCHEDULE,
    AUDIENCE_DEPT_TRAINER,
    AUDIENCE_EMPLOYEE,
    CARD_NOTICE,
    CARD_TASK,
    CARD_TEAM_CONFIRM,
    LEVEL_NAMES,
    LEVEL_PENDING_EXAM,
    LEVEL_PENDING_SCHEDULE,
    LEVEL_PENDING_SIGN,
    LEVEL_TRAINING,
    Level,
)
from app.modules.safety.feishu.cards import date_range_text
from app.modules.safety.feishu.ws_client import CardCallbackEvent
from app.modules.safety.models import TrainingArchive, TrainingLevelProgress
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
from app.modules.safety.service.outbox import (
    enqueue_card,
    notice_key,
    task_key,
    team_confirm_key,
)
from app.modules.safety.service.progress import refresh_overall_status, touch_transit
from app.modules.safety.service.sign_flow import begin_signing
from app.modules.safety.service.transit_sync import SessionFactory

SCHEDULE_REASON = "培训师在任务卡上约课"
COMPLETE_REASON = "培训师确认培训完成"
STALE_MESSAGE = "这一步已处理"
NO_LEVEL_MESSAGE = "找不到这一级的培训记录"

MISSING_START_MESSAGE = "请选择开始日期"
BAD_DATE_MESSAGE = "日期看不懂，请重新选择"
END_BEFORE_START_MESSAGE = "结束日期不能早于开始日期，请重新填写"

MISSING_HOURS_MESSAGE = "请填写实际学时"
BAD_HOURS_MESSAGE = "实际学时要填数字，例如 8 或 7.5"
NOT_POSITIVE_HOURS_MESSAGE = "实际学时要大于 0"
TOO_PRECISE_HOURS_MESSAGE = "实际学时最多写到小数点后一位，例如 7.5"
#: 实际学时列是 Numeric(5, 1)：最多写到 9999.9
HOURS_CEILING = Decimal("10000")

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


def parse_form_date(raw: object) -> date | None:
    """表单里的日期：真机回传 "2026-12-07 +0800"，取前 10 位。看不懂返回 None。"""
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text:
        return None
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        return None


def read_training_dates(form_value: Mapping[str, Any]) -> tuple[date, date | None] | str:
    """读约课表单里的开始、结束日期；有问题时返回给培训师看的提示文字。

    开始日期必填（手机端会拦，这里再防一道）；结束日期选填；日期可以早于今天。
    """
    if not form_value.get("start_date"):
        return MISSING_START_MESSAGE
    start = parse_form_date(form_value["start_date"])
    if start is None:
        return BAD_DATE_MESSAGE
    if not form_value.get("end_date"):
        return start, None
    end = parse_form_date(form_value["end_date"])
    if end is None:
        return BAD_DATE_MESSAGE
    if end < start:
        return END_BEFORE_START_MESSAGE
    return start, end


def hours_problem(hours: Decimal, required_hours: int) -> str | None:
    """已经解析出来的实际学时够不够格：最多一位小数、不少于应修学时。

    有问题返回给培训师看的提示文字；卡片上的「培训已完成」和后台的级次更正共用。
    """
    if hours != hours.quantize(Decimal("0.1")):
        return TOO_PRECISE_HOURS_MESSAGE
    if hours < required_hours:
        return f"实际学时不能少于应修学时（{required_hours} 学时）"
    return None


def read_hours(raw: object, required_hours: int) -> Decimal | str:
    """读「实际学时」文本框：正数、不小于应修学时、最多一位小数。

    有问题时返回给培训师看的提示文字。没有数字键盘，培训师是在文本框里打的。
    """
    if not isinstance(raw, str) or not raw.strip():
        return MISSING_HOURS_MESSAGE
    try:
        hours = Decimal(raw.strip())
    except InvalidOperation:
        return BAD_HOURS_MESSAGE
    if not hours.is_finite() or hours >= HOURS_CEILING:
        return BAD_HOURS_MESSAGE
    if hours <= 0:
        return NOT_POSITIVE_HOURS_MESSAGE
    problem = hours_problem(hours, required_hours)
    return hours.quantize(Decimal("0.1")) if problem is None else problem


def _current_state_line(row: TrainingLevelProgress) -> str:
    if row.training_start_date is not None:
        return f"培训日期：{date_range_text(row.training_start_date, row.training_end_date)}"
    return "还没约课。"


async def _record_fields(
    db: AsyncSession,
    found: Click,
    row: TrainingLevelProgress,
    changes: Sequence[tuple[str, object]],
    operator: Operator,
    reason: str,
) -> None:
    """把级次进度上变化的字段写回并逐字段留痕（没变的不记）。"""
    for field, new in changes:
        old = getattr(row, field)
        if old != new:
            setattr(row, field, new)
            await record_change(
                db,
                archive_id=found.archive.id,
                entity=ENTITY_LEVEL_PROGRESS,
                entity_id=str(row.id),
                field_name=field,
                old_value=old,
                new_value=new,
                operator=operator,
                reason=reason,
            )


async def _handle_task_click[T](
    sessions: SessionFactory,
    event: CardCallbackEvent,
    *,
    expected_status: str,
    read: Callable[[CardCallbackEvent, TrainingLevelProgress], T | str],
    apply: Callable[[AsyncSession, Click, TrainingLevelProgress, T], Awaitable[Applied]],
) -> EventOutcome:
    """任务卡上表单提交的通用流程：核对本人 → 看这一级是不是在等这个操作 → 读表单 → 落库 → 更新卡片。"""
    async with sessions() as db:
        found = await find_click(db, event)
        if isinstance(found, EventOutcome):
            return found
        row = found.row
        if row is None:
            return EventOutcome.rejected(NO_LEVEL_MESSAGE)
        level_name = LEVEL_NAMES[Level(row.level_code)]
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
            found.delivery, found.archive, row, notice=applied.notice
        ),
        fallback=applied.fallback,
    )
    return outcome


async def _schedule(
    db: AsyncSession, found: Click, row: TrainingLevelProgress, dates: tuple[date, date | None]
) -> Applied:
    start, end = dates
    operator = Operator.from_feishu(found.operator_name, found.operator_feishu_user_id)
    await _record_fields(
        db,
        found,
        row,
        [
            ("training_start_date", start),
            ("training_end_date", end or start),  # 没填结束日期＝单日
            ("level_status", LEVEL_TRAINING),
        ],
        operator,
        SCHEDULE_REASON,
    )
    touch_transit(found.archive, now())
    await enqueue_card(
        db,
        archive_id=found.archive.id,
        card_type=CARD_NOTICE,
        audience=AUDIENCE_EMPLOYEE,
        dedupe_key=notice_key(found.archive.id, row.level_code),
        level_code=row.level_code,
    )
    when = date_range_text(start, end)
    return Applied(
        EventOutcome.done(f"已约课：{when}"),
        fallback=Fallback(
            f"{LEVEL_NAMES[Level(row.level_code)]}培训已约课",
            [
                f"员工：{found.archive.name}（{found.archive.department}）",
                f"培训日期：{when}",
                "员工会收到上课通知。",
            ],
        ),
    )


@action(ACTION_SCHEDULE)
async def schedule_training(
    sessions: SessionFactory, event: CardCallbackEvent
) -> EventOutcome:
    """任务卡上「确认约课」：写培训起止日期，该级 → 培训中，给员工排一张上课通知卡。"""
    return await _handle_task_click(
        sessions,
        event,
        expected_status=LEVEL_PENDING_SCHEDULE,
        read=lambda event, row: read_training_dates(event.form_value),
        apply=_schedule,
    )


async def release_next_level(
    db: AsyncSession,
    archive: TrainingArchive,
    row: TrainingLevelProgress,
    *,
    operator: Operator,
) -> str:
    """本级完成后的下一张卡：公司级完成 → 部门级任务卡；部门级完成 → 班组级确认卡。

    同时把「当前级次」挪到下一级。返回写回任务卡的说明。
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
        await enqueue_card(
            db,
            archive_id=archive.id,
            card_type=CARD_TASK,
            audience=AUDIENCE_DEPT_TRAINER,
            dedupe_key=task_key(archive.id, following),
            level_code=following,
        )
        return "接下来是部门级培训，任务卡已排队发出。"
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
    db: AsyncSession, found: Click, row: TrainingLevelProgress, hours: Decimal
) -> Applied:
    """本级完成：实际学时、本级完成日、确认培训师与时间。

    该级考试开关开着且试卷配全：级次停「待考试」，建场次、给员工排考试邀请卡，
    不放行下一级（合格后由取分流程放行）；否则按 M2 原路放行下一级。
    """
    moment = now()
    archive = found.archive
    operator = Operator.from_feishu(found.operator_name, found.operator_feishu_user_id)
    settings = await load_settings(db)
    exam_on = settings.exam_ready_for(row.level_code)
    await _record_fields(
        db,
        found,
        row,
        [
            # 完成日不在这里写：级次要到签字齐（M4）才算完成，日期记签字齐那天
            ("actual_hours", hours),
            ("level_status", LEVEL_PENDING_EXAM if exam_on else LEVEL_PENDING_SIGN),
            ("trainer_confirmed_name", found.operator_name),
            ("trainer_confirmed_feishu_user_id", found.operator_feishu_user_id),
            ("trainer_confirmed_at", moment),
        ],
        operator,
        COMPLETE_REASON,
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
    """任务卡上「培训已完成」：本级完成，下一级的卡自动排队发出。"""
    return await _handle_task_click(
        sessions,
        event,
        expected_status=LEVEL_TRAINING,
        read=lambda event, row: read_hours(event.form_value.get("hours"), row.required_hours),
        apply=_complete,
    )
