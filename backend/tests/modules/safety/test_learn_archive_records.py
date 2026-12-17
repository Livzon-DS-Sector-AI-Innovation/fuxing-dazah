"""L3-02/L3-04：培训记录汇总接口、中转表线上培训文案与置脏节流。"""

from __future__ import annotations

import uuid
from datetime import datetime

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.time import APP_TZ
from app.modules.safety import repository
from app.modules.safety.models import (
    LearnAssignment,
    LearnCourse,
    LearnLesson,
    LearnLessonProgress,
    LearnStudyRecord,
    TrainingArchive,
    TrainingLevelProgress,
)
from app.modules.safety.service import (
    learn_archive_records,
    learn_assignments,
    learn_gate,
    learn_sessions,
)
from app.modules.safety.service.change_log import Operator
from app.modules.safety.service.config import load_settings
from app.modules.safety.service.transit_sync import person_fields
from tests.modules.safety.conftest import (
    ArchiveFactory,
    add_hr_employee,
    add_identity_user,
)
from tests.modules.safety.test_learn_sessions import START, _course_with_lessons, _tick

NOW = START


async def _archive_with_learn(
    db_session: AsyncSession, archive_factory: ArchiveFactory, *, tag_suffix: str
) -> tuple[TrainingArchive, LearnAssignment]:
    """一份档案＋挂上去的一门必修课（公司级），返回 (档案, 任务)。"""
    archive = await archive_factory(tag="L3T", suffix=tag_suffix)
    await add_hr_employee(
        db_session, department=archive.department, number=archive.employee_number,
        name=archive.name,
    )
    await add_identity_user(
        db_session, name=f"L3TEST-{archive.employee_number}",
        employee_no=archive.employee_number, department=archive.department,
    )
    course, _lessons = await _course_with_lessons(db_session, video_count=1, duration=600.0)
    outcome = await learn_assignments.assign_course(
        db_session, course=course, employee_nos=[archive.employee_number],
        operator=Operator.system(),
    )
    assert len(outcome.created) == 1
    return archive, outcome.created[0]


async def _first_lesson_id(db_session: AsyncSession, assignment: LearnAssignment) -> uuid.UUID:
    """该任务课程第一节的小节 id（测试辅助）。"""
    return (
        await db_session.execute(
            select(LearnLesson.id)
            .where(LearnLesson.course_id == assignment.course_id)
            .order_by(LearnLesson.position)
        )
    ).scalar_one()


async def _beat(
    db_session: AsyncSession,
    assignment: LearnAssignment,
    lesson_id: uuid.UUID,
    *,
    position: float,
    at: datetime,
) -> None:
    """开一次会话（或复用）打一拍心跳（测试辅助）。"""
    settings = await load_settings(db_session)
    view = await learn_sessions.start_session(
        db_session,
        employee_no=assignment.employee_no,
        assignment_id=assignment.id,
        lesson_id=lesson_id,
        settings=settings,
        moment=NOW,
    )
    outcome = await learn_sessions.heartbeat(
        db_session,
        employee_no=assignment.employee_no,
        token=view["session_token"],
        position=position,
        page=None,
        settings=settings,
        moment=at,
    )
    assert outcome.status_code == 200


async def test_training_records_shape_and_totals(
    db_session: AsyncSession, archive_factory: ArchiveFactory
) -> None:
    """培训记录：线上条目按日聚合、时间线含线下与线上、必修未完成口径。"""
    archive, assignment = await _archive_with_learn(
        db_session, archive_factory, tag_suffix=uuid.uuid4().hex[:6]
    )
    # 公司级预选线下日（未确认＝预选）
    row = next(
        r
        for r in (
            await db_session.execute(
                select(TrainingLevelProgress).where(
                    TrainingLevelProgress.archive_id == archive.id,
                    TrainingLevelProgress.level_code == "company",
                )
            )
        ).scalars()
    )
    row.scheduled_dates = ["2026-12-16"]
    await db_session.flush()

    lesson_id = await _first_lesson_id(db_session, assignment)
    await _beat(db_session, assignment, lesson_id, position=15.0, at=_tick(NOW, 15))
    await db_session.flush()

    records = await learn_archive_records.collect_training_records(db_session, archive)
    company = next(item for item in records.levels if item.level_code == "company")
    assert company.online_total_seconds > 0
    assert len(company.online_entries) == 1
    entry = company.online_entries[0]
    assert entry.course_title == assignment.course_title
    assert entry.is_required is True
    assert entry.course_completed is False
    kinds = [item["kind"] for item in records.timeline]
    assert set(kinds) == {"offline", "online"}
    assert records.required_pending_levels == ["company"]
    assert records.online_total_seconds == pytest.approx(company.online_total_seconds)


