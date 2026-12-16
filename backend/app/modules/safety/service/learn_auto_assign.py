"""按级次自动指派线上必修课（L3-01）：建档完成、级次进入「培训中」两个时点。

规则（spec-L3.md 自动指派规则表）：只指派**已发布的必修课**（选修留在课程库由
管理员手工指派，Q2 甲）；建档指派公司级＋通用、部门级/班组级进入「培训中」指派
该级必修课。幂等：这个人在**同一档案**上对这门课只要有任务（未删除，任何状态、
任何来源，含已撤回）就跳过——撤回过的不会被自动发回来。开关
``learn.auto_assign_by_level`` 关着时什么都不做；从关改开不回头补发（Q3 甲）。

任务与学习任务卡经 ``learn_assignments.assign_course`` 现有链路（发卡遵守灰度
名单与静默时段，Q6 甲）；留痕实体 learn_assignment，档案变更记录里能看到
「自动指派线上必修课」。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.safety.constants import (
    ASSIGNMENT_SOURCE_BY_LEVEL,
    COURSE_PUBLISHED,
    Level,
)
from app.modules.safety.models import (
    LearnAssignment,
    LearnCourse,
    TrainingArchive,
    TrainingLevelProgress,
)
from app.modules.safety.service.change_log import Operator, record_change
from app.modules.safety.service.config import load_settings
from app.modules.safety.service.learn_assignments import (
    ENTITY_LEARN_ASSIGNMENT,
    assign_course,
    level_deadline_from_dates,
)

logger = logging.getLogger(__name__)

AUTO_ASSIGN_REASON = "按级次自动指派线上必修课"


@dataclass(slots=True)
class AutoAssignSummary:
    """一次自动指派的结果（进日志与用例断言）。"""

    created: list[LearnAssignment] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)  # 已有任务的课程名

    @property
    def created_titles(self) -> list[str]:
        return [item.course_title for item in self.created]


def level_tags_for(level_code: str) -> list[str]:
    """这一级要指派的课程级次标签：公司级含通用课；部门级/班组级只指派本级课。"""
    if level_code == Level.COMPANY.value:
        return [Level.COMPANY.value, "common"]
    return [level_code]


async def _level_deadline(
    db: AsyncSession, *, archive: TrainingArchive, level_code: str
) -> datetime | None:
    """自动指派的截止时间＝该级最后一个选中培训日 23:59:59（P2-8 甲）。

    这一级还没选中培训日时返回 None，``assign_course`` 退回
    ``learn.assign_deadline_days`` 默认天数。
    """
    row = (
        (
            await db.execute(
                select(TrainingLevelProgress).where(
                    TrainingLevelProgress.archive_id == archive.id,
                    TrainingLevelProgress.level_code == level_code,
                    TrainingLevelProgress.is_deleted.is_(False),
                )
            )
        )
        .scalars()
        .first()
    )
    if row is None:
        return None
    return level_deadline_from_dates(row.scheduled_dates)


async def auto_assign_for_level(
    db: AsyncSession,
    *,
    archive: TrainingArchive,
    level_code: str,
    at: datetime | None = None,
) -> AutoAssignSummary | None:
    """给这份档案的这一级自动指派已发布的必修线上课；开关关着返回 None。

    幂等键：同一档案同一门课（任何状态/来源，含已撤回）只自动指派一次。
    """
    settings = await load_settings(db)
    if not settings.learn_auto_assign_by_level:
        return None
    courses = (
        (
            await db.execute(
                select(LearnCourse).where(
                    LearnCourse.status == COURSE_PUBLISHED,
                    LearnCourse.is_required.is_(True),
                    LearnCourse.level_tag.in_(level_tags_for(level_code)),
                    LearnCourse.is_deleted.is_(False),
                )
            )
        )
        .scalars()
        .all()
    )
    summary = AutoAssignSummary()
    deadline_at = await _level_deadline(db, archive=archive, level_code=level_code)
    for course in courses:
        existing = (
            (
                await db.execute(
                    select(LearnAssignment.id).where(
                        LearnAssignment.employee_no == archive.employee_number,
                        LearnAssignment.course_id == course.id,
                        LearnAssignment.archive_id == archive.id,
                        LearnAssignment.is_deleted.is_(False),
                    )
                )
            )
            .scalars()
            .first()
        )
        if existing is not None:
            summary.skipped.append(course.title)
            continue
        outcome = await assign_course(
            db,
            course=course,
            employee_nos=[archive.employee_number],
            deadline_at=deadline_at,
            operator=Operator.system(),
            source=ASSIGNMENT_SOURCE_BY_LEVEL,
        )
        summary.created.extend(outcome.created)
        if outcome.created:
            await record_change(
                db,
                archive_id=archive.id,
                entity=ENTITY_LEARN_ASSIGNMENT,
                entity_id=str(outcome.created[0].id),
                field_name="auto_assign",
                old_value=None,
                new_value=f"自动指派线上必修课：《{course.title}》",
                operator=Operator.system(),
                reason=AUTO_ASSIGN_REASON,
            )
    if summary.created:
        await db.flush()
        logger.info(
            "safety 按级次自动指派：档案 %s %s 级新建 %d 门（跳过 %d 门）",
            archive.archive_no,
            level_code,
            len(summary.created),
            len(summary.skipped),
        )
    return summary
