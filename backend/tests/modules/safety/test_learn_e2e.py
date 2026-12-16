"""L3-08：带线上学习的完整三级流程（服务层端到端）＋导出线上明细（L3-05）。"""

from __future__ import annotations

import io
import uuid
from datetime import UTC, date, datetime, timedelta

import pdfplumber
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.safety.models import (
    CardDelivery,
    LearnAssignment,
    LearnLesson,
    TrainingArchive,
)
from app.modules.safety.service import (
    archive_export,
    learn_archive_records,
    learn_assignments,
    learn_gate,
    learn_sessions,
)
from app.modules.safety.service.archive_builder import (
    ArchivePlan,
    create_archive,
    plan_archive,
)
from app.modules.safety.service.config import load_settings
from app.modules.safety.service.identity import IdentityResolver
from tests.modules.safety.conftest import (
    ArchiveFactory,
    SessionFactory,
    add_hr_employee,
    add_identity_user,
)
from tests.modules.safety.test_learn_sessions import START, _course_with_lessons, _tick

EXPORTED_BY = "L3TEST-导出人"
EXPORT_AT = datetime(2026, 12, 15, 18, 0, 0, tzinfo=UTC)


def _plan(number: str, dept: str, name: str) -> ArchivePlan:
    from app.modules.hr.public_api import HrEmployeeBrief

    employee = HrEmployeeBrief(
        employee_number=number,
        name=name,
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


async def _e2e_archive_with_learn(
    db_session: AsyncSession,
) -> tuple[TrainingArchive, LearnAssignment, str, list[LearnLesson]]:
    """建档＋自动指派一门公司级必修课（端到端用例共用）。"""
    employee_no = f"L3T-{uuid.uuid4().hex[:8]}"
    name = f"L3TEST-{uuid.uuid4().hex[:6]}"
    department = "L3TEST-车间"
    await add_hr_employee(db_session, department=department, number=employee_no, name=name)
    await add_identity_user(
        db_session, name=f"L3TEST-{employee_no}", employee_no=employee_no, department=department
    )
    _course, lessons = await _course_with_lessons(db_session, video_count=1, duration=60.0)

    # 1) 建档：自动指派公司级必修课（同一事务），学习任务卡入队
    archive = await create_archive(db_session, _plan(employee_no, department, name))
    await db_session.flush()
    assignment = (
        await db_session.execute(
            select(LearnAssignment).where(LearnAssignment.employee_no == employee_no)
        )
    ).scalar_one()
    return archive, assignment, employee_no, lessons


async def test_e2e_archive_learning_records_gate_export(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
) -> None:
    """建档 → 自动指派 → 心跳学完 → 培训记录 → 门槛放行前提 → 导出含明细。"""
    archive, assignment, employee_no, lessons = await _e2e_archive_with_learn(db_session)
    tasks = (
        (
            await db_session.execute(
                select(LearnAssignment).where(
                    LearnAssignment.employee_no == employee_no,
                    LearnAssignment.is_deleted.is_(False),
                )
            )
        )
        .scalars()
        .all()
    )
    assert len(tasks) == 1
    assert assignment.archive_id == archive.id
    assert assignment.archive_level == "company"
    assert assignment.source == "by_level"
    # 按任务 id 过滤（开发库里可能有别的学习任务卡，L3 验收 P2-5）
    cards = (
        (
            await db_session.execute(
                select(CardDelivery).where(
                    CardDelivery.card_type == "learn_task",
                    CardDelivery.dedupe_key.like(f"learn_task:{assignment.id}:%"),
                    CardDelivery.recipient_feishu_user_id.isnot(None),
                )
            )
        )
        .scalars()
        .all()
    )
    assert len(cards) == 1

    # 2) 心跳学完（60 秒片：分界线到 55 即完成，任务完成链触发）
    settings = await load_settings(db_session)
    view = await learn_sessions.start_session(
        db_session,
        employee_no=employee_no,
        assignment_id=assignment.id,
        lesson_id=lessons[0].id,
        settings=settings,
        moment=START,
    )
    moment = START
    for position in (15.0, 30.0, 45.0, 55.0):
        moment = _tick(moment, 15)
        outcome = await learn_sessions.heartbeat(
            db_session,
            employee_no=employee_no,
            token=view["session_token"],
            position=position,
            page=None,
            settings=settings,
            moment=moment,
        )
        await db_session.flush()
    assert outcome.lesson_completed is True
    refreshed = await learn_assignments.get_assignment(db_session, assignment.id)
    assert refreshed is not None and refreshed.status == "completed"

    # 3) 培训记录：公司级有线上条目（已完成）、时间线与总数
    records = await learn_archive_records.collect_training_records(db_session, archive)
    company = next(item for item in records.levels if item.level_code == "company")
    assert len(company.online_entries) == 1
    assert company.online_entries[0].course_completed is True
    assert company.online_total_seconds > 0
    assert records.required_pending_levels == []

    # 4) 门槛放行前提：没有未完成必修任务（拒绝/放行的行为在 test_learn_gate 覆盖）
    pending = await learn_gate.required_pending_for_level(
        db_session, archive=archive, level_code="company"
    )
    assert pending == []

    # 5) 中转表文案：已完成 X 分钟
    texts = await learn_archive_records.online_texts_for_archive(db_session, archive)
    assert "1 门（必修 1）· 已完成 1 门" in texts["company"]
    assert f"·{assignment.course_title}（必修）已完成" in texts["company"]

    # 6) 导出：出勤页带「线上培训明细」块
    pdf = await archive_export.export_archive_pdf(
        db_session, archive.id, exported_by=EXPORTED_BY, exported_at=EXPORT_AT
    )
    assert pdf is not None and pdf[:5] == b"%PDF-"
    with pdfplumber.open(io.BytesIO(pdf)) as document:
        texts_pdf = [page.extract_text() or "" for page in document.pages]
    assert any("线上培训明细" in text for text in texts_pdf)
    detail_page = next(text for text in texts_pdf if "线上培训明细" in text)

    assert assignment.course_title in detail_page
    assert "累计" in detail_page


async def test_export_without_online_data_is_unchanged(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: ArchiveFactory,
) -> None:
    """没有线上数据的档案：出勤页没有「线上培训明细」块（版式与 L3 之前一致）。"""
    from tests.modules.safety.test_archive_export import _export_scene

    archive = await _export_scene(
        db_session, shared_session_factory, archive_factory, tag=f"plain{uuid.uuid4().hex[:4]}", archived=True
    )
    pdf = await archive_export.export_archive_pdf(
        db_session, archive.id, exported_by=EXPORTED_BY, exported_at=EXPORT_AT
    )
    assert pdf is not None
    with pdfplumber.open(io.BytesIO(pdf)) as document:
        texts = [page.extract_text() or "" for page in document.pages]
    assert all("线上培训明细" not in text for text in texts)
    assert len(texts) == 6  # 页数与 L3 之前一致



async def test_export_online_block_moves_to_new_page_when_tight(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: ArchiveFactory,
) -> None:
    """条目多到放不下：明细块整体另起一页，不挤在签到表页尾（L3-05 约束）。"""
    from app.modules.safety.constants import LESSON_VIDEO
    from app.modules.safety.models import LearnStudyRecord

    archive, assignment, _employee_no, _lessons = await _e2e_archive_with_learn(db_session)
    lesson = (
        await db_session.execute(
            select(LearnLesson.id).where(LearnLesson.course_id == assignment.course_id)
        )
    ).scalar_one()
    base_day = date(2026, 12, 1)
    for index in range(40):  # 40 天 × 1 行：块高 ≈ 250mm，必然放不下
        db_session.add(
            LearnStudyRecord(
                employee_no=assignment.employee_no,
                assignment_id=assignment.id,
                lesson_id=lesson,
                lesson_version=1,
                study_date=base_day + timedelta(days=index),
                record_type=LESSON_VIDEO,
                recorded_seconds=600.0,
            )
        )
    await db_session.flush()

    pdf = await archive_export.export_archive_pdf(
        db_session, archive.id, exported_by=EXPORTED_BY, exported_at=EXPORT_AT
    )
    assert pdf is not None
    with pdfplumber.open(io.BytesIO(pdf)) as document:
        texts = [page.extract_text() or "" for page in document.pages]
        # 所有表格线/矩形的右边界不超过正文右边界（L3 验收 P2-1：正文宽 182mm＝555.6pt）
        for index, page in enumerate(document.pages, start=1):
            xs = [item["x1"] for kind in ("rects", "lines", "curves") for item in getattr(page, kind)]
            assert not xs or max(xs) <= 555.6 + 0.5, f"page {index} widest {max(xs)}"
    assert len(texts) > 6  # 比无明细的 6 页多
    # 全部条目都在；累计行不与页脚混行（混行时提取不到完整的「累计：40 分钟」）
    all_text = "".join(texts)
    assert all_text.count("L2TEST-视频1") >= 40
    assert any("累计：400 分钟" in text for text in texts)
    # 跨页续行不与页脚打架：没有任何一页把「累计」与「导出时间」挤成一行
    assert all("累导出" not in text for text in texts)