async def test_timeline_offline_first_same_day(
    db_session: AsyncSession, archive_factory: ArchiveFactory
) -> None:
    """同一天的线下日排在线上条目前面。"""
    archive, assignment = await _archive_with_learn(
        db_session, archive_factory, tag_suffix=uuid.uuid4().hex[:6]
    )
    row = next(
        r
        for r in (
            await db_session.execute(
                select(TrainingLevelProgress).where(
                    TrainingLevelProgress.archive_id == archive.id,
                    TrainingLevelProgress.level_code == "company",
                )
            )
        ).scalars()
    )
    study_day = NOW.astimezone().date().isoformat()
    row.scheduled_dates = [study_day]
    await db_session.flush()

    lesson_id = await _first_lesson_id(db_session, assignment)
    await _beat(db_session, assignment, lesson_id, position=15.0, at=_tick(NOW, 15))
    await db_session.flush()

    records = await learn_archive_records.collect_training_records(db_session, archive)
    same_day = [item for item in records.timeline if item["date"] == study_day]
    assert [item["kind"] for item in same_day] == ["offline", "online"]


async def test_training_records_exclude_recalled(
    db_session: AsyncSession, archive_factory: ArchiveFactory
) -> None:
    """撤回任务的学习记录不计入档案培训记录（Q7 甲）。"""
    archive, assignment = await _archive_with_learn(
        db_session, archive_factory, tag_suffix=uuid.uuid4().hex[:6]
    )
    lesson_id = await _first_lesson_id(db_session, assignment)
    await _beat(db_session, assignment, lesson_id, position=15.0, at=_tick(NOW, 15))
    await db_session.flush()

    await learn_assignments.recall_assignment(db_session, assignment.id, operator=Operator.system())

    records = await learn_archive_records.collect_training_records(db_session, archive)
    company = next(item for item in records.levels if item.level_code == "company")
    assert company.online_entries == []
    assert company.online_total_seconds == 0.0
    assert records.required_pending_levels == []  # 撤回的不算「必修未完成」


async def test_required_pending_filter(db_session: AsyncSession, archive_factory: ArchiveFactory) -> None:
    """列表筛选 required_pending：只中「有未完成必修线上任务」的档案。"""
    with_task, _assignment = await _archive_with_learn(
        db_session, archive_factory, tag_suffix=uuid.uuid4().hex[:6]
    )
    plain = await archive_factory(tag="L3T", suffix=uuid.uuid4().hex[:6])

    rows, total = await repository.list_archives(db_session, required_pending=True, limit=100)
    ids = {row.id for row in rows}
    assert with_task.id in ids
    assert plain.id not in ids
    assert total >= 1


async def test_online_text_person_fields(
    db_session: AsyncSession, archive_factory: ArchiveFactory
) -> None:
    """中转表文案：person_fields 带三列；文案按 spec（首行汇总＋每门一行）。"""
    archive, assignment = await _archive_with_learn(
        db_session, archive_factory, tag_suffix=uuid.uuid4().hex[:6]
    )
    levels = list(
        (
            await db_session.execute(
                select(TrainingLevelProgress).where(
                    TrainingLevelProgress.archive_id == archive.id
                )
            )
        ).scalars()
    )
    texts = await learn_archive_records.online_texts_for_archive(db_session, archive)
    company_text = texts["company"]
    assert company_text.startswith("1 门（必修 1）· 已完成 0 门 · 累计 0 分钟")
    assert f"·{assignment.course_title}（必修）未完成" in company_text
    assert texts["department"] == "" and texts["team"] == ""

    fields = person_fields(archive, levels, online_texts=texts)
    assert fields["公司级线上培训"] == company_text
    # 新建行空字段不带（write_fields 语义）；更新时空文本列写空串清空旧值
    update_fields = person_fields(archive, levels, for_update=True, online_texts=texts)
    assert update_fields["部门级线上培训"] == ""
    # 不带 online_texts（老调用点口径）：新建行不带空列，键照旧不存在
    legacy = person_fields(archive, levels)
    assert "公司级线上培训" not in legacy


