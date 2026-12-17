"""「新员工三级安全培训档案」贯穿全流程的端到端回归（服务层驱动）。

一条用例走完整条主线：HR 造出灰度部门的新员工 → 建档扫描 → 三级时间确认与级联 →
到点开训（调度步）→ 必修线上课门槛拦/放 → 学课（会话＋心跳＋点按验证）→ 培训完成 →
问卷星取分 → 签字行建行、取证 → 部门级、班组级照走 → 班组级负责人确认 → 上岗证
签字取证 → 自动归档 → 中转表同步、导出 PDF、跟进不再催办、归档留痕。

需要调度器推进的步骤直接跑 ``service.dispatcher.Dispatcher`` 的一轮（假件装满：发卡
走 FakeFeishu、中转表/取证走它的多维表格路由、取分走 FakeWenjuanxing）；人来点的地方
走卡片回调（test_card_actions_flow 的 process/click）。时钟全部由用例拨动，不 sleep；
断言一律按本用例自己的档案过滤，不数整表。
"""

from __future__ import annotations

import hashlib
import io
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pdfplumber
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.time import APP_TZ, now
from app.modules.safety import repository
from app.modules.safety.constants import (
    ACTION_COMPLETE,
    ACTION_CONFIRM_SCHEDULE,
    ACTION_CONFIRM_TEAM,
    ASSIGNMENT_COMPLETED,
    ASSIGNMENT_NOT_STARTED,
    ASSIGNMENT_SOURCE_BY_LEVEL,
    CARD_EXAM_INVITE,
    CARD_LEARN_TASK,
    CARD_SIGN,
    CARD_TASK,
    CARD_WELCOME,
    CARD_WORK_CERT,
    DELIVERY_SENT,
    LEVEL_COMPLETED,
    LEVEL_PENDING_CONFIRM,
    LEVEL_PENDING_EXAM,
    LEVEL_PENDING_RESULT,
    LEVEL_PENDING_SIGN,
    LEVEL_TRAINING,
    SIGN_CAPTURED,
    SIGN_PENDING_SIGN,
    STATUS_ARCHIVED,
    STATUS_IN_PROGRESS,
    STATUS_PENDING_START,
    STATUS_PENDING_WORK_CERT,
)
from app.modules.safety.models import (
    ExamSession,
    FollowupLog,
    LearnAssignment,
    SignRecord,
    TrainingArchive,
)
from app.modules.safety.service import (
    archive_actions,
    archive_export,
    exam_config,
    exam_fetch,
    followup,
    learn_archive_records,
    learn_gate,
)
from app.modules.safety.service.archive_scan import ArchiveScanner
from app.modules.safety.service.base_access import setup_access
from app.modules.safety.service.change_log import Operator
from app.modules.safety.service.config import load_settings
from app.modules.safety.service.progress import MANAGED_OVERALL_STATUSES
from app.modules.safety.service.schedule_flow import CASCADE_REASON
from app.modules.safety.service.schedule_prefill import prefill
from tests.modules.safety.conftest import (
    SessionFactory,
    confirm_form,
    make_test_user,
)
from tests.modules.safety.e2e_flow_helpers import (
    FakeClock,
    FlowRig,
    archive_of,
    challenge_event_counts,
    click_card,
    d,
    day_at,
    deliveries_of,
    delivery_of,
    enable_exams_for_all_levels,
    finish_course,
    level_of,
    make_required_course,
    make_wjx_client,
    seed_gray_workshop,
    sign_point,
)
from tests.modules.safety.fake_wenjuanxing import FakeWenjuanxing
from tests.modules.safety.test_base_access import bootstrapped
from tests.modules.safety.test_card_actions_flow import (
    DONE,
    REJECTED,
    last_update,
    text_of,
)
from tests.modules.safety.test_card_sender import change_logs
from tests.modules.safety.test_schema_and_seeds import (
    COMPANY_ITEMS,
    DEPARTMENT_ITEMS,
    SEED_VERSION,
    TEAM_ITEMS,
)
from tests.modules.safety.test_sign_capture import signature_png

OPERATOR = Operator.from_user(make_test_user())

