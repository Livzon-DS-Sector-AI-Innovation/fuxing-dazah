"""培训时间确认流（M6，04 卡）：预选落地、确认回传、级联顺延与到达升级。

- 建档：三级一次性按入职日预选（schedule_prefill.prefill），级次直接置「待确认时间」，
  公司级的确定培训时间卡随建档排队（queue_initial_cards）。
- 确认（卡上 confirm_schedule 动作）：写回选中的天集合 → 学时＝天数×8 → 记确认人
  → 起始日已到即「培训中」（没到就停在「待确认时间」，由调度步
  promote_arrived_training 到点升级）→ 后续级从「本级最后选中日次日」级联重预选
  → 给下一级培训师排确认卡（班组级要等负责人定了再排）。
- 「培训已完成」动作在 task_card_actions：点击即推卷（考试开关开着时）。
"""

from __future__ import annotations

import logging
import uuid
from datetime import date, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.safety import repository
from app.modules.safety.constants import (
    AUDIENCE_COMPANY_TRAINER,
    AUDIENCE_DEPT_TRAINER,
    AUDIENCE_EMPLOYEE,
    AUDIENCE_TEAM_TRAINER,
    CARD_NOTICE,
    CARD_TASK,
    LEVEL_NAMES,
    LEVEL_ORDER,
    LEVEL_PENDING_CONFIRM,
    LEVEL_TRAINING,
    Level,
)
from app.modules.safety.feishu.cards import date_set_text
from app.modules.safety.models import TrainingArchive, TrainingLevelProgress
from app.modules.safety.service import learn_assignments, learn_auto_assign
from app.modules.safety.service.change_log import (
    ENTITY_LEVEL_PROGRESS,
    Operator,
    record_change,
)
from app.modules.safety.service.learn_assignments import level_deadline_from_dates
from app.modules.safety.service.outbox import enqueue_card, notice_key, task_key
from app.modules.safety.service.progress import refresh_overall_status, touch_transit
from app.modules.safety.service.schedule_prefill import prefill
from app.modules.safety.service.transit_sync import SessionFactory

logger = logging.getLogger(__name__)

MISSING_DATES_MESSAGE = "还有培训日期没选，请补齐后提交"
BAD_DATE_MESSAGE = "有日期看不懂，请重新选择"
DUPLICATE_DATE_MESSAGE = "有重复的日期，请改一下再提交"

CONFIRM_SCHEDULE_REASON = "培训师在确定培训时间卡上确认培训时间"
CASCADE_REASON = "前一级培训时间确认，本级预选顺延"
PROMOTE_REASON = "确认的培训起始日到达，本级开始培训"

#: 级次 → 确定培训时间卡的受众（发给该级自己的培训师）
SCHEDULE_AUDIENCES: dict[str, str] = {
    Level.COMPANY.value: AUDIENCE_COMPANY_TRAINER,
    Level.DEPARTMENT.value: AUDIENCE_DEPT_TRAINER,
    Level.TEAM.value: AUDIENCE_TEAM_TRAINER,
}


def initial_scheduled_dates(hire_date: date) -> dict[str, list[str]]:
    """建档时三级各自的预选日（ISO 字符串升序），按入职日连排。"""
    return {
        code: [day.isoformat() for day in days]
        for code, days in prefill(hire_date, {}).items()
    }


def read_submitted_dates(form_value: dict[str, object]) -> list[date] | str:
    """读确认表单回传的日期集合（day1…dayN）：全部合法、不重复、不缺。

    有问题时返回给培训师看的提示文字。日期可以早于今天。
    """
    raw_dates: list[tuple[int, str]] = []
    for name, value in form_value.items():
        if not name.startswith("day"):
            continue
        suffix = name[len("day") :]
        if not suffix.isdigit():
            continue
        text = str(value or "").strip()
        if not text:
            return MISSING_DATES_MESSAGE
        raw_dates.append((int(suffix), text[:10]))
    if not raw_dates:
        return MISSING_DATES_MESSAGE
    picked: list[date] = []
    for _index, text in sorted(raw_dates):
        try:
            day = date.fromisoformat(text)
        except ValueError:
            return BAD_DATE_MESSAGE
        if day in picked:
            return DUPLICATE_DATE_MESSAGE
        picked.append(day)
    return sorted(picked)


def dates_of(row: TrainingLevelProgress) -> list[date]:
    """级次行上选中的培训日集合（ISO 字符串 → date；坏值跳过）。"""
    result: list[date] = []
    for raw in row.scheduled_dates or []:
        try:
            result.append(date.fromisoformat(str(raw)))
        except ValueError:
            continue
    return sorted(result)


