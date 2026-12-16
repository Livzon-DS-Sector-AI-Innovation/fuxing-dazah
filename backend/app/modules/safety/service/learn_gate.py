"""必修线上课的推卷门槛（L3-07）：门槛判定、拒绝文案、卡片进度行。

共享查询 ``required_pending_for_level``：供门槛（task_card_actions）、催办
（followup）、待办提示（progress.todo_hint 的调用方）、卡片进度（card_builder
的调用方）四处使用，口径永远一致——挂**该档案该级**、必修、未删除、未撤回、
未完成（not_started/in_progress）的任务，不限来源（``_open_required_stmt`` 是
这段过滤条件的唯一定义处）。撤回的任务不挡流程也不进卡片分母（管理员主动作废
的不能把培训师卡死，也不该在卡上显示成「还没学完」）。
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import Select, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.safety.constants import (
    ASSIGNMENT_COMPLETED,
    ASSIGNMENT_NOT_STARTED,
    ASSIGNMENT_OPEN_STATUSES,
    ASSIGNMENT_RECALLED,
    COURSE_PUBLISHED,
)
from app.modules.safety.models import (
    LearnAssignment,
    LearnCourse,
    LearnLesson,
    LearnLessonProgress,
    TrainingArchive,
)

#: 拒绝文案里最多列几门课，其余用「等 N 门」带过（催办/待办提示的文案同此规则）
MAX_COURSES_IN_TEXT = 3


@dataclass(frozen=True, slots=True)
class PendingRequiredTask:
    """一门没学完的必修线上课（门槛与催办共用）。"""

    assignment_id: uuid.UUID
    course_title: str
    status: str  # not_started（还没开始）/ in_progress（进行中）
    created_at: datetime
    remaining_lessons: int  # 还差几节（当前版本未完成小节）
    total_lessons: int

    def text(self) -> str:
        if self.status == ASSIGNMENT_NOT_STARTED or self.total_lessons == 0:
            return f"《{self.course_title}》还没开始"
        return f"《{self.course_title}》还差 {self.remaining_lessons} 节"


def _open_required_stmt() -> Select[tuple[LearnAssignment]]:
    """「未完成必修线上任务」过滤条件的唯一定义处（门槛/催办/提示/进度共用）。

    课程已下架的不算（工人学不了的课程不该拦「培训完成」也不该催——下架即
    暂时放开这门课的门槛；课程重新发布后任务自动回到门槛口径）。
    """
    return (
        select(LearnAssignment)
        .join(LearnCourse, LearnCourse.id == LearnAssignment.course_id)
        .where(
            LearnAssignment.is_required.is_(True),
            LearnAssignment.is_deleted.is_(False),
            LearnAssignment.status.in_(ASSIGNMENT_OPEN_STATUSES),
            LearnCourse.status == COURSE_PUBLISHED,
            LearnCourse.is_deleted.is_(False),
        )
    )


async def required_pending_for_level(
    db: AsyncSession, *, archive: TrainingArchive, level_code: str
) -> list[LearnAssignment]:
    """挂该档案该级、未完成的必修线上任务（门槛/催办/提示/进度的共同底座）。"""
    rows = (
        (
            await db.execute(
                _open_required_stmt()
                .where(
                    LearnAssignment.archive_id == archive.id,
                    LearnAssignment.archive_level == level_code,
                )
                .order_by(LearnAssignment.created_at, LearnAssignment.id)
            )
        )
        .scalars()
        .all()
    )
    return list(rows)


async def batch_pending_tasks(
    db: AsyncSession, archive_ids: list[uuid.UUID]
) -> dict[uuid.UUID, dict[str, list[PendingRequiredTask]]]:
    """批量版（跟进轮用）：每份档案每级的未完成必修任务＋还差几节。"""
    if not archive_ids:
        return {}
    rows = (
        (
            await db.execute(
                _open_required_stmt()
                .where(LearnAssignment.archive_id.in_(archive_ids))
                .order_by(LearnAssignment.created_at, LearnAssignment.id)
            )
        )
        .scalars()
        .all()
    )
    counts = await _lesson_counts(db, [row.id for row in rows])
    result: dict[uuid.UUID, dict[str, list[PendingRequiredTask]]] = {}
    for row in rows:
        if row.archive_id is None or row.archive_level is None:
            continue
        remaining, total = counts.get(row.id, (0, 0))
        result.setdefault(row.archive_id, {}).setdefault(row.archive_level, []).append(
            PendingRequiredTask(
                assignment_id=row.id,
                course_title=row.course_title,
                status=row.status,
                created_at=row.created_at,
                remaining_lessons=remaining,
                total_lessons=total,
            )
        )
    return result


async def _lesson_counts(
    db: AsyncSession, assignment_ids: list[uuid.UUID]
) -> dict[uuid.UUID, tuple[int, int]]:
    """每个任务（未完成小节数, 当前版本小节总数）。"""
    if not assignment_ids:
        return {}
    assignments = (
        (
            await db.execute(
                select(LearnAssignment).where(LearnAssignment.id.in_(assignment_ids))
            )
        )
        .scalars()
        .all()
    )
    course_ids = {row.course_id for row in assignments}
    lessons: dict[uuid.UUID, int] = {}
    if course_ids:
        rows = (
            await db.execute(
                select(LearnLesson.course_id, func.count())
                .where(
                    LearnLesson.course_id.in_(course_ids),
                    LearnLesson.is_deleted.is_(False),
                )
                .group_by(LearnLesson.course_id)
            )
        ).all()
        lessons = {row[0]: int(row[1]) for row in rows}
    done_rows = (
        await db.execute(
            select(LearnLessonProgress.assignment_id, func.count())
            .join(
                LearnLesson,
                (LearnLesson.id == LearnLessonProgress.lesson_id)
                & (LearnLesson.version == LearnLessonProgress.lesson_version)
                & (LearnLesson.is_deleted.is_(False)),
            )
            .where(
                LearnLessonProgress.assignment_id.in_(assignment_ids),
                LearnLessonProgress.completed.is_(True),
                LearnLessonProgress.is_deleted.is_(False),
            )
            .group_by(LearnLessonProgress.assignment_id)
        )
    ).all()
    done = {row[0]: int(row[1]) for row in done_rows}
    result: dict[uuid.UUID, tuple[int, int]] = {}
    for row in assignments:
        total = lessons.get(row.course_id, 0)
        result[row.id] = (max(total - done.get(row.id, 0), 0), total)
    return result


async def pending_required_tasks(
    db: AsyncSession, *, archive: TrainingArchive, level_code: str
) -> list[PendingRequiredTask]:
    """未完成必修任务＋还差几节（拒绝文案用）。"""
    rows = await required_pending_for_level(db, archive=archive, level_code=level_code)
    counts = await _lesson_counts(db, [row.id for row in rows])
    return [
        PendingRequiredTask(
            assignment_id=row.id,
            course_title=row.course_title,
            status=row.status,
            created_at=row.created_at,
            remaining_lessons=counts.get(row.id, (0, 0))[0],
            total_lessons=counts.get(row.id, (0, 0))[1],
        )
        for row in rows
    ]


def rejection_text(pending: Sequence[PendingRequiredTask]) -> str:
    """推卷门槛的拒绝文案（卡顶提示；最多列 3 门）。"""
    shown = [task.text() for task in pending[:MAX_COURSES_IN_TEXT]]
    rest = len(pending) - len(shown)
    if rest > 0:
        shown.append(f"等 {rest} 门")
    return "线上必修课还没学完，暂时不能点『培训完成』：" + "；".join(shown)


async def pending_titles_by_archive_level(
    db: AsyncSession, archive_ids: list[uuid.UUID]
) -> dict[uuid.UUID, dict[str, list[str]]]:
    """批量版：每份档案每级的未完成必修课名（跟进轮与中转表同步批量取）。"""
    if not archive_ids:
        return {}
    rows = (
        (
            await db.execute(
                _open_required_stmt().where(LearnAssignment.archive_id.in_(archive_ids))
            )
        )
        .scalars()
        .all()
    )
    result: dict[uuid.UUID, dict[str, list[str]]] = {}
    for row in rows:
        if row.archive_id is None or row.archive_level is None:
            continue
        result.setdefault(row.archive_id, {}).setdefault(row.archive_level, []).append(
            row.course_title
        )
    return result


async def card_progress_line(
    db: AsyncSession, *, archive: TrainingArchive, level_code: str
) -> str | None:
    """任务卡上的「线上必修课：已完成 M 门／共 N 门」；这一级没有必修课时不加行。

    分母＝挂该档案该级、未删除、**未撤回**的必修任务（撤回的不算缺口，
    与门槛口径一致）；已下架课程的也不算（与门槛同口径，第零节小项）。
    """
    rows = (
        (
            await db.execute(
                select(LearnAssignment.status)
                .join(LearnCourse, LearnCourse.id == LearnAssignment.course_id)
                .where(
                    LearnAssignment.archive_id == archive.id,
                    LearnAssignment.archive_level == level_code,
                    LearnAssignment.is_required.is_(True),
                    LearnAssignment.is_deleted.is_(False),
                    LearnAssignment.status != ASSIGNMENT_RECALLED,
                    LearnCourse.status == COURSE_PUBLISHED,
                    LearnCourse.is_deleted.is_(False),
                )
            )
        )
        .all()
    )
    total = len(rows)
    if total == 0:
        return None
    completed = sum(1 for row in rows if row[0] == ASSIGNMENT_COMPLETED)
    return f"已完成 {completed} 门／共 {total} 门"


async def card_progress_lines_for_archives(
    db: AsyncSession, archive_ids: list[uuid.UUID]
) -> dict[uuid.UUID, dict[str, str]]:
    """批量版（发卡一轮最多 200 张，按档案批量取，避免逐卡查询）；口径同上。"""
    if not archive_ids:
        return {}
    rows = (
        await db.execute(
            select(
                LearnAssignment.archive_id,
                LearnAssignment.archive_level,
                LearnAssignment.status,
            )
            .join(LearnCourse, LearnCourse.id == LearnAssignment.course_id)
            .where(
                LearnAssignment.archive_id.in_(archive_ids),
                LearnAssignment.is_required.is_(True),
                LearnAssignment.is_deleted.is_(False),
                LearnAssignment.status != ASSIGNMENT_RECALLED,
                LearnCourse.status == COURSE_PUBLISHED,
                LearnCourse.is_deleted.is_(False),
            )
        )
    ).all()
    counts: dict[uuid.UUID, dict[str, list[str]]] = {}
    for archive_id, level_code, status in rows:
        if archive_id is None or level_code is None:
            continue
        counts.setdefault(archive_id, {}).setdefault(level_code, []).append(status)
    result: dict[uuid.UUID, dict[str, str]] = {}
    for archive_id, by_level in counts.items():
        for level_code, statuses in by_level.items():
            total = len(statuses)
            completed = sum(1 for status in statuses if status == ASSIGNMENT_COMPLETED)
            result.setdefault(archive_id, {})[level_code] = (
                f"已完成 {completed} 门／共 {total} 门"
            )
    return result