#: 问卷星假件里三张卷的 vid（每级一张，取分水位按 vid 分开）
VIDS: dict[str, str] = {"company": "E2EVID01", "department": "E2EVID02", "team": "E2EVID03"}
#: 签字与批准上岗日期的毫秒时刻（固定值，便于断言）
SIGNED_AT_MS = 1796717912000
APPROVED_AT_MS = 1796718000000
EXPORTED_BY = "E2E-安环科导出"


def _expected_snapshot(items: tuple[str, ...]) -> list[dict[str, object]]:
    return [{"item_no": no, "text": text} for no, text in enumerate(items, start=1)]


async def assignments_of(
    db_session: AsyncSession, archive_id: uuid.UUID
) -> dict[str, LearnAssignment]:
    """这份档案的学习任务，按课程标题索引。"""
    rows = (
        (
            await db_session.execute(
                select(LearnAssignment).where(
                    LearnAssignment.archive_id == archive_id,
                    LearnAssignment.is_deleted.is_(False),
                )
            )
        )
        .scalars()
        .all()
    )
    return {row.course_title: row for row in rows}


async def exam_session_of(
    sessions: SessionFactory, archive_id: uuid.UUID, level_code: str
) -> ExamSession:
    async with sessions() as db:
        rows = await repository.list_exam_sessions(db, archive_id, level_code=level_code)
    assert len(rows) == 1, f"{level_code} 应恰好一场考试，实际 {len(rows)}"
    return rows[0]


async def sign_records_of(
    sessions: SessionFactory, archive_id: uuid.UUID, level_code: str
) -> dict[str, SignRecord]:
    async with sessions() as db:
        rows = await repository.list_sign_records(db, archive_id, level_code=level_code)
    return {row.sign_role: row for row in rows}


async def finish_required_course(
    rig: FlowRig,
    db_session: AsyncSession,
    archive_id: uuid.UUID,
    *,
    level_code: str,
    course_title: str,
    lesson: Any,
    start: datetime,
) -> LearnAssignment:
    """把某一级的必修线上课学完（员工身份开会话＋心跳＋点按验证），返回任务行。"""
    employee = await archive_of(rig.sessions, archive_id)
    assignment = (await assignments_of(db_session, archive_id))[course_title]
    assert (assignment.archive_level, assignment.source) == (
        level_code, ASSIGNMENT_SOURCE_BY_LEVEL,
    )
    assert assignment.status == ASSIGNMENT_NOT_STARTED
    outcomes = await finish_course(
        db_session,
        employee_no=employee.employee_number,
        assignment=assignment,
        lesson=lesson,
        start=start,
    )
    assert outcomes[-1].lesson_completed is True
    refreshed = (await assignments_of(db_session, archive_id))[course_title]
    assert refreshed.status == ASSIGNMENT_COMPLETED
    return refreshed


async def take_exam_and_pass(
    rig: FlowRig,
    fake_wjx: FakeWenjuanxing,
    archive_id: uuid.UUID,
    *,
    level_code: str,
    learner_account: str,
    trainer_account: str,
) -> None:
    """考试邀请送出 → 假问卷星给出合格答卷 → 一轮调度把分数取回来、签字行挂好。"""
    session = await exam_session_of(rig.sessions, archive_id, level_code)
    assert session.status == "待作答"
    assert session.bound_feishu_user_id == learner_account
    stats = await rig.round()
    assert stats.cards_sent >= 1
    invite = await delivery_of(rig.sessions, archive_id, CARD_EXAM_INVITE, level_code)
    assert invite.status == DELIVERY_SENT and invite.message_id is not None
    level = await level_of(rig.sessions, archive_id, level_code)
    assert level.level_status == LEVEL_PENDING_RESULT

    fake_wjx.add_answer(
        VIDS[level_code],
        source_detail=session.token,
        score=85.0,
        submit_time="2026-12-20 10:00:00",
    )
    await rig.round()

    scored = await exam_session_of(rig.sessions, archive_id, level_code)
    assert (scored.status, float(scored.score or 0), scored.result) == ("已取分", 85.0, "合格")
    level = await level_of(rig.sessions, archive_id, level_code)
    assert level.level_status == LEVEL_PENDING_SIGN
    records = await sign_records_of(rig.sessions, archive_id, level_code)
    assert set(records) == {"educatee", "educator"}
    assert all(record.status == SIGN_PENDING_SIGN for record in records.values())
    assert all(record.bitable_record_id for record in records.values())  # 已挂到人员行
    # 签字卡已排队并送达（受教育人→员工、教育人→该级培训师）
    sign_cards = [
        card
        for card in await deliveries_of(rig.sessions, archive_id, CARD_SIGN)
        if (card.payload or {}).get("level_code") == level_code
    ]
    assert {card.status for card in sign_cards} == {DELIVERY_SENT}
    assert {card.recipient_feishu_user_id for card in sign_cards} == {
        learner_account,
        trainer_account,
    }
    # 成绩卡已排队；邀请卡原地变「已作答」
    result_cards = await deliveries_of(rig.sessions, archive_id, "exam_result")
    assert any((card.payload or {}).get("score") == 85.0 for card in result_cards)
    assert invite.message_id is not None
    assert "已作答" in text_of(last_update(rig.fake, invite.message_id))