async def apply_confirmed_dates(
    db: AsyncSession,
    archive: TrainingArchive,
    row: TrainingLevelProgress,
    levels: list[TrainingLevelProgress],
    dates: list[date],
    *,
    operator: Operator,
    at: datetime,
    reason: str = CONFIRM_SCHEDULE_REASON,
) -> str:
    """确认一级的选中培训日：落库、算学时、级联顺延后续级、排下一级确认卡。

    起始日（最早选中日）已到 → 级次「培训中」；没到就停在「待确认时间」，
    等调度步到点升级。返回写回卡片/留痕的说明文字。不提交事务。
    """
    ordered = sorted(set(dates))
    hours = len(ordered) * 8
    old_status = row.level_status
    new_status = LEVEL_TRAINING if ordered[0] <= at.date() else row.level_status
    fields: list[tuple[str, object]] = [
        ("scheduled_dates", [day.isoformat() for day in ordered]),
        ("training_start_date", ordered[0]),
        ("training_end_date", ordered[-1]),
        ("level_started_date", ordered[0]),
        ("actual_hours", hours),
        ("trainer_confirmed_name", operator.name or None),
        ("trainer_confirmed_feishu_user_id", operator.feishu_user_id or None),
        ("trainer_confirmed_at", at),
    ]
    if new_status != old_status:
        fields.append(("level_status", new_status))
    for field, new in fields:
        old = getattr(row, field)
        if old != new:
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
                reason=reason,
            )
    if new_status == LEVEL_TRAINING and old_status != LEVEL_TRAINING:
        # L3-01：级次进入「培训中」即指派该级线上必修课（同一事务；已指派过的幂等跳过）
        await learn_auto_assign.auto_assign_for_level(
            db, archive=archive, level_code=row.level_code, at=at
        )
    # L3 验收 P2-8 甲：确认/改期后同步该级未完成任务的截止时间——按级次自动
    # 指派的跟着该级最后一个选中培训日走（手工指派的期限不自动改）
    deadline_at = level_deadline_from_dates([day.isoformat() for day in ordered])
    if deadline_at is not None:
        await learn_assignments.sync_deadlines_for_level(
            db,
            archive=archive,
            level_code=row.level_code,
            deadline_at=deadline_at,
            operator=operator,
        )
    touch_transit(archive, at)
    what_next = await _cascade_following_levels(db, archive, row, levels, ordered, operator=operator, at=at)
    await enqueue_card(
        db,
        archive_id=archive.id,
        card_type=CARD_NOTICE,
        audience=AUDIENCE_EMPLOYEE,
        dedupe_key=notice_key(archive.id, row.level_code),
        level_code=row.level_code,
    )
    return what_next


async def _cascade_following_levels(
    db: AsyncSession,
    archive: TrainingArchive,
    row: TrainingLevelProgress,
    levels: list[TrainingLevelProgress],
    confirmed: list[date],
    *,
    operator: Operator,
    at: datetime,
) -> str:
    """后续级从「本级最后选中日次日」级联重预选（只动还没确认的级），并给下一级排确认卡。"""
    following = await recascade_from_anchor(
        db, archive, row, levels, confirmed=confirmed, operator=operator, at=at,
        reason=CASCADE_REASON,
    )
    return await queue_next_schedule_card(db, archive, following, at=at)


async def recascade_from_anchor(
    db: AsyncSession,
    archive: TrainingArchive,
    anchor: TrainingLevelProgress,
    levels: list[TrainingLevelProgress],
    *,
    operator: Operator,
    at: datetime,
    reason: str,
    confirmed: list[date] | None = None,
) -> list[TrainingLevelProgress]:
    """锚点级的选中日定了之后，后续未确认级重新预选顺延（写库留痕，不发卡）。

    已经确认过的后续级保持原样、并作为更后面预选的固定锚点。返回锚点之后的级次列表。
    """
    confirmed_map: dict[str, list[date]] = {anchor.level_code: confirmed or dates_of(anchor)}
    following = [
        item for item in levels if _level_index(item.level_code) > _level_index(anchor.level_code)
    ]
    for later in following:
        if later.trainer_confirmed_at is not None and later.scheduled_dates:
            confirmed_map[later.level_code] = dates_of(later)
    preselected = prefill(archive.hire_date, confirmed_map)
    for later in following:
        if later.trainer_confirmed_at is not None:
            continue  # 已确认的不动
        new_dates = [day.isoformat() for day in preselected[later.level_code]]
        old = later.scheduled_dates
        if old != new_dates:
            later.scheduled_dates = new_dates
            await record_change(
                db,
                archive_id=archive.id,
                entity=ENTITY_LEVEL_PROGRESS,
                entity_id=str(later.id),
                field_name="scheduled_dates",
                old_value=old,
                new_value=new_dates,
                operator=operator,
                reason=reason,
            )
            touch_transit(archive, at)
    return following


