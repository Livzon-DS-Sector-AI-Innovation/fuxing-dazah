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

import logging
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
    AUDIENCE_DEPT_MANAGER,
    AUDIENCE_DEPT_TRAINER,
    AUDIENCE_TEAM_TRAINER,
    CARD_FINAL,
    CARD_TASK,
    CARD_TEAM_CONFIRM,
    CARD_WORK_CERT,
    DELIVERY_PENDING,
    DELIVERY_SENT,
    DELIVERY_SUPERSEDED,
    EXAM_RESULT_FAIL,
    EXAM_SCORED,
    LEVEL_COMPLETED,
    LEVEL_NAMES,
    LEVEL_PENDING_RETAKE,
    LEVEL_PENDING_SCHEDULE,
    LEVEL_PENDING_SIGN,
    LEVEL_PENDING_START,
    SIGN_LEVEL_WORK_CERT,
    SIGN_ROLE_MANAGER,
    SIGN_ROW_PENDING,
    SIGN_VOIDED,
    STATUS_ARCHIVED,
    Issue,
    Level,
    exam_issue_field,
)
from app.modules.safety.feishu.bitable_client import BitableClient
from app.modules.safety.feishu.cards import final_review_card
from app.modules.safety.feishu.client import FeishuError
from app.modules.safety.models import (
    ExamSession,
    SignRecord,
    TrainingArchive,
    TrainingLevelProgress,
)
from app.modules.safety.schemas import (
    ArchiveCorrectionIn,
    ArchiveDetailOut,
    ExamResetIn,
    LevelCorrectionIn,
    SignResetIn,
)
from app.modules.safety.service import archive_query
from app.modules.safety.service.change_log import (
    ENTITY_ARCHIVE,
    ENTITY_LEVEL_PROGRESS,
    ENTITY_SIGN_RECORD,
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


logger = logging.getLogger(__name__)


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

#: 姓名（换人）字段 → 换人时要处理的卡：(卡片类型, 级次；上岗证卡不挂在级次上，级次为 None)
CARDS_AFTER_RENAME: dict[str, tuple[tuple[str, str | None], ...]] = {
    "company_trainer_name": ((CARD_TASK, Level.COMPANY.value),),
    "department_trainer_name": (
        (CARD_TASK, Level.DEPARTMENT.value),
        (CARD_TEAM_CONFIRM, Level.TEAM.value),
    ),
    "team_trainer_name": ((CARD_TASK, Level.TEAM.value),),
    "department_manager_name": ((CARD_WORK_CERT, None),),
}

#: (卡片类型, 级次) → 受众（收件人的账号字段按受众在 AUDIENCE_ACCOUNT_FIELDS 里查）
_CARD_ROLES: dict[tuple[str, str | None], str] = {
    (CARD_TASK, Level.COMPANY.value): AUDIENCE_COMPANY_TRAINER,
    (CARD_TASK, Level.DEPARTMENT.value): AUDIENCE_DEPT_TRAINER,
    (CARD_TASK, Level.TEAM.value): AUDIENCE_TEAM_TRAINER,
    (CARD_TEAM_CONFIRM, Level.TEAM.value): AUDIENCE_DEPT_TRAINER,
    (CARD_WORK_CERT, None): AUDIENCE_DEPT_MANAGER,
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
            # 「这次考完还剩几次」按新场次算；重置是额外的机会，超了按 0 显示
            remaining=max(0, retakes_remaining(settings, new_session.session_no)),
        )
        issued += 1
    return issued


async def _reissue_cards(
    db: AsyncSession,
    archive: TrainingArchive,
    levels: Sequence[TrainingLevelProgress],
    renamed: Sequence[str],
) -> int:
    """培训师／部门经理换人了：已经发给旧人的卡作废，该补的给新人补一张。

    任务卡还没发出去的不用补——收件人是发送时才按档案解析的，自然会发给新人。
    这一级已经做完的也不补：新人没有卡要收。
    同一张卡手动重发过会有好几份：发给旧人的全部作废，新人只补一张。
    上岗证卡只作废旧卡，不在这里补：新卡要等作废重建的签字行建好、授权后由
    建行步排（卡上的深链要跳到新行），作废重建本身在 _void_sign_records 里。
    """
    if not renamed:
        return 0
    deliveries = await repository.list_card_deliveries(db, archive.id)
    wanted = [
        (card_type, level_code)
        for field in renamed
        for card_type, level_code in CARDS_AFTER_RENAME.get(field, ())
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
        if level_code is None:
            for old in stale:
                old.status = DELIVERY_SUPERSEDED
            continue  # 上岗证卡：换经理即作废（不挂级次），新卡由建行步在重建的行上排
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
    client: BitableClient | None = None,
) -> CorrectionResult | None:
    """按白名单更正档案字段与级次记录，逐字段留痕；档案不存在返回 None。

    已归档的档案一律拒绝（入档即固定；一期没有撤销归档）。换签字人时该人名下的
    签字行作废、该级回「待签字」重签（拍板⑦）；sign_resets 强制重置某个签字点。
    """
    archive = await repository.get_archive(db, archive_id)
    if archive is None:
        return None
    if archive.overall_status == STATUS_ARCHIVED:
        raise AppException(
            status.HTTP_400_BAD_REQUEST,
            "档案已归档，不能再更正（入档即固定；一期没有撤销归档）",
        )
    levels = await repository.list_level_progress(db, archive_id)
    level_changes = _plan_level_changes(payload.levels, levels)
    reset_plans = await _plan_exam_resets(db, archive, levels, payload.exam_resets)
    sign_reset_plans = await _plan_sign_resets(db, archive, payload.sign_resets)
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
            if field in CARDS_AFTER_RENAME:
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
                    # 只补账号（空→有值）也走换人联动（顺手修 3）：签字点的
                    # 应签人跟着现任走，_renamed_sign_points 认账号字段
                    renamed.append(spec.id_field)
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
    renamed_sign_points = _renamed_sign_points(renamed)
    # get_sign_record 只回活行：换回原经理／二次换人时拿到的也是现任那行，不会漏作废
    void_plans = list(
        await _records_for_points(db, archive_id, renamed_sign_points)
    )
    if (
        not changes
        and not level_changes
        and not reset_plans
        and not sign_reset_plans
        and not void_plans
        and issues == old_issues
    ):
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
    await _stale_final_card(db, client, archive)  # 终审卡在途时档案被更正：原地更新「终审暂缓」
    reissued = await _reissue_cards(db, archive, levels, renamed)
    reset_issued = await _apply_exam_resets(
        db, archive, reset_plans, operator=operator, reason=payload.reason
    )
    # 换签字人：该人名下的签字行作废（删行；已取证的也作废留证据）、该级回「待签字」
    voided = await _void_sign_records(
        db, client, archive, levels, void_plans, operator=operator, reason=payload.reason
    )
    # 安环科强制重置某个签字点：同上，另开新行
    reset_sign_issued = await _void_sign_records(
        db, client, archive, levels, sign_reset_plans, operator=operator, reason=payload.reason
    )
    return CorrectionResult(
        await _detail(db, archive_id),
        reissued + reset_issued + voided + reset_sign_issued,
    )


async def _detail(db: AsyncSession, archive_id: uuid.UUID) -> ArchiveDetailOut:
    """更正之后的档案详情；档案在更正途中被删了就按不存在处理。"""
    detail = await archive_query.get_archive_detail(db, archive_id)
    if detail is None:
        raise AppException(status_code=status.HTTP_404_NOT_FOUND, message="档案不存在")
    return detail


# ── 签字点的更正联动（M4，07 卡）──

#: 换人字段 → 受影响的签字点（该人名下的行作废、重建重发）
_RENAMED_SIGN_POINTS: dict[str, tuple[str, str]] = {
    "company_trainer_name": ("company", "educator"),
    "company_trainer_feishu_user_id": ("company", "educator"),
    "department_trainer_name": ("department", "educator"),
    "department_trainer_feishu_user_id": ("department", "educator"),
    "team_trainer_name": ("team", "educator"),
    "team_trainer_feishu_user_id": ("team", "educator"),
    "department_manager_name": (SIGN_LEVEL_WORK_CERT, SIGN_ROLE_MANAGER),
    "department_manager_feishu_user_id": (SIGN_LEVEL_WORK_CERT, SIGN_ROLE_MANAGER),
}

SIGN_RESET_REASON = "更正重置签字点"


def _renamed_sign_points(renamed: Sequence[str]) -> list[tuple[str, str]]:
    """换人字段对应的签字点（去重、按常量顺序）。"""
    points = {_RENAMED_SIGN_POINTS[field] for field in renamed if field in _RENAMED_SIGN_POINTS}
    return sorted(points)


async def _records_for_points(
    db: AsyncSession, archive_id: uuid.UUID, points: Sequence[tuple[str, str]]
) -> list[SignRecord]:
    records: list[SignRecord] = []
    for level_code, sign_role in points:
        record = await repository.get_sign_record(db, archive_id, level_code, sign_role)
        if record is not None:
            records.append(record)
    return records


async def _plan_sign_resets(
    db: AsyncSession, archive: TrainingArchive, items: Sequence[SignResetIn]
) -> list[SignRecord]:
    """重置签字点的计划：签字点必须有活行（get_sign_record 不回作废行）。"""
    plans: list[SignRecord] = []
    for item in items:
        record = await repository.get_sign_record(
            db, archive.id, item.level_code, item.sign_role
        )
        if record is None:
            raise AppException(
                status.HTTP_400_BAD_REQUEST,
                f"签字点不存在：{item.level_code}/{item.sign_role}",
            )
        plans.append(record)
    return plans


async def _void_sign_records(
    db: AsyncSession,
    client: BitableClient | None,
    archive: TrainingArchive,
    levels: Sequence[TrainingLevelProgress],
    records: Sequence[SignRecord],
    *,
    operator: Operator,
    reason: str,
) -> int:
    """作废一个签字点：删行、记录状态「已作废」（证据留存）、另开新点、该级回「待签字」。

    新点的卡版次接着旧的走（card_edition 继承），去重键不撞旧卡。
    已归档的档案进不来（correct_archive 顶部已拒）。client 缺席时删不了飞书侧的行
    （记日志、行留给人工清理），平台侧照常作废重建。
    """
    if not records:
        return 0
    count = 0
    touched_levels: set[str] = set()
    settings = await load_settings(db)
    for record in records:
        old_status = record.status
        record.status = SIGN_VOIDED
        await db.flush()  # 钉死「先 UPDATE 后 INSERT」：部分唯一索引不拦作废行，但顺序要确定
        await record_change(
            db,
            archive_id=archive.id,
            entity=ENTITY_SIGN_RECORD,
            entity_id=str(record.id),
            field_name="status",
            old_value=old_status,
            new_value=SIGN_VOIDED,
            operator=operator,
            reason=reason,
        )
        if (
            record.level_code == SIGN_LEVEL_WORK_CERT
            and archive.approved_work_date is not None
        ):
            # 上岗证行作废＝旧经理的批准不再算数（含换经理与安环科重置），日期随行清掉
            old_date = archive.approved_work_date
            archive.approved_work_date = None
            await record_change(
                db,
                archive_id=archive.id,
                entity=ENTITY_ARCHIVE,
                entity_id=str(archive.id),
                field_name="approved_work_date",
                old_value=old_date,
                new_value=None,
                operator=operator,
                reason=reason,
            )
        if client is not None and record.bitable_record_id:
            try:
                await client.delete_record(
                    settings.bitable_app_token,
                    settings.bitable_table_ids["sign"],
                    record.bitable_record_id,
                )
            except FeishuError as exc:
                # 删不掉的行留给人工清理；平台侧照常作废重建。
                # 补一条可见留痕（整改 #5）：只记日志的话，安环科在页面和
                # 卡片上都看不到这行残留，建行查重还会因应签人不符拒认它
                logger.warning("safety 更正作废签字行删行失败：%s", exc)
                await record_change(
                    db,
                    archive_id=archive.id,
                    entity=ENTITY_SIGN_RECORD,
                    entity_id=str(record.id),
                    field_name="feishu_row",
                    old_value=record.bitable_record_id,
                    new_value=None,
                    operator=operator,
                    reason=f"飞书侧旧行未删除（{exc.code}），需人工清理",
                )
        # 换签字人的重建：应签人从档案现取（更正事务里字段已更新）；
        # 安环科重置（同人）时档案没变，现取结果与旧快照一致，两种路径共用
        signee_name, signee_account = await _fresh_signee(db, archive, record)
        new_record = SignRecord(
            archive_id=archive.id,
            level_code=record.level_code,
            sign_role=record.sign_role,
            signee_name=signee_name,
            signee_feishu_user_id=signee_account,
            status=SIGN_ROW_PENDING,
            card_edition=record.card_edition,  # 版次接着走，不撞旧卡的键
        )
        db.add(new_record)
        await db.flush()
        await record_change(
            db,
            archive_id=archive.id,
            entity=ENTITY_SIGN_RECORD,
            entity_id=str(new_record.id),
            field_name="status",
            old_value=None,
            new_value=SIGN_ROW_PENDING,
            operator=operator,
            reason=reason,
        )
        touched_levels.add(record.level_code)
        count += 1
    for level_code in touched_levels:
        if level_code == SIGN_LEVEL_WORK_CERT:
            continue  # 上岗证点不挂在级次行上
        row = next((r for r in levels if r.level_code == level_code), None)
        if row is not None and row.level_status == LEVEL_COMPLETED:
            old = row.level_status
            row.level_status = LEVEL_PENDING_SIGN
            await record_change(
                db,
                archive_id=archive.id,
                entity=ENTITY_LEVEL_PROGRESS,
                entity_id=str(row.id),
                field_name="level_status",
                old_value=old,
                new_value=LEVEL_PENDING_SIGN,
                operator=operator,
                reason=reason,
            )
    touch_transit(archive, now())
    return count


async def _fresh_signee(
    db: AsyncSession, archive: TrainingArchive, record: SignRecord
) -> tuple[str | None, str | None]:
    """按签字点从档案现取应签人（姓名＋账号）；现取为空时退回旧快照。"""
    from app.modules.safety.constants import SIGN_ROLE_EDUCATEE
    from app.modules.safety.service.progress import trainer_name
    from app.modules.safety.service.sign_flow import TRAINER_ACCOUNT_FIELD

    name: str | None = None
    account: str | None = None
    if record.sign_role == SIGN_ROLE_EDUCATEE:
        name, account = archive.name, archive.feishu_user_id
    elif record.sign_role == SIGN_ROLE_MANAGER:
        name, account = (
            archive.department_manager_name,
            archive.department_manager_feishu_user_id,
        )
    else:
        levels = await repository.list_level_progress(db, archive.id)
        row = next((r for r in levels if r.level_code == record.level_code), None)
        name = trainer_name(archive, row) if row is not None else None
        account = getattr(archive, TRAINER_ACCOUNT_FIELD.get(record.level_code, ""), None)
    name = normalize_name(str(name)) if name else None
    account = str(account) if account else None
    return (
        name or record.signee_name,
        account or record.signee_feishu_user_id,
    )


async def _stale_final_card(
    db: AsyncSession, client: BitableClient | None, archive: TrainingArchive
) -> None:
    """终审卡在途期间档案被更正：把已发的那张原地更新成「终审暂缓」形态（尽力而为）。

    卡面更新需要卡片客户端；更新失败只记日志。更正涉及的签字点重取后，
    `_after_work_cert` 会按已有张数升版次重新发终审卡。
    """
    deliveries = await repository.list_card_deliveries(db, archive.id)
    finals = [card for card in deliveries if card.card_type == CARD_FINAL]
    if not finals:
        return
    stale = [card for card in finals if card.status in (DELIVERY_SENT, DELIVERY_PENDING)]
    if not stale:
        return
    card = stale[-1]
    payload = card.payload or {}
    view = final_review_card(
        employee=archive.name,
        archive_no=archive.archive_no,
        levels_line=str(payload.get("levels_line") or ""),
        signs_line=str(payload.get("signs_line") or ""),
        issues_lines=list(payload.get("issues_lines") or []),
        changed=True,
    )
    if client is None or not card.message_id:
        return
    try:
        from app.modules.safety.feishu.card_client import open_card_client

        await open_card_client().update_card(card.message_id, view)
        await record_change(
            db,
            archive_id=archive.id,
            entity=ENTITY_SIGN_RECORD,
            entity_id=str(card.id),
            field_name="card",
            old_value="终审在途",
            new_value="终审暂缓（档案有变更）",
            operator=Operator.system(),
            reason="档案更正，终审卡原地更新",
        )
    except Exception as exc:  # noqa: BLE001 — 尽力而为
        logger.warning("safety 终审卡原地更新失败：%s", exc)