async def capture_level_signatures(
    rig: FlowRig,
    db_session: AsyncSession,
    archive_id: uuid.UUID,
    *,
    level_code: str,
    employee_account: str,
    trainer_account: str,
) -> None:
    """员工先签、取证；培训师再签、取证 → 本级完成并放行。

    一人一行：签字人取的是取证那一刻人员行上的「修改人」，所以两个点分两轮取证
    （与 test_sign_capture 的顺序一致），各自留到对的人。
    """
    settings = await load_settings(db_session)
    png = signature_png(3)

    records = await sign_records_of(rig.sessions, archive_id, level_code)
    sign_point(
        rig.fake, settings, records["educatee"],
        png=png, signer_id=employee_account, updated_at_ms=SIGNED_AT_MS,
    )
    stats = await rig.round()
    assert stats.sign_captured == 1 and stats.sign_levels_completed == 0
    records = await sign_records_of(rig.sessions, archive_id, level_code)
    assert records["educatee"].status == SIGN_CAPTURED
    assert records["educatee"].signer_user_id == employee_account
    assert records["educatee"].signed_at is not None
    assert records["educatee"].sha256 == hashlib.sha256(png).hexdigest()
    assert records["educator"].status == SIGN_PENDING_SIGN  # 一点取证不放行
    assert (await level_of(rig.sessions, archive_id, level_code)).level_status == LEVEL_PENDING_SIGN

    sign_point(
        rig.fake, settings, records["educator"],
        png=png, signer_id=trainer_account, updated_at_ms=SIGNED_AT_MS + 60_000,
    )
    stats = await rig.round()
    assert stats.sign_captured == 1 and stats.sign_levels_completed == 1
    records = await sign_records_of(rig.sessions, archive_id, level_code)
    educator = records["educator"]
    assert educator.status == SIGN_CAPTURED
    assert educator.signer_user_id == trainer_account
    assert educator.signed_at is not None
    assert educator.sha256 == hashlib.sha256(png).hexdigest()
    level = await level_of(rig.sessions, archive_id, level_code)
    assert level.level_status == LEVEL_COMPLETED
    assert level.level_completed_date is not None