def _level_index(level_code: str) -> int:
    return LEVEL_ORDER.index(Level(level_code))


async def queue_next_schedule_card(
    db: AsyncSession,
    archive: TrainingArchive,
    following: list[TrainingLevelProgress],
    *,
    at: datetime,
) -> str:
    """给下一级（还没确认的）培训师排确定培训时间卡；返回说明文字。

    班组级的负责人还没定时不排——负责人在班组级确认卡上定了之后，
    confirm_team 动作会排这张卡（收件人到发送时才解析）。
    """
    following = sorted(following, key=lambda item: _level_index(item.level_code))
    row = next((item for item in following if item.trainer_confirmed_at is None), None)
    if row is None:
        return "三级培训时间都已确认。"
    if row.level_code == Level.TEAM.value and not archive.team_trainer_name:
        return "接下来是班组级培训，负责人定了之后会收到确定培训时间卡。"
    await enqueue_card(
        db,
        archive_id=archive.id,
        card_type=CARD_TASK,
        audience=SCHEDULE_AUDIENCES[row.level_code],
        dedupe_key=task_key(archive.id, row.level_code),
        level_code=row.level_code,
    )
    touch_transit(archive, at)
    return f"接下来是{LEVEL_NAMES[Level(row.level_code)]}培训，确定培训时间卡已排队发出。"


async def promote_arrived_training(session_factory: SessionFactory, *, at: datetime) -> int:
    """调度步：已确认、起始日已到的级次「待确认时间 → 培训中」（提前确认的到点开工）。

    返回升级的级次数。每级留痕、标记中转表待更新、刷新总状态。
    """
    today = at.date()
    promoted = 0
    async with session_factory() as db:
        rows = (
            (
                await db.execute(
                    select(TrainingLevelProgress).where(
                        TrainingLevelProgress.level_status == LEVEL_PENDING_CONFIRM,
                        TrainingLevelProgress.trainer_confirmed_at.is_not(None),
                        TrainingLevelProgress.is_deleted.is_(False),
                    )
                )
            )
            .scalars()
            .all()
        )
        candidates = [row for row in rows if (row.scheduled_dates or []) and dates_of(row)[0] <= today]
        if not candidates:
            return 0
        archives = {
            row.id: row
            for row in await repository.get_archives_by_ids(
                db, [row.archive_id for row in candidates]
            )
        }
        levels_by_archive: dict[uuid.UUID, list[TrainingLevelProgress]] = {}
        for row in candidates:
            if row.archive_id not in levels_by_archive:
                levels_by_archive[row.archive_id] = await repository.list_level_progress(
                    db, row.archive_id
                )
        for row in candidates:
            archive = archives.get(row.archive_id)
            if archive is None:
                continue
            dates = dates_of(row)
            old = row.level_status
            row.level_status = LEVEL_TRAINING
            if row.level_started_date != dates[0]:
                row.level_started_date = dates[0]
            await record_change(
                db,
                archive_id=archive.id,
                entity=ENTITY_LEVEL_PROGRESS,
                entity_id=str(row.id),
                field_name="level_status",
                old_value=old,
                new_value=LEVEL_TRAINING,
                operator=Operator.system(),
                reason=PROMOTE_REASON,
            )
            touch_transit(archive, at)
            await refresh_overall_status(
                db, archive, levels_by_archive[row.archive_id], at=at, reason=PROMOTE_REASON
            )
            # L3-01：到点进入「培训中」同样指派该级线上必修课（幂等）
            await learn_auto_assign.auto_assign_for_level(
                db, archive=archive, level_code=row.level_code, at=at
            )
            promoted += 1
        await db.commit()
    if promoted:
        logger.info("safety 确认的培训起始日到达，%d 个级次进入「培训中」", promoted)
    return promoted


def dates_line_of(row: TrainingLevelProgress) -> str:
    """选中培训日的展示文本（卡片说明行用）。"""
    dates = dates_of(row)
    return date_set_text(dates) if dates else "还没确定时间"
