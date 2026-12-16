"""L3-07：必修课推卷门槛——拒绝/放行/开关/撤回不计/卡片进度行/待办提示。"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from datetime import date

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.safety.constants import (
    ACTION_COMPLETE,
    COURSE_PUBLISHED,
    COURSE_UNPUBLISHED,
    LEVEL_PENDING_EXAM,
    LEVEL_PENDING_SIGN,
    LEVEL_TRAINING,
)
from app.modules.safety.feishu.card_client import CardClient
from app.modules.safety.models import (
    LearnAssignment,
    LearnCourse,
    LearnLesson,
    LearnLessonProgress,
    TrainingArchive,
    TrainingLevelProgress,
)
from app.modules.safety.repository import upsert_raw_settings
from app.modules.safety.service import learn_assignments, learn_gate
from app.modules.safety.service.change_log import Operator
from app.modules.safety.service.config import load_settings
from app.modules.safety.service.progress import todo_hint
from tests.modules.safety.conftest import (
    ArchiveFactory,
    SessionFactory,
    add_hr_employee,
    add_identity_user,
    confirm_form,
)
from tests.modules.safety.fake_feishu import FakeFeishu
from tests.modules.safety.test_card_actions_flow import (
    DONE,
    REJECTED,
    click,
    confirm_dates,
    last_update,
    process,
    scene,
    text_of,
)
from tests.modules.safety.test_card_sender import AT
from tests.modules.safety.test_learn_sessions import _course_with_lessons


async def _assign_required(
    db_session: AsyncSession, archive: TrainingArchive, *, required: bool = True
) -> LearnAssignment:
    """给档案员工挂一门（必修）已发布课，返回任务（员工与账号只补一次）。"""
    from app.modules.hr.models import Employee

    has_employee = (
        await db_session.execute(
            select(Employee.id).where(Employee.employee_number == archive.employee_number)
        )
    ).scalar_one_or_none()
    if has_employee is None:
        await add_hr_employee(
            db_session, department=archive.department, number=archive.employee_number,
            name=archive.name,
        )
        await add_identity_user(
            db_session, name=f"L3TEST-{archive.employee_number}",
            employee_no=archive.employee_number, department=archive.department,
        )
    course, _lessons = await _course_with_lessons(
        db_session, video_count=2, duration=600.0
    )
    if not required:
        course.is_required = False
        await db_session.flush()
    outcome = await learn_assignments.assign_course(
        db_session, course=course, employee_nos=[archive.employee_number],
        operator=Operator.system(),
    )
    assert len(outcome.created) == 1
    return outcome.created[0]


def _today() -> date:
    return AT.date()


async def company_row(
    db_session: AsyncSession, archive_id: uuid.UUID
) -> TrainingLevelProgress:
    rows: list[TrainingLevelProgress] = list(
        (
            await db_session.execute(
                select(TrainingLevelProgress).where(
                    TrainingLevelProgress.archive_id == archive_id,
                    TrainingLevelProgress.is_deleted.is_(False),
                )
            )
        ).scalars()
    )
    return next(row for row in rows if row.level_code == "company")


async def test_gate_rejects_and_shows_reason(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: ArchiveFactory,
    patch_cards: Callable[[FakeFeishu], CardClient],
) -> None:
    """门槛开着：必修线上课没学完，点「培训完成」被拒、卡顶原因、级次状态不变。"""
    sc = await scene(db_session, shared_session_factory, patch_cards, archive_factory)
    assignment = await _assign_required(db_session, sc.archive)
    await db_session.flush()
    assert await confirm_dates(sc, confirm_form([_today()])) == DONE

    status = await process(
        sc.sessions,
        click(sc.task_message_id, user="u_trainer", action=ACTION_COMPLETE, token=str(sc.task.id)),
    )
    assert status == REJECTED
    row = await company_row(db_session, sc.archive.id)
    assert row.level_status == LEVEL_TRAINING  # 状态不变
    card_text = text_of(last_update(sc.fake, sc.task_message_id))
    assert "线上必修课还没学完" in card_text
    assert f"《{assignment.course_title}》" in card_text
    # 点卡重建的任务卡带进度行（开关开着）
    assert "线上必修课" in card_text and "共 1 门" in card_text


async def test_gate_passes_after_learning(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: ArchiveFactory,
    patch_cards: Callable[[FakeFeishu], CardClient],
) -> None:
    """学完之后门槛放行（任务 completed → 点「培训完成」成功）。"""
    sc = await scene(db_session, shared_session_factory, patch_cards, archive_factory)
    assignment = await _assign_required(db_session, sc.archive)
    await db_session.flush()
    await confirm_dates(sc, confirm_form([_today()]))

    assignment.status = "completed"
    await db_session.flush()
    status = await process(
        sc.sessions,
        click(sc.task_message_id, user="u_trainer", action=ACTION_COMPLETE, token=str(sc.task.id)),
    )
    assert status == DONE
    row = await company_row(db_session, sc.archive.id)
    assert row.level_status in (LEVEL_PENDING_EXAM, LEVEL_PENDING_SIGN)


async def test_gate_off_zero_impact(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: ArchiveFactory,
    patch_cards: Callable[[FakeFeishu], CardClient],
) -> None:
    """开关关着：有未完成必修课也能点「培训完成」，卡片无进度行（零影响）。"""
    await upsert_raw_settings(db_session, {"learn.gate_required": "false"})
    sc = await scene(db_session, shared_session_factory, patch_cards, archive_factory)
    await _assign_required(db_session, sc.archive)
    await db_session.flush()
    await confirm_dates(sc, confirm_form([_today()]))
    # 卡上没有进度行
    card_text = text_of(last_update(sc.fake, sc.task_message_id))
    assert "线上必修课" not in card_text

    status = await process(
        sc.sessions,
        click(sc.task_message_id, user="u_trainer", action=ACTION_COMPLETE, token=str(sc.task.id)),
    )
    assert status == DONE


async def test_gate_passes_without_required_tasks(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: ArchiveFactory,
    patch_cards: Callable[[FakeFeishu], CardClient],
) -> None:
    """没有必修课的级次直接放行（建档即点完成的存量流程不受影响）。"""
    sc = await scene(db_session, shared_session_factory, patch_cards, archive_factory)
    await confirm_dates(sc, confirm_form([_today()]))
    status = await process(
        sc.sessions,
        click(sc.task_message_id, user="u_trainer", action=ACTION_COMPLETE, token=str(sc.task.id)),
    )
    assert status == DONE


async def test_gate_ignores_recalled_and_elective(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: ArchiveFactory,
    patch_cards: Callable[[FakeFeishu], CardClient],
) -> None:
    """撤回的任务不计入门槛；选修课不计入门槛。"""
    sc = await scene(db_session, shared_session_factory, patch_cards, archive_factory)
    recalled = await _assign_required(db_session, sc.archive)
    # 选修课不算门槛（同样来自 assign_course 但 is_required=False）
    await _assign_required(db_session, sc.archive, required=False)
    recalled.status = "recalled"
    await db_session.flush()

    await confirm_dates(sc, confirm_form([_today()]))
    status = await process(
        sc.sessions,
        click(sc.task_message_id, user="u_trainer", action=ACTION_COMPLETE, token=str(sc.task.id)),
    )
    assert status == DONE


async def test_todo_hint_with_learn_pending(
    db_session: AsyncSession, archive_factory: ArchiveFactory
) -> None:
    """待办提示：门槛开着且该级有未完成必修课 →「等〈员工〉学完线上必修课（…）」。"""
    archive = await archive_factory(tag="L3T", suffix=uuid.uuid4().hex[:6])
    levels: list[TrainingLevelProgress] = list(
        (
            await db_session.execute(
                select(TrainingLevelProgress).where(
                    TrainingLevelProgress.archive_id == archive.id,
                    TrainingLevelProgress.is_deleted.is_(False),
                )
            )
        ).scalars()
    )
    # 公司级摆到培训中
    for row in levels:
        if row.level_code == "company":
            row.level_status = LEVEL_TRAINING
    await db_session.flush()

    hint = todo_hint(archive, levels, learn_pending_titles={"company": ["《消防设施》"]})
    assert hint == f"等{archive.name}学完线上必修课（《消防设施》）"
    # 不传（门槛关着或没有数据）：文案照旧
    assert todo_hint(archive, levels) == "等公司级培训师确认培训完成"
    settings = await load_settings(db_session)
    assert settings.learn_gate_required is True


# ── L3 验收整改回归（第零节）──


async def test_lesson_counts_only_current_version(
    db_session: AsyncSession, archive_factory: ArchiveFactory
) -> None:
    """小节升版后：旧版本的已完成进度行不进「还差 X 节」（L3 验收 P3-2）。"""
    archive = await archive_factory(tag="L3T", suffix=uuid.uuid4().hex[:6])
    assignment = await _assign_required(db_session, archive)
    lessons = list(
        (
            await db_session.execute(
                select(LearnLesson)
                .where(LearnLesson.course_id == assignment.course_id)
                .order_by(LearnLesson.position)
            )
        ).scalars()
    )
    first = lessons[0]
    db_session.add(
        LearnLessonProgress(
            assignment_id=assignment.id,
            lesson_id=first.id,
            lesson_version=first.version,
            completed=True,
            studied_seconds=600.0,
        )
    )
    await db_session.flush()
    counts = await learn_gate._lesson_counts(db_session, [assignment.id])
    assert counts[assignment.id] == (1, 2)  # 2 节里还差 1 节

    # 第一节升版：v1 的「已完成」不再计数，两节都要重学
    first.version += 1
    await db_session.flush()
    counts = await learn_gate._lesson_counts(db_session, [assignment.id])
    assert counts[assignment.id] == (2, 2)


async def test_gate_ignores_unpublished_course(
    db_session: AsyncSession, archive_factory: ArchiveFactory
) -> None:
    """课程下架后任务暂不拦门槛、不进催办/卡片口径；重新发布后恢复（第零节小项）。"""
    archive = await archive_factory(tag="L3T", suffix=uuid.uuid4().hex[:6])
    assignment = await _assign_required(db_session, archive)
    course = (
        await db_session.execute(
            select(LearnCourse).where(LearnCourse.id == assignment.course_id)
        )
    ).scalar_one()

    pending = await learn_gate.required_pending_for_level(
        db_session, archive=archive, level_code="company"
    )
    assert len(pending) == 1

    course.status = COURSE_UNPUBLISHED
    await db_session.flush()
    pending = await learn_gate.required_pending_for_level(
        db_session, archive=archive, level_code="company"
    )
    assert pending == []  # 下架：不拦
    line = await learn_gate.card_progress_line(db_session, archive=archive, level_code="company")
    assert line is None  # 卡片进度分母也不数它
    titles = await learn_gate.pending_titles_by_archive_level(db_session, [archive.id])
    assert titles.get(archive.id) in (None, {})

    course.status = COURSE_PUBLISHED
    await db_session.flush()
    pending = await learn_gate.required_pending_for_level(
        db_session, archive=archive, level_code="company"
    )
    assert len(pending) == 1  # 重新发布：回到门槛口径
