"""L3-01：按级次自动指派——三个触发点、幂等、开关、无账号、来源与留痕。"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from datetime import UTC, date, datetime, timedelta
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.safety.constants import (
    ASSIGNMENT_SOURCE_BY_LEVEL,
    LEVEL_TRAINING,
    Level,
)
from app.modules.safety.models import (
    CardDelivery,
    LearnAssignment,
    LearnCourse,
    TrainingLevelProgress,
)
from app.modules.safety.repository import upsert_raw_settings
from app.modules.safety.service import learn_auto_assign
from app.modules.safety.service.archive_builder import (
    ArchivePlan,
    create_archive,
    plan_archive,
)
from app.modules.safety.service.change_log import Operator
from app.modules.safety.service.identity import IdentityResolver
from app.modules.safety.service.schedule_flow import (
    apply_confirmed_dates,
    promote_arrived_training,
)
from tests.modules.safety.conftest import (
    SessionFactory as SharedSessionFactory,  # noqa: F401  (夹具类型)
)
from tests.modules.safety.conftest import (
    add_hr_employee,
    add_identity_user,
    unique_tag,
)

START = datetime(2026, 12, 15, 9, 0, 0, tzinfo=UTC)


async def _make_course(
    db: AsyncSession,
    *,
    level_tag: str = "company",
    required: bool = True,
    published: bool = True,
) -> LearnCourse:
    course = LearnCourse(
        title=f"L3TEST-课{unique_tag()}",
        level_tag=level_tag,
        is_required=required,
        status="published" if published else "draft",
    )
    db.add(course)
    await db.flush()
    return course


async def _tasks_of(db: AsyncSession, employee_no: str) -> list[LearnAssignment]:
    rows = (
        await db.execute(
            select(LearnAssignment)
            .where(
                LearnAssignment.employee_no == employee_no,
                LearnAssignment.is_deleted.is_(False),
            )
            .execution_options(populate_existing=True)
        )
    ).scalars().all()
    return list(rows)


async def _learn_cards(db: AsyncSession, assignment_ids: list[uuid.UUID]) -> list[CardDelivery]:
    """这些任务的学习任务卡（按任务 id 过滤——开发库里可能有别的学习任务卡，
    整表计数会和既有数据打架，L3 验收 P2-5）。"""
    if not assignment_ids:
        return []
    rows = (
        await db.execute(
            select(CardDelivery).where(
                CardDelivery.card_type == "learn_task",
                or_(*[CardDelivery.dedupe_key.like(f"learn_task:{aid}:%") for aid in assignment_ids]),
            )
        )
    ).scalars().all()
    return list(rows)


# ── auto_assign_for_level（规则与幂等）──


async def test_assigns_company_and_common_required_only(
    db_session: AsyncSession, archive_factory: Callable[..., Any]
) -> None:
    """建档（公司级）：指派公司级＋通用已发布必修课；选修/草稿/部门级课不指派。"""
    archive = await archive_factory(tag="L3T", suffix=unique_tag())
    await add_hr_employee(
        db_session, department=archive.department, number=archive.employee_number,
        name=archive.name,
    )
    await add_identity_user(
        db_session, name=f"L3TEST-{archive.employee_number}",
        employee_no=archive.employee_number, department=archive.department,
    )
    company = await _make_course(db_session, level_tag="company")
    common = await _make_course(db_session, level_tag="common")
    elective = await _make_course(db_session, level_tag="company", required=False)
    draft = await _make_course(db_session, level_tag="company", published=False)
    department_course = await _make_course(db_session, level_tag="department")

    summary = await learn_auto_assign.auto_assign_for_level(
        db_session, archive=archive, level_code=Level.COMPANY.value, at=START
    )
    await db_session.flush()

    assert summary is not None
    assert sorted(summary.created_titles) == sorted([company.title, common.title])
    tasks = await _tasks_of(db_session, archive.employee_number)
    assert {row.course_id for row in tasks} == {company.id, common.id}
    assert all(row.source == ASSIGNMENT_SOURCE_BY_LEVEL for row in tasks)
    assert all(row.archive_id == archive.id for row in tasks)
    assert all(row.archive_level == Level.COMPANY.value for row in tasks)
    assert all(row.is_required for row in tasks)
    # 通用必修课挂当前级（公司级）；卡已入队
    assert len(await _learn_cards(db_session, [row.id for row in tasks])) == 2
    assert elective.id not in {row.course_id for row in tasks}
    assert draft.id not in {row.course_id for row in tasks}
    assert department_course.id not in {row.course_id for row in tasks}


async def test_idempotent_same_archive_even_after_recall(
    db_session: AsyncSession, archive_factory: Callable[..., Any]
) -> None:
    """同一档案同一门课只自动指派一次；撤回过的不会再自动发回来。"""
    archive = await archive_factory(tag="L3T", suffix=unique_tag())
    await add_hr_employee(
        db_session, department=archive.department, number=archive.employee_number,
        name=archive.name,
    )
    await add_identity_user(
        db_session, name=f"L3TEST-{archive.employee_number}",
        employee_no=archive.employee_number, department=archive.department,
    )
    course = await _make_course(db_session, level_tag="company")

    first = await learn_auto_assign.auto_assign_for_level(
        db_session, archive=archive, level_code=Level.COMPANY.value, at=START
    )
    assert first is not None and len(first.created) == 1
    second = await learn_auto_assign.auto_assign_for_level(
        db_session, archive=archive, level_code=Level.COMPANY.value, at=START
    )
    assert second is not None and second.created == [] and second.skipped == [course.title]

    task = (await _tasks_of(db_session, archive.employee_number))[0]
    task.status = "recalled"
    await db_session.flush()
    third = await learn_auto_assign.auto_assign_for_level(
        db_session, archive=archive, level_code=Level.COMPANY.value, at=START
    )
    assert third is not None and third.created == []
    assert len(await _tasks_of(db_session, archive.employee_number)) == 1


async def test_switch_off_does_nothing(
    db_session: AsyncSession, archive_factory: Callable[..., Any]
) -> None:
    """开关 learn.auto_assign_by_level 关着：什么都不做。"""
    await upsert_raw_settings(db_session, {"learn.auto_assign_by_level": "false"})
    archive = await archive_factory(tag="L3T", suffix=unique_tag())
    await add_hr_employee(
        db_session, department=archive.department, number=archive.employee_number,
        name=archive.name,
    )
    await _make_course(db_session, level_tag="company")

    summary = await learn_auto_assign.auto_assign_for_level(
        db_session, archive=archive, level_code=Level.COMPANY.value, at=START
    )
    assert summary is None
    assert await _tasks_of(db_session, archive.employee_number) == []


async def test_no_account_creates_task_without_card(
    db_session: AsyncSession, archive_factory: Callable[..., Any]
) -> None:
    """没有平台账号：任务建好、卡不入队（触达失败语义由出口表记录）。"""
    archive = await archive_factory(tag="L3T", suffix=unique_tag())
    await add_hr_employee(
        db_session, department=archive.department, number=archive.employee_number,
        name=archive.name,
    )
    await _make_course(db_session, level_tag="company")

    summary = await learn_auto_assign.auto_assign_for_level(
        db_session, archive=archive, level_code=Level.COMPANY.value, at=START
    )
    assert summary is not None and len(summary.created) == 1
    assert await _learn_cards(db_session, [row.id for row in summary.created]) == []


# ── 三个触发点 ──


def _plan(number: str, dept: str) -> ArchivePlan:
    from app.modules.hr.public_api import HrEmployeeBrief

    employee = HrEmployeeBrief(
        employee_number=number,
        name=f"L3TEST-{number}",
        department=dept,
        position="萃取操作工",
        status="在职",
        hire_date=date(2026, 12, 5),
        direct_manager_name=None,
    )
    return plan_archive(
        employee,
        profile=None,
        hr_department=None,
        safety_officer_name=None,
        company_trainer_name=None,
        default_officer_name=None,
        employees=[employee],
        resolver=IdentityResolver([]),
        content={},
    )


async def test_create_archive_triggers_company_assignment(
    db_session: AsyncSession, archive_factory: Callable[..., Any]
) -> None:
    """建档完成（create_archive）即指派公司级必修课：任务挂档案与级次、卡入队。"""
    employee_no = await add_hr_employee(
        db_session, department="L3TEST-车间", number=f"L3T-{unique_tag()}",
        name=f"L3TEST-{unique_tag()}",
    )
    await add_identity_user(
        db_session, name=f"L3TEST-{employee_no}", employee_no=employee_no,
        department="L3TEST-车间",
    )
    await _make_course(db_session, level_tag="company")
    await _make_course(db_session, level_tag="department")  # 部门级课不被建档触发

    archive = await create_archive(db_session, _plan(employee_no, "L3TEST-车间"))
    await db_session.flush()

    tasks = await _tasks_of(db_session, employee_no)
    assert len(tasks) == 1
    assert tasks[0].archive_id == archive.id
    assert tasks[0].archive_level == Level.COMPANY.value
    assert tasks[0].source == ASSIGNMENT_SOURCE_BY_LEVEL
    assert len(await _learn_cards(db_session, [row.id for row in tasks])) == 1


async def test_apply_confirmed_dates_triggers_department_assignment(
    db_session: AsyncSession, archive_factory: Callable[..., Any]
) -> None:
    """部门级确认培训日且起始日已到（apply_confirmed_dates）：指派部门级必修课。"""
    archive = await archive_factory(tag="L3T", suffix=unique_tag())
    await add_hr_employee(
        db_session, department=archive.department, number=archive.employee_number,
        name=archive.name,
    )
    await add_identity_user(
        db_session, name=f"L3TEST-{archive.employee_number}",
        employee_no=archive.employee_number, department=archive.department,
    )
    await _make_course(db_session, level_tag="company")
    department_course = await _make_course(db_session, level_tag="department")

    levels = list(
        (
            await db_session.execute(
                select(TrainingLevelProgress).where(
                    TrainingLevelProgress.archive_id == archive.id,
                    TrainingLevelProgress.is_deleted.is_(False),
                )
            )
        ).scalars()
    )
    today = START.astimezone().date()
    await apply_confirmed_dates(
        db_session,
        archive,
        levels[1],  # department
        levels,
        [today],
        operator=Operator.system(),
        at=START,
    )
    await db_session.flush()

    tasks = await _tasks_of(db_session, archive.employee_number)
    assert [row.course_id for row in tasks] == [department_course.id]
    assert tasks[0].archive_level == Level.DEPARTMENT.value
    row = levels[1]
    assert row.level_status == LEVEL_TRAINING


async def test_promote_arrived_training_assigns_and_does_not_duplicate(
    db_session: AsyncSession,
    shared_session_factory: Callable[[], AbstractAsyncContextManager[AsyncSession]],
    archive_factory: Callable[..., Any],
) -> None:
    """调度步 promote：到点进「培训中」时指派；公司级已指派过的不再重复。"""
    archive = await archive_factory(tag="L3T", suffix=unique_tag())
    await add_hr_employee(
        db_session, department=archive.department, number=archive.employee_number,
        name=archive.name,
    )
    await add_identity_user(
        db_session, name=f"L3TEST-{archive.employee_number}",
        employee_no=archive.employee_number, department=archive.department,
    )
    course = await _make_course(db_session, level_tag="company")
    yesterday = (START - timedelta(days=1)).astimezone().date()
    # 公司级摆到「已确认、起始日已到」的待确认时间态
    row = next(
        r
        for r in (
            await db_session.execute(
                select(TrainingLevelProgress).where(
                    TrainingLevelProgress.archive_id == archive.id,
                    TrainingLevelProgress.level_code == Level.COMPANY.value,
                )
            )
        ).scalars()
    )
    row.level_status = "待确认时间"
    row.scheduled_dates = [yesterday.isoformat()]
    row.trainer_confirmed_at = START - timedelta(days=2)
    await db_session.flush()

    promoted = await promote_arrived_training(shared_session_factory, at=START)
    assert promoted >= 1
    tasks = await _tasks_of(db_session, archive.employee_number)
    assert [t.course_id for t in tasks] == [course.id]

    await db_session.commit()
    # 再跑一轮（公司级已指派过）：不重复建
    promoted_again = await promote_arrived_training(shared_session_factory, at=START)
    assert promoted_again == 0
    assert len(await _tasks_of(db_session, archive.employee_number)) == 1
