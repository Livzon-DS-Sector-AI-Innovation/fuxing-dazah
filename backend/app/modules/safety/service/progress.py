"""档案总状态与「待办提示」：都由级次状态推出来，改完级次后统一在这里刷新。

总状态主线是 待启动 → 引导中 → 待签上岗证；发给员工的卡（欢迎卡、上课通知卡）有
触达不了的，在待启动、引导中之上显示旁支「触达失败」，送达后回到主线。
已终止、已归档的档案不归这里管，一律不动。
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.safety import repository
from app.modules.safety.constants import (
    LEVEL_COMPLETED,
    LEVEL_NAMES,
    LEVEL_ORDER,
    LEVEL_PENDING_EXAM,
    LEVEL_PENDING_RESULT,
    LEVEL_PENDING_RETAKE,
    LEVEL_PENDING_SCHEDULE,
    LEVEL_PENDING_SIGN,
    LEVEL_PENDING_START,
    LEVEL_TRAINING,
    SIGN_CAPTURED,
    SIGN_ROLE_EDUCATEE,
    SIGN_ROLE_EDUCATOR,
    STATUS_IN_PROGRESS,
    STATUS_PENDING_START,
    STATUS_PENDING_WORK_CERT,
    STATUS_STALLED,
    STATUS_UNREACHED,
    Issue,
    Level,
)
from app.modules.safety.models import (
    SignRecord,
    TrainingArchive,
    TrainingLevelProgress,
)
from app.modules.safety.service.change_log import (
    ENTITY_ARCHIVE,
    ENTITY_LEVEL_PROGRESS,
    Operator,
    record_change,
)
from app.modules.safety.service.config import SafetySettings

#: 总状态由系统刷新的范围：主线三个状态加「触达失败」旁支
MANAGED_OVERALL_STATUSES = frozenset(
    {STATUS_PENDING_START, STATUS_IN_PROGRESS, STATUS_PENDING_WORK_CERT, STATUS_UNREACHED}
)

#: 级次级培训师的「拟定」姓名在档案上的字段（确认前先用它）
_PLANNED_TRAINER_FIELD: dict[Level, str] = {
    Level.COMPANY: "company_trainer_name",
    Level.DEPARTMENT: "department_trainer_name",
    Level.TEAM: "team_trainer_name",
}

TASK_CARD_DELIVERED_REASON = "任务卡已送达"
EXAM_INVITE_DELIVERED_REASON = "考试邀请卡送达"


def trainer_name(archive: TrainingArchive, row: TrainingLevelProgress) -> str | None:
    """这一级的培训师姓名：确认过的优先，没有就用档案上的拟定姓名。"""
    return row.trainer_confirmed_name or getattr(
        archive, _PLANNED_TRAINER_FIELD[Level(row.level_code)]
    )


def main_status(levels: Sequence[TrainingLevelProgress]) -> str:
    """主线总状态：三级都完成＝待签上岗证；有一级离开「待启动」＝引导中；否则待启动。"""
    statuses = {row.level_code: row.level_status for row in levels}
    if all(statuses.get(level.value) == LEVEL_COMPLETED for level in LEVEL_ORDER):
        return STATUS_PENDING_WORK_CERT
    if any(statuses.get(level.value) not in (None, LEVEL_PENDING_START) for level in LEVEL_ORDER):
        return STATUS_IN_PROGRESS
    return STATUS_PENDING_START


def overall_status_for(
    archive: TrainingArchive, levels: Sequence[TrainingLevelProgress], *, unreached: bool
) -> str | None:
    """该显示的总状态；档案不在系统刷新的范围里（已终止、已归档）返回 None。

    「停滞」也在刷新范围里：档案一有进展（刷新被调用）就回主线状态；触达失败
    优先于停滞。
    """
    if (
        archive.overall_status not in MANAGED_OVERALL_STATUSES
        and archive.overall_status != STATUS_STALLED
    ):
        return None
    main = main_status(levels)
    if unreached and main in (STATUS_PENDING_START, STATUS_IN_PROGRESS):
        return STATUS_UNREACHED
    return main


def todo_hint(
    archive: TrainingArchive,
    levels: Sequence[TrainingLevelProgress],
    *,
    sign_records: Sequence[SignRecord] | None = None,
) -> str | None:
    """中转表的「待办提示」：第一件没做完的事等谁做什么。只写文案，不主动提醒。

    签字段的文案按本级两个签字点的取证状态区分：等两个人／等员工／等培训师。
    """
    by_code = {row.level_code: row for row in levels}
    for level in LEVEL_ORDER:
        row = by_code.get(level.value)
        if row is None or row.level_status == LEVEL_COMPLETED:
            continue
        name = LEVEL_NAMES[level]
        trainer = trainer_name(archive, row)
        if row.level_status == LEVEL_PENDING_START:
            if level is Level.TEAM and not trainer:
                return "等部门级培训师确认班组级培训负责人"
            return f"等{name}培训任务卡送达"
        who = f"{name}培训师（{trainer}）" if trainer else f"{name}培训师"
        if row.level_status == LEVEL_PENDING_SCHEDULE:
            return f"等{who}约课"
        if row.level_status == LEVEL_TRAINING:
            return f"等{who}确认培训完成"
        if row.level_status == LEVEL_PENDING_EXAM:
            return f"等{name}考试邀请送达"
        if row.level_status == LEVEL_PENDING_RESULT:
            return "等员工作答考试"
        if row.level_status == LEVEL_PENDING_RETAKE:
            exhausted_codes = {issue.get("code") for issue in archive.issues or []}
            if Issue.EXAM_RETAKE_EXHAUSTED.value in exhausted_codes:
                return "补考次数已用完，等安环科处理"
            return "等补考冷却结束，自动安排补考"
        if row.level_status == LEVEL_PENDING_SIGN:
            return _pending_sign_hint(archive, row, sign_records)
        return f"{name}：{row.level_status}"
    if main_status(levels) == STATUS_PENDING_WORK_CERT:
        manager_captured = any(
            record.level_code == "work_cert"
            and record.sign_role == "manager"
            and record.status == SIGN_CAPTURED
            for record in (sign_records or [])
        )
        if manager_captured:
            return "上岗证已签，等安环科终审归档"
        return "三级培训已完成，等部门经理签上岗证"
    return None


def _pending_sign_hint(
    archive: TrainingArchive,
    row: TrainingLevelProgress,
    sign_records: Sequence[SignRecord] | None,
) -> str:
    """「待签字」的文案：按本级两个签字点谁还没取证来写。"""
    captured = {
        record.sign_role: record.status == SIGN_CAPTURED
        for record in (sign_records or [])
        if record.level_code == row.level_code
    }
    trainer = trainer_name(archive, row)
    trainer_label = f"培训师（{trainer}）" if trainer else "培训师"
    employee_done = captured.get(SIGN_ROLE_EDUCATEE, False)
    trainer_done = captured.get(SIGN_ROLE_EDUCATOR, False)
    if employee_done and trainer_done:
        # 瞬时状态：取证通过即放行，正常看不到这条
        return f"{LEVEL_NAMES[Level(row.level_code)]}签字已齐，等系统放行下一级"
    if employee_done:
        return f"等{trainer_label}签字"
    if trainer_done:
        return f"等{archive.name}签字"
    return f"等{archive.name}与{trainer_label}签字"


def touch_transit(archive: TrainingArchive, at: datetime) -> None:
    """标记档案的中转表行待更新：凡是影响中转表内容的修改，提交前都要调它。"""
    archive.transit_dirty_at = at


def employee_can_open_archive(archive: TrainingArchive, settings: SafetySettings) -> bool:
    """本人打不打得开自己在中转表里的那一行。

    没做权限初始化时谁都打得开（沿用中转表原有的分享设置）；做了之后必须是已经给他
    授权过的账号——没进「员工」角色的协作者什么都看不到。
    """
    if not settings.access_enabled:
        return True
    return bool(archive.feishu_user_id) and archive.access_granted_to == archive.feishu_user_id


async def refresh_overall_status(
    db: AsyncSession,
    archive: TrainingArchive,
    levels: Sequence[TrainingLevelProgress],
    *,
    at: datetime,
    reason: str,
) -> bool:
    """按级次状态与触达情况重算总状态并写回；变了才留痕、标记中转表待更新。

    返回总状态有没有变。archive、levels 须是本会话里刚读出来的对象。
    """
    unreached = await repository.has_unreached_employee_cards(db, archive.id)
    target = overall_status_for(archive, levels, unreached=unreached)
    if target is None or target == archive.overall_status:
        return False
    old = archive.overall_status
    archive.overall_status = target
    await record_change(
        db,
        archive_id=archive.id,
        entity=ENTITY_ARCHIVE,
        entity_id=str(archive.id),
        field_name="overall_status",
        old_value=old,
        new_value=target,
        operator=Operator.system(),
        reason=reason,
    )
    touch_transit(archive, at)
    return True


async def mark_task_card_delivered(
    db: AsyncSession, archive: TrainingArchive, level_code: str, *, at: datetime
) -> bool:
    """任务卡送达：该级「待启动 → 待约课」，记本级开始日，留痕（系统）。

    该级已经不在「待启动」（比如同一张卡重发了一次）就不动，返回 False。
    级次状态变了就标记中转表待更新——部门级、班组级送达时总状态不变（还是「引导中」），
    但级次状态和「待办提示」都变了。
    """
    levels = await repository.list_level_progress(db, archive.id)
    row = next((item for item in levels if item.level_code == level_code), None)
    if row is None or row.level_status != LEVEL_PENDING_START:
        return False
    old = row.level_status
    row.level_status = LEVEL_PENDING_SCHEDULE
    row.level_started_date = at.date()
    await record_change(
        db,
        archive_id=archive.id,
        entity=ENTITY_LEVEL_PROGRESS,
        entity_id=str(row.id),
        field_name="level_status",
        old_value=old,
        new_value=LEVEL_PENDING_SCHEDULE,
        operator=Operator.system(),
        reason=TASK_CARD_DELIVERED_REASON,
    )
    touch_transit(archive, at)
    await refresh_overall_status(
        db, archive, levels, at=at, reason=TASK_CARD_DELIVERED_REASON
    )
    return True


async def mark_exam_invite_delivered(
    db: AsyncSession, archive: TrainingArchive, level_code: str, *, at: datetime
) -> bool:
    """考试邀请卡送达：该级「待考试／待补考 → 待成绩回流」，留痕（系统）。

    首次邀请从「待考试」来，补考卡从「待补考」来；其他状态（比如取分流程先到了）
    不动，返回 False。
    """
    levels = await repository.list_level_progress(db, archive.id)
    row = next((item for item in levels if item.level_code == level_code), None)
    if row is None or row.level_status not in (LEVEL_PENDING_EXAM, LEVEL_PENDING_RETAKE):
        return False
    old = row.level_status
    row.level_status = LEVEL_PENDING_RESULT
    await record_change(
        db,
        archive_id=archive.id,
        entity=ENTITY_LEVEL_PROGRESS,
        entity_id=str(row.id),
        field_name="level_status",
        old_value=old,
        new_value=LEVEL_PENDING_RESULT,
        operator=Operator.system(),
        reason=EXAM_INVITE_DELIVERED_REASON,
    )
    touch_transit(archive, at)
    return True


def level_row(
    levels: Sequence[TrainingLevelProgress], level_code: str | None
) -> TrainingLevelProgress | None:
    """级次进度里某一级的那一行。"""
    return next((row for row in levels if row.level_code == level_code), None)


def content_items(row: TrainingLevelProgress) -> list[str]:
    """这一级的培训内容清单（建档时的快照）。"""
    snapshot: list[dict[str, Any]] = row.training_content_snapshot or []
    return [str(item.get("text", "")) for item in snapshot]
