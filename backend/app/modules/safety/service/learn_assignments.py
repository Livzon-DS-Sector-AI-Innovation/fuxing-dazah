"""指派学习任务（L2）：批量建任务＋发学习任务卡；撤回／重置／改截止／重发卡。

目标人在 HR 的在职员工里展开（按工号或按部门，部门名归一后匹配）；重复指派
跳过未完成的人；没有平台账号的人建任务但发不出卡（标「触达失败」）。有在建
档案就挂档案 id 与级次（课程「通用」挂档案当前级），L3 汇总按这两列取数。
任务卡走现有出口表：去重键 ``learn_task:{任务id}:{版次}``，重发卡版次 +1。
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy import insert as sa_insert
from sqlalchemy import update as sa_update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.dml import Insert

from app.core.exceptions import AppException, NotFoundException
from app.core.time import APP_TZ, now
from app.modules.hr import public_api as hr
from app.modules.safety.constants import (
    ASSIGNMENT_COMPLETED,
    ASSIGNMENT_NOT_STARTED,
    ASSIGNMENT_OPEN_STATUSES,
    ASSIGNMENT_RECALLED,
    ASSIGNMENT_SOURCE_BY_LEVEL,
    ASSIGNMENT_SOURCE_MANUAL,
    CARD_LEARN_TASK,
    EVENT_ASSIGNMENT_RECALLED,
    EVENT_ASSIGNMENT_RESET,
    LEVEL_COMPLETED,
    LEVEL_ORDER,
    SESSION_ACTIVE_STATUSES,
    SESSION_END_NORMAL,
    SESSION_END_RECALLED,
    SESSION_ENDED,
    STATUS_ARCHIVED,
    STATUS_TERMINATED,
)
from app.modules.safety.models import (
    LearnAssignment,
    LearnCourse,
    LearnEvent,
    LearnLesson,
    LearnLessonProgress,
    LearnSession,
    TrainingArchive,
    TrainingLevelProgress,
)
from app.modules.safety.repository import load_identity_rows
from app.modules.safety.service import outbox
from app.modules.safety.service.change_log import Operator, record_change
from app.modules.safety.service.config import load_settings
from app.modules.safety.service.identity import IdentityResolver

logger = logging.getLogger(__name__)

#: 留痕的实体名（对照 learn_course 的口径）
ENTITY_LEARN_ASSIGNMENT = "learn_assignment"
ASSIGNMENT_MAINTENANCE_REASON = "在线学习指派"

ACTIVE_ASSIGNMENT_STATUSES = ASSIGNMENT_OPEN_STATUSES  # 未完成（与门槛/催办/唯一索引同口径）


def learn_task_key(assignment_id: uuid.UUID, version: int) -> str:
    return f"learn_task:{assignment_id}:{version}"


def _level_label(level_tag: str) -> str:
    labels = {"company": "公司级", "department": "部门级", "team": "班组级", "common": "通用"}
    return labels.get(level_tag, level_tag)


#: 在职名单里对不上的目标（unknown_targets）的 reason 文案
UNKNOWN_EMPLOYEE_REASON = "在职员工里找不到（工号有误或已离职）"
UNKNOWN_DEPARTMENT_REASON = "在职员工里没有这个部门"


@dataclass(slots=True)
class AssignOutcome:
    """一次批量指派的结果：建了几条、跳过谁、谁没有平台账号、谁对不上。"""

    created: list[LearnAssignment] = field(default_factory=list)
    skipped: list[dict[str, str]] = field(default_factory=list)
    no_account: list[str] = field(default_factory=list)
    # 在职名单里找不到的目标（工号/部门）：工号 dict 带 employee_no、部门 dict 带
    # department，都带 reason。不混进 skipped——skipped 是「人在、任务已有」
    unknown_targets: list[dict[str, str]] = field(default_factory=list)

    def as_summary(self) -> str:
        summary = (
            f"新建 {len(self.created)}，跳过 {len(self.skipped)}，"
            f"无平台账号 {len(self.no_account)}"
        )
        if self.unknown_targets:
            summary += f"，找不到 {len(self.unknown_targets)}"
        return summary


async def get_assignment(db: AsyncSession, assignment_id: uuid.UUID) -> LearnAssignment | None:
    stmt = select(LearnAssignment).where(
        LearnAssignment.id == assignment_id,
        LearnAssignment.is_deleted.is_(False),
    )
    return (await db.execute(stmt)).scalar_one_or_none()


async def _require_assignment(db: AsyncSession, assignment_id: uuid.UUID) -> LearnAssignment:
    assignment = await get_assignment(db, assignment_id)
    if assignment is None:
        raise NotFoundException("学习任务", str(assignment_id))
    return assignment


async def _find_alive_archive(
    db: AsyncSession, employee_no: str
) -> TrainingArchive | None:
    """这个人「在建」的档案：未归档、未终止的活档案（唯一键保证至多一份）。"""
    stmt = select(TrainingArchive).where(
        TrainingArchive.employee_number == employee_no,
        TrainingArchive.is_deleted.is_(False),
        TrainingArchive.overall_status.not_in([STATUS_ARCHIVED, STATUS_TERMINATED]),
    )
    return (await db.execute(stmt)).scalars().first()


async def _archive_current_level(db: AsyncSession, archive: TrainingArchive) -> str | None:
    """档案当前所在的级：按公司→部门→班组顺序，第一个还没完成的级。

    三级全部完成时落到**最后完成的一级**（公司→部门→班组顺序里最后存在的那级）：
    这时再补指派通用课，``archive_level`` 仍要是一个具体级次——培训记录汇总、
    中转表文案、导出明细、完成门槛、催办检测都按 ``archive_level == 级次`` 取数，
    落 None 会让这条任务从档案的每一处消失、只在工人端可见。
    档案一行级次都没有时维持 None（本来就没有可挂的级）。
    """
    rows = (
        await db.execute(
            select(TrainingLevelProgress).where(
                TrainingLevelProgress.archive_id == archive.id,
                TrainingLevelProgress.is_deleted.is_(False),
            )
        )
    ).scalars().all()
    by_code = {row.level_code: row for row in rows}
    last_finished: str | None = None
    for level in LEVEL_ORDER:
        row = by_code.get(level.value)
        if row is None:
            continue
        if row.level_status != LEVEL_COMPLETED:
            return level.value
        last_finished = level.value
    return last_finished


async def _resolve_archive_link(
    db: AsyncSession, employee_no: str, level_tag: str
) -> tuple[uuid.UUID | None, str | None]:
    """任务要挂的（档案 id, 级次）：课程级次对齐；通用课挂档案当前级（Q7 甲）。"""
    archive = await _find_alive_archive(db, employee_no)
    if archive is None:
        return None, None
    if level_tag == "common":
        return archive.id, await _archive_current_level(db, archive)
    return archive.id, level_tag


async def _unfinished_assignment_exists(
    db: AsyncSession, employee_no: str, course_id: uuid.UUID
) -> bool:
    stmt = (
        select(func.count())
        .select_from(LearnAssignment)
        .where(
            LearnAssignment.employee_no == employee_no,
            LearnAssignment.course_id == course_id,
            LearnAssignment.is_deleted.is_(False),
            LearnAssignment.status.in_(ACTIVE_ASSIGNMENT_STATUSES),
        )
    )
    return int((await db.execute(stmt)).scalar_one()) > 0


async def _find_open_assignment(
    db: AsyncSession, employee_no: str, course_id: uuid.UUID
) -> LearnAssignment | None:
    """同人同课的未完成任务（未删除；重置与跨档案遗留判断用）。"""
    stmt = (
        select(LearnAssignment)
        .where(
            LearnAssignment.employee_no == employee_no,
            LearnAssignment.course_id == course_id,
            LearnAssignment.is_deleted.is_(False),
            LearnAssignment.status.in_(ACTIVE_ASSIGNMENT_STATUSES),
        )
        .order_by(LearnAssignment.created_at, LearnAssignment.id)
    )
    return (await db.execute(stmt)).scalars().first()


async def _unfinished_assignment_exists_except(
    db: AsyncSession, assignment: LearnAssignment
) -> bool:
    """同人同课有没有**别的**未完成任务（重置前的检查；重置会把本任务置回未完成）。"""
    stmt = (
        select(func.count())
        .select_from(LearnAssignment)
        .where(
            LearnAssignment.employee_no == assignment.employee_no,
            LearnAssignment.course_id == assignment.course_id,
            LearnAssignment.id != assignment.id,
            LearnAssignment.is_deleted.is_(False),
            LearnAssignment.status.in_(ACTIVE_ASSIGNMENT_STATUSES),
        )
    )
    return int((await db.execute(stmt)).scalar_one()) > 0


def _card_payload(assignment: LearnAssignment, deadline_at: datetime | None) -> dict[str, object]:
    deadline = (
        deadline_at.astimezone(APP_TZ).strftime("%Y-%m-%d") if deadline_at is not None else ""
    )
    return {
        "assignment_id": str(assignment.id),
        "course_title": assignment.course_title,
        "level_label": _level_label(assignment.level_tag),
        "is_required": assignment.is_required,
        "deadline": deadline,
    }


async def _enqueue_learn_task(
    db: AsyncSession, assignment: LearnAssignment, *, deadline_at: datetime | None
) -> bool:
    """给有飞书账号的任务入队学习任务卡；没有账号的返回 False（触达失败）。

    任务挂了档案就把档案 id 一起入队（L3 验收 P2-3）：发卡轮的灰度名单判断
    按「卡上的档案部门」判，不带档案的学习任务卡会绕过灰度。
    """
    if not assignment.recipient_feishu_user_id:
        return False
    await outbox.enqueue_card(
        db,
        archive_id=assignment.archive_id,
        card_type=CARD_LEARN_TASK,
        audience="employee",
        dedupe_key=learn_task_key(assignment.id, assignment.card_dedupe_version),
        payload=_card_payload(assignment, deadline_at),
        recipient_feishu_user_id=assignment.recipient_feishu_user_id,
    )
    return True


async def assign_course(
    db: AsyncSession,
    *,
    course: LearnCourse,
    employee_nos: list[str],
    departments: list[str] | None = None,
    deadline_at: datetime | None = None,
    operator: Operator,
    source: str = ASSIGNMENT_SOURCE_MANUAL,
) -> AssignOutcome:
    """批量指派：一门课＋若干工号／若干部门（取并集），返回建任务与跳过的结果。

    截止时间缺省按设置 ``learn.assign_deadline_days`` 天后；档案两列按 Q7 甲挂载；
    留痕每批一条（实体 learn_assignment）。来源：手工指派 manual、按级次自动指派
    by_level（L3-01，任务行上落来源）。
    """
    settings = await load_settings(db)
    effective_deadline = deadline_at or now() + timedelta(
        days=settings.learn_assign_deadline_days
    )

    # 目标人：在职员工（工号过滤＋部门名归一过滤，两组取并集）
    briefs = await hr.list_employees(db, statuses=hr.ACTIVE_STATUSES)
    wanted_nos = {no.strip() for no in employee_nos if no.strip()}
    dept_inputs = list(
        dict.fromkeys(name.strip() for name in (departments or []) if name.strip())
    )
    wanted_departments = {hr.normalize_department(name) for name in dept_inputs}
    targets: dict[str, hr.HrEmployeeBrief] = {}
    for brief in briefs:
        if brief.employee_number in wanted_nos:
            targets[brief.employee_number] = brief
        elif wanted_departments and brief.department in wanted_departments:
            targets[brief.employee_number] = brief

    outcome = AssignOutcome()
    # 写错的工号、已离职的人、不存在的部门：在在职名单里对不上，单独记账
    # （不静默忽略、也不混进 skipped——skipped 是「人在、任务已有」）
    matched_departments = {brief.department for brief in targets.values()}
    outcome.unknown_targets.extend(
        {"employee_no": no, "reason": UNKNOWN_EMPLOYEE_REASON}
        for no in sorted(wanted_nos - set(targets))
    )
    outcome.unknown_targets.extend(
        {"department": name, "reason": UNKNOWN_DEPARTMENT_REASON}
        for name in dept_inputs
        if hr.normalize_department(name) not in matched_departments
    )
    if not targets:
        return outcome

    resolver = IdentityResolver(await load_identity_rows(db))
    for employee_no in sorted(targets):
        brief = targets[employee_no]
        identity = resolver.resolve(
            name=brief.name,
            department=brief.department,
            employee_numbers=[employee_no],
        )
        archive_id, archive_level = await _resolve_archive_link(db, employee_no, course.level_tag)
        open_task = await _find_open_assignment(db, employee_no, course.id)
        if open_task is not None:
            if (
                source == ASSIGNMENT_SOURCE_BY_LEVEL
                and archive_id is not None
                and open_task.archive_id != archive_id
            ):
                # 旧档案（已归档/终止）上还挂着未完成任务：自动撤回它，不挡新档案
                # 的自动指派（幂等键＝同一档案同一课；同人同课的未完成唯一索引
                # 也只允许存在一个未完成任务）
                await recall_assignment(db, open_task.id, operator=Operator.system())
            else:
                outcome.skipped.append(
                    {"employee_no": employee_no, "reason": "已有未完成的任务"}
                )
                continue
        assignment = LearnAssignment(
            employee_no=employee_no,
            employee_name=brief.name,
            department=brief.department or None,
            recipient_feishu_user_id=identity.feishu_user_id,
            course_id=course.id,
            course_title=course.title,
            level_tag=course.level_tag,
            is_required=course.is_required,
            source=source,
            archive_id=archive_id,
            archive_level=archive_level,
            deadline_at=effective_deadline,
        )
        try:
            # 未完成任务有部分唯一索引兜底（并发双击）：撞索引按「跳过」记账
            async with db.begin_nested():
                db.add(assignment)
                await db.flush()
        except IntegrityError:
            outcome.skipped.append({"employee_no": employee_no, "reason": "已有未完成的任务"})
            continue
        outcome.created.append(assignment)
        if identity.feishu_user_id is None:
            # 没有平台账号：任务建好、卡发不出（结果里标「触达失败」）
            outcome.no_account.append(employee_no)
        else:
            await _enqueue_learn_task(db, assignment, deadline_at=effective_deadline)

    if outcome.created:
        await record_change(
            db,
            archive_id=None,
            entity=ENTITY_LEARN_ASSIGNMENT,
            entity_id=str(course.id),
            field_name="assign",
            old_value=None,
            new_value=f"课程《{course.title}》指派：{outcome.as_summary()}",
            operator=operator,
            reason=ASSIGNMENT_MAINTENANCE_REASON,
        )
        await db.flush()
    return outcome


async def set_deadline(
    db: AsyncSession, assignment_id: uuid.UUID, deadline_at: datetime | None, *, operator: Operator
) -> LearnAssignment:
    """改截止时间（可传 None 取消限制）；留痕。"""
    assignment = await _require_assignment(db, assignment_id)
    old = assignment.deadline_at
    assignment.deadline_at = deadline_at
    await db.flush()
    refreshed = (
        await db.execute(
            select(LearnAssignment)
            .where(LearnAssignment.id == assignment_id)
            .execution_options(populate_existing=True)
        )
    ).scalar_one()
    await record_change(
        db,
        archive_id=None,
        entity=ENTITY_LEARN_ASSIGNMENT,
        entity_id=str(assignment_id),
        field_name="deadline",
        old_value=old.isoformat() if old else None,
        new_value=deadline_at.isoformat() if deadline_at else None,
        operator=operator,
        reason=ASSIGNMENT_MAINTENANCE_REASON,
    )
    await db.flush()
    return refreshed


def level_deadline_from_dates(dates: Sequence[str] | None) -> datetime | None:
    """该级最后一个选中培训日的 23:59:59（自动指派与确认后的截止时间口径，P2-8 甲）。

    没有选中培训日返回 None（调用方退回 ``learn.assign_deadline_days`` 默认天数）。
    """
    if not dates:
        return None
    days: list[date] = []
    for raw in dates:
        try:
            days.append(date.fromisoformat(str(raw)))
        except ValueError:
            continue
    if not days:
        return None
    return datetime.combine(max(days), time(23, 59, 59), tzinfo=APP_TZ)


async def sync_deadlines_for_level(
    db: AsyncSession,
    *,
    archive: TrainingArchive,
    level_code: str,
    deadline_at: datetime,
    operator: Operator,
) -> int:
    """培训师确认/改期后同步该级未完成任务的截止时间（L3 验收 P2-8 甲）。

    只同步按级次自动指派（source=by_level）的任务——它们的截止时间本就跟着
    该级选中培训日走；手工指派的期限由管理员自己管。返回改了几条。
    """
    rows = (
        (
            await db.execute(
                select(LearnAssignment).where(
                    LearnAssignment.archive_id == archive.id,
                    LearnAssignment.archive_level == level_code,
                    LearnAssignment.source == ASSIGNMENT_SOURCE_BY_LEVEL,
                    LearnAssignment.is_deleted.is_(False),
                    LearnAssignment.status.in_(ACTIVE_ASSIGNMENT_STATUSES),
                    LearnAssignment.deadline_at != deadline_at,
                )
            )
        )
        .scalars()
        .all()
    )
    for row in rows:
        row.deadline_at = deadline_at
    if rows:
        await db.flush()
        await record_change(
            db,
            archive_id=archive.id,
            entity=ENTITY_LEARN_ASSIGNMENT,
            entity_id=str(rows[0].id),
            field_name="deadline",
            old_value=None,
            new_value=(
                f"该级选中培训日调整为 {deadline_at.astimezone(APP_TZ).strftime('%Y-%m-%d')}，"
                f"同步 {len(rows)} 个未完成任务的截止时间"
            ),
            operator=operator,
            reason=ASSIGNMENT_MAINTENANCE_REASON,
        )
        await db.flush()
    return len(rows)


async def recall_assignment(
    db: AsyncSession, assignment_id: uuid.UUID, *, operator: Operator
) -> LearnAssignment:
    """撤回：任务作废、进行中的会话按「任务撤回」结束、学习记录保留；留痕。"""
    assignment = await _require_assignment(db, assignment_id)
    if assignment.status == ASSIGNMENT_RECALLED:
        raise AppException(status_code=409, message="任务已撤回，无需重复操作")
    if assignment.status == ASSIGNMENT_COMPLETED:
        raise AppException(status_code=409, message="任务已完成，不能撤回")
    moment = now()
    sessions = (
        await db.execute(
            select(LearnSession).where(
                LearnSession.assignment_id == assignment_id,
                LearnSession.is_deleted.is_(False),
                LearnSession.status.in_(SESSION_ACTIVE_STATUSES),
            )
        )
    ).scalars().all()
    for session in sessions:
        session.status = SESSION_ENDED
        session.ended_at = moment
        session.end_reason = SESSION_END_RECALLED
        await db.execute(
            _end_event_stmt(assignment, session.id, EVENT_ASSIGNMENT_RECALLED, moment)
        )
    old_status = assignment.status
    assignment.status = ASSIGNMENT_RECALLED
    await db.flush()
    if assignment.archive_id is not None:
        # L3-04：撤回置脏（中转表的「线上培训」列不再统计该任务）
        await _touch_archive(db, assignment.archive_id, moment)
    refreshed = (
        await db.execute(
            select(LearnAssignment)
            .where(LearnAssignment.id == assignment_id)
            .execution_options(populate_existing=True)
        )
    ).scalar_one()
    await record_change(
        db,
        archive_id=None,
        entity=ENTITY_LEARN_ASSIGNMENT,
        entity_id=str(assignment_id),
        field_name="recall",
        old_value=old_status,
        new_value=ASSIGNMENT_RECALLED,
        operator=operator,
        reason=ASSIGNMENT_MAINTENANCE_REASON,
    )
    await db.flush()
    logger.info("safety 学习任务已撤回：%s（结束 %d 个会话）", assignment_id, len(sessions))
    return refreshed


def _end_event_stmt(
    assignment: LearnAssignment, session_id: uuid.UUID, event_type: str, moment: datetime
) -> Insert:
    """撤回时给每个被结束的会话补一条事件（Core insert，绕开 ORM 装载）。"""
    return sa_insert(LearnEvent).values(
        employee_no=assignment.employee_no,
        assignment_id=assignment.id,
        session_id=session_id,
        event_type=event_type,
        created_at=moment,
    )


async def _touch_archive(db: AsyncSession, archive_id: uuid.UUID, moment: datetime) -> None:
    """撤回/重置导致的中转表置脏（无条件——这两类是显式管理动作）。"""
    from app.modules.safety.service.progress import touch_transit  # noqa: PLC0415

    archive = (
        await db.execute(
            select(TrainingArchive).where(TrainingArchive.id == archive_id)
        )
    ).scalar_one_or_none()
    if archive is not None:
        touch_transit(archive, moment)


async def reset_assignment(db: AsyncSession, assignment_id: uuid.UUID, *, operator: Operator) -> None:
    """重置：进度清掉、状态回未开始；旧的学习记录保留（历史即事实）；留痕＋事件。"""
    assignment = await _require_assignment(db, assignment_id)
    if assignment.status == ASSIGNMENT_NOT_STARTED:
        raise AppException(status_code=409, message="任务还没开始学，无需重置")
    if assignment.status == ASSIGNMENT_RECALLED:
        raise AppException(status_code=409, message="任务已撤回，不能重置")
    if await _unfinished_assignment_exists_except(db, assignment):
        # 重置会把本任务置回「未开始」（未完成），撞同人同课的未完成唯一索引
        raise AppException(status_code=409, message="这个人还有另一轮未完成的任务，先处理那一轮再重置")
    moment = now()
    # 进度行软删（新学从零开始）；重置前结束仍在进行的会话
    sessions = (
        await db.execute(
            select(LearnSession).where(
                LearnSession.assignment_id == assignment_id,
                LearnSession.is_deleted.is_(False),
                LearnSession.status.in_(SESSION_ACTIVE_STATUSES),
            )
        )
    ).scalars().all()
    for session in sessions:
        session.status = SESSION_ENDED
        session.ended_at = moment
        session.end_reason = SESSION_END_NORMAL
    await db.execute(
        sa_update(LearnLessonProgress)
        .where(LearnLessonProgress.assignment_id == assignment_id)
        .values(is_deleted=True)
    )
    await db.execute(
        sa_insert(LearnEvent).values(
            employee_no=assignment.employee_no,
            assignment_id=assignment.id,
            event_type=EVENT_ASSIGNMENT_RESET,
            detail=f"重置：结束 {len(sessions)} 个会话，进度清零（学习记录保留）",
            created_at=moment,
        )
    )
    old_status = assignment.status
    assignment.status = ASSIGNMENT_NOT_STARTED
    assignment.started_at = None
    assignment.completed_at = None
    await db.flush()
    if assignment.archive_id is not None:
        # L3-04：重置置脏（进度清零后「线上培训」列要更新）
        await _touch_archive(db, assignment.archive_id, moment)
    await record_change(
        db,
        archive_id=None,
        entity=ENTITY_LEARN_ASSIGNMENT,
        entity_id=str(assignment_id),
        field_name="reset",
        old_value=old_status,
        new_value=ASSIGNMENT_NOT_STARTED,
        operator=operator,
        reason=ASSIGNMENT_MAINTENANCE_REASON,
    )
    await db.flush()


async def resend_card(db: AsyncSession, assignment_id: uuid.UUID, *, operator: Operator) -> LearnAssignment:
    """重发任务卡：去重键版次 +1 重新入队；没有平台账号的任务发不出（409 提示）。

    已完成的任务不能重发（与催办同口径，409）——学完的课再收「学习任务卡」
    只会让工人困惑；想再来一轮用「重新指派」（新一轮从零开始）。
    """
    assignment = await _require_assignment(db, assignment_id)
    if assignment.status == ASSIGNMENT_RECALLED:
        raise AppException(status_code=409, message="任务已撤回，先重新指派再发卡")
    if assignment.status == ASSIGNMENT_COMPLETED:
        raise AppException(status_code=409, message="这个任务已完成，不需要重发任务卡")
    if not assignment.recipient_feishu_user_id:
        raise AppException(status_code=409, message="这个人没有平台账号，发不出卡")
    assignment.card_dedupe_version += 1
    await db.flush()
    await _enqueue_learn_task(db, assignment, deadline_at=assignment.deadline_at)
    await db.flush()
    return (
        await db.execute(
            select(LearnAssignment)
            .where(LearnAssignment.id == assignment_id)
            .execution_options(populate_existing=True)
        )
    ).scalar_one()


async def list_assignments(
    db: AsyncSession,
    *,
    course_id: uuid.UUID | None = None,
    status: str | None = None,
    keyword: str | None = None,
    page: int = 1,
    page_size: int = 20,
) -> tuple[list[LearnAssignment], int]:
    """任务列表（管理端抽屉与台账用）；带有效时长与发卡状态的聚合在外层算。"""
    stmt = select(LearnAssignment).where(LearnAssignment.is_deleted.is_(False))
    if course_id is not None:
        stmt = stmt.where(LearnAssignment.course_id == course_id)
    if status:
        stmt = stmt.where(LearnAssignment.status == status)
    if keyword:
        like = f"%{keyword}%"
        stmt = stmt.where(
            LearnAssignment.employee_name.ilike(like)
            | LearnAssignment.employee_no.ilike(like)
            | LearnAssignment.course_title.ilike(like)
        )
    total = int(
        (await db.execute(select(func.count()).select_from(stmt.subquery()))).scalar_one()
    )
    rows = (
        await db.execute(
            stmt.order_by(LearnAssignment.updated_at.desc(), LearnAssignment.id)
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
    ).scalars()
    return list(rows), total


async def studied_seconds_by_assignment(
    db: AsyncSession, assignment_ids: list[uuid.UUID]
) -> dict[uuid.UUID, int]:
    """每个任务的有效时长：只算「小节当前版本」上的进度行（旧版本不算）。"""
    if not assignment_ids:
        return {}
    stmt = (
        select(LearnLessonProgress.assignment_id, func.sum(LearnLessonProgress.studied_seconds))
        .join(
            LearnLesson,
            (LearnLesson.id == LearnLessonProgress.lesson_id)
            & (LearnLesson.version == LearnLessonProgress.lesson_version)
            & (LearnLesson.is_deleted.is_(False)),
        )
        .where(
            LearnLessonProgress.is_deleted.is_(False),
            LearnLessonProgress.assignment_id.in_(assignment_ids),
        )
        .group_by(LearnLessonProgress.assignment_id)
    )
    return {
        row[0]: int(row[1] or 0) for row in (await db.execute(stmt)).all()
    }


async def card_status_by_assignment(
    db: AsyncSession, assignment_ids: list[uuid.UUID]
) -> dict[uuid.UUID, str]:
    """每个任务最近一次发卡的状态（重发过多张取最新键版次）。"""
    if not assignment_ids:
        return {}
    rows = (
        await db.execute(
            select(LearnAssignment.id, LearnAssignment.card_dedupe_version).where(
                LearnAssignment.id.in_(assignment_ids)
            )
        )
    ).all()
    wanted_keys = [learn_task_key(row[0], row[1]) for row in rows]
    from app.modules.safety.models import CardDelivery  # noqa: PLC0415

    deliveries = (
        await db.execute(
            select(CardDelivery.dedupe_key, CardDelivery.status).where(
                CardDelivery.dedupe_key.in_(wanted_keys)
            )
        )
    ).all()
    by_key = {dedupe_key: status for dedupe_key, status in deliveries}
    result: dict[uuid.UUID, str] = {}
    for assignment_id, version in rows:
        key = learn_task_key(assignment_id, version)
        if key in by_key:
            result[assignment_id] = by_key[key]
    return result


async def assignment_detail(
    db: AsyncSession, assignment_id: uuid.UUID
) -> dict[str, Any] | None:
    """单人任务详情：任务行＋每个小节的进度＋发卡状态（管理端抽屉与 L4 台账用）。"""
    assignment = await get_assignment(db, assignment_id)
    if assignment is None:
        return None
    lessons = (
        await db.execute(
            select(LearnLesson).where(
                LearnLesson.course_id == assignment.course_id,
                LearnLesson.is_deleted.is_(False),
            ).order_by(LearnLesson.position)
        )
    ).scalars().all()
    progress_rows = (
        await db.execute(
            select(LearnLessonProgress).where(
                LearnLessonProgress.assignment_id == assignment_id,
                LearnLessonProgress.is_deleted.is_(False),
            )
        )
    ).scalars().all()
    by_lesson_version = {
        (row.lesson_id, row.lesson_version): row for row in progress_rows
    }
    lessons_view: list[dict[str, Any]] = []
    for lesson in lessons:
        progress = by_lesson_version.get((lesson.id, lesson.version))
        lessons_view.append(
            {
                "lesson_id": str(lesson.id),
                "title": lesson.title,
                "lesson_type": lesson.lesson_type,
                "position": lesson.position,
                "version": lesson.version,
                "studied_seconds": progress.studied_seconds if progress else 0,
                "completed": progress.completed if progress else False,
            }
        )
    studied = sum(item["studied_seconds"] for item in lessons_view)
    card = await card_status_by_assignment(db, [assignment_id])
    data = {
        "id": str(assignment.id),
        "employee_no": assignment.employee_no,
        "employee_name": assignment.employee_name,
        "department": assignment.department,
        "course_id": str(assignment.course_id),
        "course_title": assignment.course_title,
        "level_tag": assignment.level_tag,
        "is_required": assignment.is_required,
        "archive_id": str(assignment.archive_id) if assignment.archive_id else None,
        "archive_level": assignment.archive_level,
        "status": assignment.status,
        "deadline_at": assignment.deadline_at.isoformat() if assignment.deadline_at else None,
        "started_at": assignment.started_at.isoformat() if assignment.started_at else None,
        "completed_at": assignment.completed_at.isoformat() if assignment.completed_at else None,
        "card_dedupe_version": assignment.card_dedupe_version,
        "card_status": card.get(assignment_id),
        "studied_seconds": studied,
        "lessons": lessons_view,
    }
    return data
