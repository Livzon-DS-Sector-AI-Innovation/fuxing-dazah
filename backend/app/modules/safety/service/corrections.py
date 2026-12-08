"""档案更正：入档即固定的唯一出口。

不开放补录；确需更正时由安环科在后台操作，必须填原因，系统保留原值、新值、
操作人、时间和原因。可更正的有两类：
- 档案字段（白名单）：三位培训师与部门经理的姓名、员工的飞书 user_id；从 HR 带来的
  关键信息（姓名、部门、岗位等）不在这里改。
- 级次记录：某一级的培训开始日期、结束日期、实际学时。更正之后不自动重发上课通知。

培训师被换人、且那一级的任务卡（或班组级确认卡）已经发给旧人时：旧卡作废（再被点击
按过期处理），给新人再排一张卡。
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from fastapi import status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppException
from app.core.time import now
from app.modules.hr.public_api import normalize_name
from app.modules.safety import repository
from app.modules.safety.constants import (
    AUDIENCE_ACCOUNT_FIELDS,
    AUDIENCE_COMPANY_TRAINER,
    AUDIENCE_DEPT_TRAINER,
    AUDIENCE_TEAM_TRAINER,
    CARD_TASK,
    CARD_TEAM_CONFIRM,
    DELIVERY_SENT,
    DELIVERY_SUPERSEDED,
    EXAM_RESULT_FAIL,
    EXAM_SCORED,
    LEVEL_COMPLETED,
    LEVEL_NAMES,
    LEVEL_PENDING_RETAKE,
    LEVEL_PENDING_SCHEDULE,
    LEVEL_PENDING_START,
    Issue,
    Level,
    exam_issue_field,
)
from app.modules.safety.models import (
    ExamSession,
    TrainingArchive,
    TrainingLevelProgress,
)
from app.modules.safety.schemas import (
    ArchiveCorrectionIn,
    ArchiveDetailOut,
    ExamResetIn,
    LevelCorrectionIn,
)
from app.modules.safety.service import archive_query
from app.modules.safety.service.change_log import (
    ENTITY_ARCHIVE,
    ENTITY_LEVEL_PROGRESS,
    Operator,
    record_change,
)
from app.modules.safety.service.config import SafetySettings, load_settings
from app.modules.safety.service.exam_flow import (
    queue_exam_invite,
    retakes_remaining,
    start_exam_session,
)
from app.modules.safety.service.outbox import enqueue_card, task_key, team_confirm_key
from app.modules.safety.service.person_resolution import AccountLookup, refresh_issue
from app.modules.safety.service.progress import level_row, touch_transit
from app.modules.safety.service.task_card_actions import hours_problem

EMPLOYEE_ID_FIELD = "feishu_user_id"

#: 级次记录上可更正的三个字段
LEVEL_FIELDS = ("training_start_date", "training_end_date", "actual_hours")


@dataclass(frozen=True, slots=True)
class NameFieldSpec:
    """一个「姓名」字段对应的账号字段与异常标记。"""

    id_field: str
    #: 姓名为空时记的异常；None 表示允许为空（如班组级负责人在确认前就是空的）
    missing_issue: Issue | None
    unresolved_issue: Issue


@dataclass(frozen=True, slots=True)
class CorrectionResult:
    """一次更正的结果：最新的档案详情，以及给新培训师补排了几张卡。"""

    detail: ArchiveDetailOut
    reissued_cards: int = 0


#: 允许更正的姓名字段
NAME_FIELDS: dict[str, NameFieldSpec] = {
    "company_trainer_name": NameFieldSpec(
        "company_trainer_feishu_user_id",
        Issue.COMPANY_TRAINER_UNSET,
        Issue.COMPANY_TRAINER_FEISHU_UNRESOLVED,
    ),
    "department_trainer_name": NameFieldSpec(
        "department_trainer_feishu_user_id",
        Issue.DEPT_OFFICER_MISSING,
        Issue.DEPT_OFFICER_FEISHU_UNRESOLVED,
    ),
    "team_trainer_name": NameFieldSpec(
        "team_trainer_feishu_user_id", None, Issue.TEAM_TRAINER_FEISHU_UNRESOLVED
    ),
    "department_manager_name": NameFieldSpec(
        "department_manager_feishu_user_id",
        Issue.DEPT_MANAGER_MISSING,
        Issue.DEPT_MANAGER_FEISHU_UNRESOLVED,
    ),
}

#: 培训师姓名字段 → 换人时可能要给新人补发的卡：(卡片类型, 级次)
CARDS_AFTER_TRAINER: dict[str, tuple[tuple[str, Level], ...]] = {
    "company_trainer_name": ((CARD_TASK, Level.COMPANY),),
    "department_trainer_name": (
        (CARD_TASK, Level.DEPARTMENT),
        (CARD_TEAM_CONFIRM, Level.TEAM),
    ),
    "team_trainer_name": ((CARD_TASK, Level.TEAM),),
}

#: (卡片类型, 级次) → 受众（收件人的账号字段按受众在 AUDIENCE_ACCOUNT_FIELDS 里查）
_CARD_ROLES: dict[tuple[str, str], str] = {
    (CARD_TASK, Level.COMPANY.value): AUDIENCE_COMPANY_TRAINER,
    (CARD_TASK, Level.DEPARTMENT.value): AUDIENCE_DEPT_TRAINER,
    (CARD_TASK, Level.TEAM.value): AUDIENCE_TEAM_TRAINER,
    (CARD_TEAM_CONFIRM, Level.TEAM.value): AUDIENCE_DEPT_TRAINER,
}


def _plan_level_changes(
    items: Sequence[LevelCorrectionIn], levels: Sequence[TrainingLevelProgress]
) -> list[tuple[TrainingLevelProgress, str, object, object]]:
    """校验并算出级次记录上要改的字段：(级次行, 字段, 原值, 新值)。

    任何一项不过就抛 400——校验在写入之前，整个更正都不生效。
    """
    planned: list[tuple[TrainingLevelProgress, str, object, object]] = []
    for item in items:
        name = LEVEL_NAMES[Level(item.level_code)]
        row = level_row(levels, item.level_code)
        if row is None:
            raise AppException(message=f"档案没有{name}的培训记录")
        provided = item.model_fields_set - {"level_code"}
        if "actual_hours" in provided and row.level_status != LEVEL_COMPLETED:
            raise AppException(
                message=f"{name}还没完成：实际学时要等培训师在任务卡上确认培训完成后才能更正"
            )
        if provided & {
            "training_start_date",
            "training_end_date",
        } and row.level_status in (LEVEL_PENDING_START, LEVEL_PENDING_SCHEDULE):
            raise AppException(
                message=f"{name}还没约课：培训日期要等培训师在任务卡上约课之后才能更正"
            )
        start = (
            item.training_start_date
            if "training_start_date" in provided
            else row.training_start_date
        )
        end = (
            item.training_end_date
            if "training_end_date" in provided
            else row.training_end_date
        )
        if end is not None and start is None:
            raise AppException(
                message=f"{name}还没有培训开始日期，不能单独更正结束日期"
            )
        if start is not None and end is not None and end < start:
            raise AppException(message=f"{name}的培训结束日期不能早于开始日期")
        if item.actual_hours is not None:
            problem = hours_problem(item.actual_hours, row.required_hours)
            if problem is not None:
                raise AppException(message=f"{name}：{problem}")
        for field in LEVEL_FIELDS:
            if field in provided and getattr(item, field) != getattr(row, field):
                planned.append((row, field, getattr(row, field), getattr(item, field)))
    return planned


async def _plan_exam_resets(
    db: AsyncSession,
    archive: TrainingArchive,
    levels: Sequence[TrainingLevelProgress],
    resets: Sequence[ExamResetIn],
) -> list[tuple[TrainingLevelProgress, ExamSession, SafetySettings]]:
    """校验重置补考的请求：只对「次数用完、停在待补考、最新一场不合格」的级次放行。

    任何一项不过就抛 400——校验在写入之前，整个更正都不生效。
    """
    if not resets:
        return []
    settings = await load_settings(db)
    exhausted_codes = {issue.get("code") for issue in archive.issues or []}
    plans: list[tuple[TrainingLevelProgress, ExamSession, SafetySettings]] = []
    for item in resets:
        name = LEVEL_NAMES[Level(item.level_code)]
        row = level_row(levels, item.level_code)
        if row is None:
            raise AppException(message=f"档案没有{name}的培训记录")
        if row.level_status != LEVEL_PENDING_RETAKE:
            raise AppException(message=f"{name}没有停在「待补考」的考试，不能重置补考")
        sessions = await repository.list_exam_sessions(
            db, archive.id, level_code=item.level_code
        )
        latest = sessions[-1] if sessions else None
        if (
            latest is None
            or latest.status != EXAM_SCORED
            or latest.result != EXAM_RESULT_FAIL
        ):
            raise AppException(message=f"{name}还没有取到不合格的成绩，不能重置补考")
        if Issue.EXAM_RETAKE_EXHAUSTED.value not in exhausted_codes:
            raise AppException(
                message=f"{name}还有补考机会，冷却到期会自动安排，不用重置"
            )
        plans.append((row, latest, settings))
    return plans


async def _apply_exam_resets(
    db: AsyncSession,
    archive: TrainingArchive,
    plans: Sequence[tuple[TrainingLevelProgress, ExamSession, SafetySettings]],
    *,
    operator: Operator,
    reason: str,
) -> int:
    """执行重置补考：异常已在主流程清除并留痕，这里建新场次、重发邀请卡。"""
    issued = 0
    for row, latest, settings in plans:
        new_session = await start_exam_session(
            db,
            archive=archive,
            row=row,
            settings=settings,
            operator=operator,
            at=now(),
            reason=reason,
        )
        score_text = f"{latest.score:g} 分" if latest.score is not None else "无成绩"
        await queue_exam_invite(
            db,
            archive=archive,
            session=new_session,
            settings=settings,
            last_line=f"上次 {score_text}，不合格，这次是重新安排的考试。",
            remaining=retakes_remaining(settings, latest.session_no),
        )
        issued += 1
    return issued


async def _reissue_cards(
    db: AsyncSession,
    archive: TrainingArchive,
    levels: Sequence[TrainingLevelProgress],
    renamed: Sequence[str],
) -> int:
    """培训师换人了：已经发给旧人的任务卡／确认卡作废，给新人再排一张。

    任务卡还没发出去的不用补——收件人是发送时才按档案解析的，自然会发给新人。
    这一级已经做完的也不补：新人没有卡要收。
    同一张卡手动重发过会有好几份：发给旧人的全部作废，新人只补一张。
    """
    if not renamed:
        return 0
    deliveries = await repository.list_card_deliveries(db, archive.id)
    wanted = [
        (card_type, level.value)
        for field in renamed
        for card_type, level in CARDS_AFTER_TRAINER.get(field, ())
    ]
    issued = 0
    for card_type, level_code in wanted:
        audience = _CARD_ROLES[(card_type, level_code)]
        account = getattr(archive, AUDIENCE_ACCOUNT_FIELDS[audience])
        copies = [
            card
            for card in deliveries
            if (card.card_type, card.level_code) == (card_type, level_code)
        ]
        delivered = [card for card in copies if card.status == DELIVERY_SENT]
        stale = [card for card in delivered if card.recipient_feishu_user_id != account]
        if not stale:
            continue  # 没发出去过，或者只是改了姓名的写法、账号没换人
        row = level_row(levels, level_code)
        if row is None or row.level_status == LEVEL_COMPLETED:
            continue
        if card_type == CARD_TEAM_CONFIRM and archive.team_trainer_name:
            continue  # 班组级负责人已经确认过，确认卡不用再发
        for old in stale:
            old.status = DELIVERY_SUPERSEDED
        key = (
            task_key(archive.id, level_code, 1 + len(copies))
            if card_type == CARD_TASK
            else team_confirm_key(archive.id, 1 + len(copies))
        )
        queued = await enqueue_card(
            db,
            archive_id=archive.id,
            card_type=card_type,
            audience=audience,
            dedupe_key=key,
            level_code=level_code,
        )
        issued += int(queued.created)
    return issued


async def correct_archive(
    db: AsyncSession,
    archive_id: uuid.UUID,
    payload: ArchiveCorrectionIn,
    *,
    operator: Operator,
) -> CorrectionResult | None:
    """按白名单更正档案字段与级次记录，逐字段留痕；档案不存在返回 None。"""
    archive = await repository.get_archive(db, archive_id)
    if archive is None:
        return None
    levels = await repository.list_level_progress(db, archive_id)
    level_changes = _plan_level_changes(payload.levels, levels)
    reset_plans = await _plan_exam_resets(db, archive, levels, payload.exam_resets)
    provided = payload.fields.model_fields_set
    changes: list[tuple[str, object, object]] = []
    renamed: list[str] = []
    issues: list[dict[str, Any]] = [dict(issue) for issue in archive.issues or []]

    lookup = AccountLookup(db)

    for field in provided:
        new_value = normalize_name(getattr(payload.fields, field)) or None
        old_value = getattr(archive, field)
        if new_value != old_value:
            setattr(archive, field, new_value)
            changes.append((field, old_value, new_value))
            if field in CARDS_AFTER_TRAINER:
                renamed.append(field)

        spec = NAME_FIELDS.get(field)
        if spec is not None:
            old_id = getattr(archive, spec.id_field)
            # 姓名变了，或账号还空着，才重新解析；姓名没变且账号已有则不动
            if new_value != old_value or old_id is None:
                new_id = await lookup.by_name(
                    new_value, fallback_department=archive.department
                )
                if new_id != old_id:
                    setattr(archive, spec.id_field, new_id)
                    changes.append((spec.id_field, old_id, new_id))
            if new_value is None:
                present = spec.missing_issue
            else:
                present = (
                    spec.unresolved_issue
                    if getattr(archive, spec.id_field) is None
                    else None
                )
            issues = refresh_issue(
                issues,
                (spec.missing_issue, spec.unresolved_issue),
                present,
                field,
            )
        elif field == EMPLOYEE_ID_FIELD:
            issues = refresh_issue(
                issues,
                (Issue.EMPLOYEE_FEISHU_UNRESOLVED,),
                None if new_value else Issue.EMPLOYEE_FEISHU_UNRESOLVED,
                field,
            )

    old_issues = archive.issues or []
    for row, _latest, _settings in reset_plans:
        # 重置即「线下重新培训已完成」：异常标记随之清除（随 issues 的变更留痕）
        issues = refresh_issue(
            issues,
            (Issue.EXAM_RETAKE_EXHAUSTED,),
            None,
            field=exam_issue_field(row.level_code),
        )
    if not changes and not level_changes and not reset_plans and issues == old_issues:
        return CorrectionResult(await _detail(db, archive_id))

    for row, field, _before, after in level_changes:
        setattr(row, field, after)
    if changes or level_changes:
        touch_transit(archive, now())  # 级次记录、培训师姓名变了，中转表的状态／学时／待办提示要跟上
    if issues != old_issues:
        archive.issues = issues or None
        changes.append(("issues", old_issues, issues or None))
    await db.flush()

    for name, before, after in changes:
        await record_change(
            db,
            archive_id=archive_id,
            entity=ENTITY_ARCHIVE,
            entity_id=str(archive_id),
            field_name=name,
            old_value=before,
            new_value=after,
            operator=operator,
            reason=payload.reason,
        )
    for row, name, before, after in level_changes:
        await record_change(
            db,
            archive_id=archive_id,
            entity=ENTITY_LEVEL_PROGRESS,
            entity_id=str(row.id),
            field_name=name,
            old_value=before,
            new_value=after,
            operator=operator,
            reason=payload.reason,
        )
    reissued = await _reissue_cards(db, archive, levels, renamed)
    reset_issued = await _apply_exam_resets(
        db, archive, reset_plans, operator=operator, reason=payload.reason
    )
    return CorrectionResult(await _detail(db, archive_id), reissued + reset_issued)


async def _detail(db: AsyncSession, archive_id: uuid.UUID) -> ArchiveDetailOut:
    """更正之后的档案详情；档案在更正途中被删了就按不存在处理。"""
    detail = await archive_query.get_archive_detail(db, archive_id)
    if detail is None:
        raise AppException(status_code=status.HTTP_404_NOT_FOUND, message="档案不存在")
    return detail