async def test_transit_touch_throttle_on_heartbeat(
    db_session: AsyncSession, archive_factory: ArchiveFactory
) -> None:
    """置脏节流：当天第一拍记入>0 置脏；同会话后续心跳不再置；撤回置脏。"""
    archive, assignment = await _archive_with_learn(
        db_session, archive_factory, tag_suffix=uuid.uuid4().hex[:6]
    )
    lesson_id = await _first_lesson_id(db_session, assignment)
    assert archive.transit_dirty_at is None

    await _beat(db_session, assignment, lesson_id, position=15.0, at=_tick(NOW, 15))
    await db_session.flush()
    first_dirty = archive.transit_dirty_at
    assert first_dirty is not None

    await _beat(db_session, assignment, lesson_id, position=30.0, at=_tick(NOW, 30))
    await db_session.flush()
    assert archive.transit_dirty_at == first_dirty

    await learn_assignments.recall_assignment(
        db_session, assignment.id, operator=Operator.system()
    )
    await db_session.flush()
    assert archive.transit_dirty_at is not None
    assert archive.transit_dirty_at > first_dirty


async def test_no_heartbeat_no_touch(db_session: AsyncSession, archive_factory: ArchiveFactory) -> None:
    """纯指派不产生学习记录：不因学习置脏。"""
    archive, _assignment = await _archive_with_learn(
        db_session, archive_factory, tag_suffix=uuid.uuid4().hex[:6]
    )
    assert archive.transit_dirty_at is None


async def test_transit_touch_on_complete_and_reset(
    db_session: AsyncSession, archive_factory: ArchiveFactory
) -> None:
    """任务完成置脏、重置置脏（审查补测：三触发各有专测）。"""
    archive, assignment = await _archive_with_learn(
        db_session, archive_factory, tag_suffix=uuid.uuid4().hex[:6]
    )
    assert archive.transit_dirty_at is None

    # 课程全部小节学完（直接摆进度行），走完成链
    lesson = (
        await db_session.execute(
            select(LearnLesson).where(LearnLesson.course_id == assignment.course_id)
        )
    ).scalar_one()
    db_session.add(
        LearnLessonProgress(
            assignment_id=assignment.id,
            lesson_id=lesson.id,
            lesson_version=lesson.version,
            completed=True,
        )
    )
    await db_session.flush()
    await learn_sessions._check_assignment_completed(
        db_session, assignment=assignment, moment=NOW
    )
    await db_session.flush()
    assert assignment.status == "completed"
    assert archive.transit_dirty_at is not None  # 完成置脏（_check_assignment_completed）
    completed_dirty = archive.transit_dirty_at

    await learn_assignments.reset_assignment(
        db_session, assignment.id, operator=Operator.system()
    )
    await db_session.flush()
    assert archive.transit_dirty_at > completed_dirty  # 重置置脏（无条件）


async def test_online_text_completed_line(
    db_session: AsyncSession, archive_factory: ArchiveFactory
) -> None:
    """已完成任务的文案是「已完成 X 分钟」（审查补测：三种文案齐）。"""
    archive, assignment = await _archive_with_learn(
        db_session, archive_factory, tag_suffix=uuid.uuid4().hex[:6]
    )
    assignment.status = "completed"
    await db_session.flush()
    texts = await learn_archive_records.online_texts_for_archive(db_session, archive)
    assert "已完成 1 门" in texts["company"]
    assert f"·{assignment.course_title}（必修）已完成" in texts["company"]