async def test_full_flow_from_hr_to_archived_export(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    patch_cards: Any,
    storage_root: Path,
    monkeypatch: Any,
) -> None:
    """建档 → 三级培训/考试/签字 → 上岗证 → 自动归档 → 导出与收尾。"""
    sessions = shared_session_factory
    clock = FakeClock(now())
    rig = FlowRig(sessions, clock)
    patch_cards(rig.fake)
    fake_wjx = FakeWenjuanxing()
    monkeypatch.setattr(exam_config, "open_wjx_client", lambda: make_wjx_client(fake_wjx))
    monkeypatch.setattr(exam_fetch, "open_card_client", lambda: rig.cards)
    await enable_exams_for_all_levels(db_session, VIDS)

    # 权限初始化：中转表三张表＋「员工」「签字人」角色（授权、建签字行要它们）
    bitable = await bootstrapped(db_session, rig.fake)
    await setup_access(db_session, bitable, operator=OPERATOR)

    # ── 1. 建档：HR 出现灰度部门的新员工，跑一轮建档扫描 ──
    hire_date = d(1)
    seed = await seed_gray_workshop(db_session, hire_date=hire_date)
    company_course, company_lesson = await make_required_course(
        db_session, title=f"E2E公司级必修课{seed.tag}", level_tag="company"
    )
    common_course, common_lesson = await make_required_course(
        db_session, title=f"E2E通用必修课{seed.tag}", level_tag="common"
    )
    department_course, department_lesson = await make_required_course(
        db_session, title=f"E2E部门级必修课{seed.tag}", level_tag="department"
    )
    team_course, team_lesson = await make_required_course(
        db_session, title=f"E2E班组级必修课{seed.tag}", level_tag="team"
    )
    await db_session.flush()

    scan = await ArchiveScanner(sessions).run()
    assert (scan.scanned, scan.built, scan.failed, scan.duplicates) == (1, 1, 0, 0)

    async with sessions() as db:
        found = (
            (
                await db.execute(
                    select(TrainingArchive).where(
                        TrainingArchive.employee_number == seed.newcomer_no
                    )
                )
            )
            .scalars()
            .all()
        )
    assert len(found) == 1
    archive_id = found[0].id

    archive = await archive_of(sessions, archive_id)
    assert archive.archive_no == f"{hire_date.year}-{seed.newcomer_no}"
    assert (archive.name, archive.department, archive.position) == (
        seed.newcomer_name, seed.department, "萃取操作工",
    )
    assert (archive.team, archive.employment_type) == ("一班", "合同制")
    assert archive.feishu_user_id == seed.account("employee")
    assert archive.company_trainer_name == seed.company_trainer_name
    assert archive.company_trainer_feishu_user_id == seed.account("company_trainer")
    assert archive.department_trainer_name == seed.officer_name
    assert archive.department_trainer_feishu_user_id == seed.account("department_trainer")
    assert archive.department_manager_name == seed.manager_name
    assert archive.department_manager_feishu_user_id == seed.account("manager")
    assert archive.team_trainer_name is None  # 班组级负责人等分管安全员确认
    assert archive.issues in (None, [])
    assert (archive.overall_status, archive.current_level) == (STATUS_PENDING_START, "company")

    # 三级进度：预选日期、内容清单快照、班组级候选
    preselected = prefill(hire_date, {})
    for code, hours, items in (
        ("company", 8, COMPANY_ITEMS),
        ("department", 16, DEPARTMENT_ITEMS),
        ("team", 48, TEAM_ITEMS),
    ):
        level = await level_of(sessions, archive_id, code)
        assert level.level_status == LEVEL_PENDING_CONFIRM
        assert level.required_hours == hours
        assert level.scheduled_dates == [day.isoformat() for day in preselected[code]]
        assert level.training_content_version == SEED_VERSION
        assert level.training_content_snapshot == _expected_snapshot(items)
    team_level = await level_of(sessions, archive_id, "team")
    assert [candidate["employee_number"] for candidate in team_level.trainer_candidates or []] == [
        f"E2E-{seed.tag}-LDR"
    ]

    # 公司级＋通用必修线上课自动指派，学习任务卡入队；欢迎卡＋公司级确定培训时间卡入队
    assigned = await assignments_of(db_session, archive_id)
    assert set(assigned) == {company_course.title, common_course.title}
    assert all(row.source == ASSIGNMENT_SOURCE_BY_LEVEL for row in assigned.values())
    learn_cards = await deliveries_of(sessions, archive_id, CARD_LEARN_TASK)
    assert len(learn_cards) == 2
    queued = {row.card_type for row in await deliveries_of(sessions, archive_id)}
    assert queued == {CARD_WELCOME, CARD_TASK, CARD_LEARN_TASK}

    # ── 2. 发卡：公司级确定培训时间卡、欢迎卡先后送达（中转表同一轮跟上） ──
    first = await rig.round()
    assert first.transit_synced >= 1
    company_task = await delivery_of(sessions, archive_id, CARD_TASK, "company")
    assert company_task.status == DELIVERY_SENT
    assert company_task.recipient_feishu_user_id == seed.account("company_trainer")
    second = await rig.round()
    assert second.cards_sent >= 1
    welcome = (await deliveries_of(sessions, archive_id, CARD_WELCOME))[0]  # 欢迎卡不挂级次
    assert welcome.status == DELIVERY_SENT
    assert welcome.recipient_feishu_user_id == seed.account("employee")
    assert any(
        "欢迎加入 · 三级安全培训" in text_of(card)
        for card in rig.fake.sent_cards(seed.account("employee"))
    )

    # ── 3. 确定公司级培训时间：级联顺延部门级、班组级 ──
    company_start = d(2)
    status = await click_card(
        sessions, company_task,
        archive_id=archive_id,
        user=seed.account("company_trainer"),
        action=ACTION_CONFIRM_SCHEDULE,
        form=confirm_form([company_start]),
    )
    assert status == DONE
    company_level = await level_of(sessions, archive_id, "company")
    assert company_level.level_status == LEVEL_PENDING_CONFIRM  # 起始日未到，等调度步开训
    assert company_level.scheduled_dates == [company_start.isoformat()]
    assert company_level.actual_hours == 8
    assert company_level.trainer_confirmed_feishu_user_id == seed.account("company_trainer")
    expected_after_company = prefill(hire_date, {"company": [company_start]})
    department_level = await level_of(sessions, archive_id, "department")
    assert department_level.scheduled_dates == [
        day.isoformat() for day in expected_after_company["department"]
    ]
    team_level = await level_of(sessions, archive_id, "team")
    assert team_level.scheduled_dates == [day.isoformat() for day in expected_after_company["team"]]
    logs = await change_logs(sessions, archive_id)
    cascades = [log for log in logs if log[5] == CASCADE_REASON]
    assert [log[1] for log in cascades] == ["scheduled_dates", "scheduled_dates"]

    # 公司级必修课的截止时间跟着新确认的培训日走（P2-8 甲）
    async with sessions() as db:
        company_assignment = (
            (
                await db.execute(
                    select(LearnAssignment).where(
                        LearnAssignment.archive_id == archive_id,
                        LearnAssignment.course_id == company_course.id,
                    )
                )
            )
            .scalar_one()
        )
    assert company_assignment.deadline_at is not None
    assert company_assignment.deadline_at.date() == company_start

    # ── 4. 到点开训：调度步把公司级升「培训中」；通知卡与部门级确认卡发出 ──
    clock.advance_to(day_at(company_start))
    promoted = await rig.round()
    assert promoted.levels_promoted >= 1
    company_level = await level_of(sessions, archive_id, "company")
    assert (company_level.level_status, company_level.level_started_date) == (
        LEVEL_TRAINING, company_start,
    )
    archive = await archive_of(sessions, archive_id)
    assert (archive.overall_status, archive.current_level) == (STATUS_IN_PROGRESS, "company")
    notice = await delivery_of(sessions, archive_id, "notice", "company")
    assert notice.status == DELIVERY_SENT
    department_task = await delivery_of(sessions, archive_id, CARD_TASK, "department")
    assert department_task.status == DELIVERY_SENT
    # 部门级的课还没指派（本级进「培训中」才指派）
    assert set(await assignments_of(db_session, archive_id)) == {
        company_course.title, common_course.title,
    }

    # ── 5. 必修线上课没学完：「培训完成」被拦，拒绝文案点名没学完的课 ──
    gate = await click_card(
        sessions, company_task,
        archive_id=archive_id,
        user=seed.account("company_trainer"), action=ACTION_COMPLETE,
    )
    assert gate == REJECTED
    assert (await level_of(sessions, archive_id, "company")).level_status == LEVEL_TRAINING
    updated = text_of(last_update(rig.fake, company_task.message_id or ""))
    assert "线上必修课还没学完" in updated
    assert company_course.title in updated and common_course.title in updated
    assert "0 门／共 2 门" in updated

    # ── 6. 线上学习：学完两门公司级必修课，途中各过一次点按验证 ──
    learn_start = day_at(company_start, 9, 30)
    company_task_row = await finish_required_course(
        rig, db_session, archive_id,
        level_code="company", course_title=company_course.title,
        lesson=company_lesson, start=learn_start,
    )
    await finish_required_course(
        rig, db_session, archive_id,
        level_code="company", course_title=common_course.title,
        lesson=common_lesson, start=learn_start + timedelta(minutes=30),
    )
    counts = await challenge_event_counts(db_session, company_task_row.id)
    assert counts == {"challenge_issued": 1, "challenge_passed": 1}
    archive = await archive_of(sessions, archive_id)
    assert await learn_gate.pending_required_tasks(
        db_session, archive=archive, level_code="company"
    ) == []
    records = await learn_archive_records.collect_training_records(db_session, archive)
    company_records = next(
        item for item in records.levels if item.level_code == "company"
    )
    assert len(company_records.online_entries) == 2
    assert all(entry.course_completed for entry in company_records.online_entries)
    assert company_records.online_total_seconds > 0
    assert records.required_pending_levels == []

    # ── 7. 培训完成 → 考试：级次停「待考试」，场次绑定员工，邀请卡入队 ──
    done = await click_card(
        sessions, company_task,
        archive_id=archive_id,
        user=seed.account("company_trainer"), action=ACTION_COMPLETE,
    )
    assert done == DONE
    company_level = await level_of(sessions, archive_id, "company")
    assert company_level.level_status == LEVEL_PENDING_EXAM
    session = await exam_session_of(sessions, archive_id, "company")
    assert (session.session_no, session.status) == (1, "待作答")
    assert session.bound_feishu_user_id == seed.account("employee")
    assert (session.pass_score, session.pass_score_version) == (80, "2026-12-03")
    assert session.invited_at is not None
    assert len(session.token) >= 32
    invite = await delivery_of(sessions, archive_id, CARD_EXAM_INVITE, "company")
    assert (invite.payload or {})["token"] == session.token

    await take_exam_and_pass(
        rig, fake_wjx, archive_id,
        level_code="company",
        learner_account=seed.account("employee"),
        trainer_account=seed.account("company_trainer"),
    )

    # ── 8. 签字取证（公司级）→ 完成并放行部门级 ──
    await capture_level_signatures(
        rig, db_session, archive_id,
        level_code="company",
        employee_account=seed.account("employee"),
        trainer_account=seed.account("company_trainer"),
    )
    assert (await level_of(sessions, archive_id, "company")).level_status == LEVEL_COMPLETED
    archive = await archive_of(sessions, archive_id)
    assert (archive.current_level, archive.overall_status) == ("department", STATUS_IN_PROGRESS)

    # ── 9. 部门级：确认时间（改期→班组级再级联）→ 开训 → 学课 → 完成 → 考试 → 签字 ──
    department_start = d(3)
    department_mid = d(5)
    status = await click_card(
        sessions, department_task,
        archive_id=archive_id,
        user=seed.account("department_trainer"),
        action=ACTION_CONFIRM_SCHEDULE,
        form=confirm_form([department_start, department_mid]),
    )
    assert status == DONE
    expected_after_dept = prefill(
        hire_date,
        {"company": [company_start], "department": [department_start, department_mid]},
    )
    team_level = await level_of(sessions, archive_id, "team")
    assert team_level.scheduled_dates == [day.isoformat() for day in expected_after_dept["team"]]
    clock.advance_to(day_at(department_start))
    promoted = await rig.round()
    assert promoted.levels_promoted >= 1
    department_level = await level_of(sessions, archive_id, "department")
    assert (department_level.level_status, department_level.level_started_date) == (
        LEVEL_TRAINING, department_start,
    )
    assert set(await assignments_of(db_session, archive_id)) == {
        company_course.title, common_course.title, department_course.title,
    }
    await finish_required_course(
        rig, db_session, archive_id,
        level_code="department", course_title=department_course.title,
        lesson=department_lesson, start=day_at(department_start, 9, 30),
    )
    done = await click_card(
        sessions, department_task,
        archive_id=archive_id,
        user=seed.account("department_trainer"), action=ACTION_COMPLETE,
    )
    assert done == DONE
    assert (await level_of(sessions, archive_id, "department")).level_status == LEVEL_PENDING_EXAM
    await take_exam_and_pass(
        rig, fake_wjx, archive_id,
        level_code="department",
        learner_account=seed.account("employee"),
        trainer_account=seed.account("department_trainer"),
    )
    await capture_level_signatures(
        rig, db_session, archive_id,
        level_code="department",
        employee_account=seed.account("employee"),
        trainer_account=seed.account("department_trainer"),
    )
    assert (await level_of(sessions, archive_id, "department")).level_status == LEVEL_COMPLETED
    archive = await archive_of(sessions, archive_id)
    assert (archive.current_level, archive.overall_status) == ("team", STATUS_IN_PROGRESS)

    # ── 10. 班组级负责人确认卡（部门级培训师在候选里确认班长）→ 班组级任务卡 ──
    await rig.send_only()
    team_confirm = await delivery_of(sessions, archive_id, "team_confirm", "team")
    assert team_confirm.recipient_feishu_user_id == seed.account("department_trainer")
    assert team_confirm.status == DELIVERY_SENT
    status = await click_card(
        sessions, team_confirm,
        archive_id=archive_id,
        user=seed.account("department_trainer"), action=ACTION_CONFIRM_TEAM,
    )
    assert status == DONE
    archive = await archive_of(sessions, archive_id)
    assert (archive.team_trainer_name, archive.team_trainer_feishu_user_id) == (
        seed.team_leader_name, seed.account("team_leader"),
    )
    await rig.send_only()
    team_task = await delivery_of(sessions, archive_id, CARD_TASK, "team")
    assert team_task.status == DELIVERY_SENT
    assert team_task.recipient_feishu_user_id == seed.account("team_leader")

    # ── 11. 班组级：确认 → 开训 → 学课 → 完成 → 考试 → 签字 → 三级齐 ──
    team_dates = expected_after_dept["team"]
    status = await click_card(
        sessions, team_task,
        archive_id=archive_id,
        user=seed.account("team_leader"),
        action=ACTION_CONFIRM_SCHEDULE,
        form=confirm_form(team_dates),
    )
    assert status == DONE
    team_start = team_dates[0]
    clock.advance_to(day_at(team_start))
    promoted = await rig.round()
    assert promoted.levels_promoted >= 1
    team_level = await level_of(sessions, archive_id, "team")
    assert team_level.level_status == LEVEL_TRAINING
    assert set(await assignments_of(db_session, archive_id)) == {
        company_course.title, common_course.title,
        department_course.title, team_course.title,
    }
    await finish_required_course(
        rig, db_session, archive_id,
        level_code="team", course_title=team_course.title,
        lesson=team_lesson, start=day_at(team_start, 9, 30),
    )
    done = await click_card(
        sessions, team_task,
        archive_id=archive_id,
        user=seed.account("team_leader"), action=ACTION_COMPLETE,
    )
    assert done == DONE
    assert (await level_of(sessions, archive_id, "team")).level_status == LEVEL_PENDING_EXAM
    await take_exam_and_pass(
        rig, fake_wjx, archive_id,
        level_code="team",
        learner_account=seed.account("employee"),
        trainer_account=seed.account("team_leader"),
    )
    await capture_level_signatures(
        rig, db_session, archive_id,
        level_code="team",
        employee_account=seed.account("employee"),
        trainer_account=seed.account("team_leader"),
    )
    for code in ("company", "department", "team"):
        assert (await level_of(sessions, archive_id, code)).level_status == LEVEL_COMPLETED
    archive = await archive_of(sessions, archive_id)
    assert (archive.overall_status, archive.current_level) == (STATUS_PENDING_WORK_CERT, "team")

    # ── 12. 上岗证：部门经理签字＋批准上岗日期 → 取证 → 自动归档（不发卡） ──
    await rig.round()  # 建签字行把上岗证点挂到人员行、授权并排上岗证卡
    work_cert = await sign_records_of(sessions, archive_id, "work_cert")
    assert set(work_cert) == {"manager"}
    manager_point = work_cert["manager"]
    assert (manager_point.signee_name, manager_point.signee_feishu_user_id) == (
        seed.manager_name, seed.account("manager"),
    )
    assert manager_point.status == SIGN_PENDING_SIGN
    await rig.send_only()
    work_cert_card = next(
        card
        for card in await deliveries_of(sessions, archive_id, CARD_WORK_CERT)
        if card.recipient_feishu_user_id == seed.account("manager")
    )
    assert work_cert_card.status == DELIVERY_SENT

    settings = await load_settings(db_session)
    sign_point(
        rig.fake, settings, manager_point,
        png=signature_png(3), signer_id=seed.account("manager"),
        updated_at_ms=SIGNED_AT_MS,
    )
    person_table = settings.bitable_table_ids["person"]
    rig.fake.tables[person_table]["records"][manager_point.bitable_record_id or ""][
        "批准上岗日期"
    ] = APPROVED_AT_MS
    cards_before_archive = await deliveries_of(sessions, archive_id)
    stats = await rig.round()

    assert stats.sign_work_certs_signed == 1
    archive = await archive_of(sessions, archive_id)
    approved_date = datetime.fromtimestamp(APPROVED_AT_MS / 1000, tz=APP_TZ).date()
    assert archive.approved_work_date == approved_date  # 批准上岗日期写入档案
    assert archive.overall_status == STATUS_ARCHIVED
    assert archive.archived_at is not None
    assert archive.archived_by_name == "系统自动归档"
    logs = await change_logs(sessions, archive_id)
    reason = archive_actions.AUTO_ARCHIVE_REASON
    assert (
        "archive", "overall_status", STATUS_PENDING_WORK_CERT, STATUS_ARCHIVED,
        "system", reason,
    ) in logs
    assert (
        "archive", "archived_at", None, archive.archived_at.isoformat(), "system", reason
    ) in logs
    assert ("archive", "archived_by_name", None, "系统自动归档", "system", reason) in logs
    assert len(await deliveries_of(sessions, archive_id)) == len(cards_before_archive)
    # 员工被移出「签字人」角色（取证齐了不再需要）
    assert seed.account("employee") not in rig.fake.role_members(
        settings.bitable_app_token, settings.signer_role_id
    )

    # ── 13. 中转表同步生成过这份档案的内容（假件里看得到） ──
    assert archive.transit_synced_at is not None and archive.transit_dirty_at is None
    person_rows = [
        fields
        for fields in rig.fake.tables[person_table]["records"].values()
        if fields.get("档案编号") == archive.archive_no
    ]
    assert len(person_rows) == 1
    person_row = person_rows[0]
    assert person_row["姓名"] == seed.newcomer_name
    assert person_row["总状态"] == STATUS_ARCHIVED
    assert person_row["当前级次"] == "班组级"

    # ── 14. 导出 PDF：线上学习明细与上岗证都在 ──
    pdf = await archive_export.export_archive_pdf(
        db_session, archive_id, exported_by=EXPORTED_BY, exported_at=now()
    )
    assert pdf is not None and pdf[:5] == b"%PDF-"
    with pdfplumber.open(io.BytesIO(pdf)) as document:
        texts = [page.extract_text() or "" for page in document.pages]
    assert any("上岗证" in text for text in texts)
    assert any("新员工三级安全教育卡" in text for text in texts)
    assert sum("培训签到表" in text for text in texts) >= 3
    assert sum("线上培训明细" in text for text in texts) >= 3  # 三级出勤页各带一块明细
    all_text = "".join(texts)
    for course in (company_course, common_course, department_course, team_course):
        assert course.title in all_text
    assert "85" in all_text  # 考核结果随导出件带出

    # ── 15. 跟进：已归档的档案不再产生任何催办 ──
    clock.advance_to(day_at(d(12), 12, 0))
    async with sessions() as db:
        round_settings = await load_settings(db)
        scannable = await repository.list_archives_for_followup(
            db,
            departments=round_settings.gray_departments,
            statuses=(*sorted(MANAGED_OVERALL_STATUSES), "停滞"),
            limit=500,
        )
    assert scannable == []  # 已归档不在跟进轮的扫描范围里
    followup_stats = await followup.run_followup_round(sessions, clock=clock)
    assert followup_stats.archives_scanned == 0
    assert followup_stats.cases_found == 0
    assert followup_stats.reminders_sent == 0
    assert followup_stats.stalled_marked == 0
    async with sessions() as db:
        reminder_logs = (
            (
                await db.execute(
                    select(FollowupLog).where(FollowupLog.archive_id == archive_id)
                )
            )
            .scalars()
            .all()
        )
    assert reminder_logs == []
    assert len(await deliveries_of(sessions, archive_id)) == len(cards_before_archive)