async def test_training_records_endpoint_http(
    db_client: AsyncClient,
    db_session: AsyncSession,
    archive_factory: ArchiveFactory,
) -> None:
    """走 HTTP 的契约用例（L3 验收 P1-1）：嵌套响应模型缺 from_attributes / 日期类型
    不对时这个接口每次调用都炸，服务层用例测不出来。"""
    archive, assignment = await _archive_with_learn(
        db_session, archive_factory, tag_suffix=uuid.uuid4().hex[:6]
    )
    row = next(
        r
        for r in (
            await db_session.execute(
                select(TrainingLevelProgress).where(
                    TrainingLevelProgress.archive_id == archive.id,
                    TrainingLevelProgress.level_code == "company",
                )
            )
        ).scalars()
    )
    row.scheduled_dates = ["2026-12-16"]  # 未确认＝预选
    await db_session.flush()
    lesson_id = await _first_lesson_id(db_session, assignment)
    await _beat(db_session, assignment, lesson_id, position=15.0, at=_tick(NOW, 15))
    await db_session.flush()

    res = await db_client.get(f"/api/v1/safety/archives/{archive.id}/training-records")
    assert res.status_code == 200, res.text
    data = res.json()["data"]
    company = next(item for item in data["levels"] if item["level_code"] == "company")
    assert company["online_total_seconds"] > 0
    assert len(company["online_entries"]) == 1
    entry = company["online_entries"][0]
    assert entry["course_title"] == assignment.course_title
    assert entry["date"] == NOW.astimezone(APP_TZ).date().isoformat()  # date 序列化成 ISO 串
    assert company["offline_days"][0]["is_scheduled"] is False  # 预选（is_scheduled＝已确认排期）
    assert data["required_pending_levels"] == ["company"]
    assert data["required_pending_count"] == 1
    assert data["online_total_seconds"] == pytest.approx(company["online_total_seconds"])
    assert {item["kind"] for item in data["timeline"]} == {"offline", "online"}


async def test_common_course_after_all_levels_done_lands_in_archive(
    db_session: AsyncSession, archive_factory: ArchiveFactory
) -> None:
    """三级全部完成后补指派的通用课：挂最后完成的一级（班组），档案各处不再漏掉它。

    缺陷回归：此前 archive_level 落 None——培训记录、中转表文案、门槛、催办
    都按 ``archive_level == 级次`` 取数，这条任务只在工人端可见。
    """
    archive = await archive_factory(tag="L3T", suffix=uuid.uuid4().hex[:6])
    await add_hr_employee(
        db_session, department=archive.department, number=archive.employee_number,
        name=archive.name,
    )
    await add_identity_user(
        db_session, name=f"L3TEST-{archive.employee_number}",
        employee_no=archive.employee_number, department=archive.department,
    )
    levels = list(
        (
            await db_session.execute(
                select(TrainingLevelProgress).where(
                    TrainingLevelProgress.archive_id == archive.id
                )
            )
        ).scalars()
    )
    for row in levels:
        row.level_status = "已完成"
    await db_session.flush()

    course = LearnCourse(
        title=f"L3TEST-通用{uuid.uuid4().hex[:6]}",
        level_tag="common",
        is_required=True,
        status="published",
    )
    db_session.add(course)
    await db_session.flush()
    outcome = await learn_assignments.assign_course(
        db_session, course=course, employee_nos=[archive.employee_number],
        operator=Operator.system(),
    )
    assert len(outcome.created) == 1
    assignment = outcome.created[0]
    assert assignment.archive_level == "team"  # 最后完成的一级

    # 学了 5 分钟（直接摆学习记录行，走汇总口径）
    lesson = LearnLesson(
        course_id=course.id, title="L3TEST-小节", lesson_type="video", position=1,
    )
    db_session.add(lesson)
    await db_session.flush()
    db_session.add(
        LearnStudyRecord(
            employee_no=archive.employee_number,
            assignment_id=assignment.id,
            lesson_id=lesson.id,
            lesson_version=lesson.version,
            study_date=NOW.astimezone(APP_TZ).date(),
            record_type="video",
            recorded_seconds=300,
        )
    )
    await db_session.flush()

    # 培训记录：班组级有线上条目；必修未完成也按班组级报
    records = await learn_archive_records.collect_training_records(db_session, archive)
    team = next(item for item in records.levels if item.level_code == "team")
    assert team.online_total_seconds > 0
    assert [entry.course_title for entry in team.online_entries] == [course.title]
    assert records.required_pending_levels == ["team"]
    assert records.required_pending_count == 1

    # 完成门槛与催办共用的查询：按班组级能查到这条未完成必修
    pending = await learn_gate.required_pending_for_level(
        db_session, archive=archive, level_code="team"
    )
    assert [row.id for row in pending] == [assignment.id]

    # 中转表「班组级线上培训」列有文案，公司级留空
    texts = await learn_archive_records.online_texts_for_archive(db_session, archive)
    assert f"·{course.title}（必修）未完成" in texts["team"]
    assert texts["company"] == "" and texts["department"] == ""
