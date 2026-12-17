"""L4-05：学习台账——状态判定、筛选、导出、操作（催办/处理异常/重置底照）。"""

from __future__ import annotations

import io
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppException
from app.core.time import APP_TZ
from app.modules.safety.constants import SESSION_PAUSED
from app.modules.safety.models import (
    CardDelivery,
    LearnAssignment,
    LearnFaceProfile,
    LearnSession,
)
from app.modules.safety.service import learn_assignments, learn_ledger, learn_sessions
from app.modules.safety.service.change_log import Operator
from app.modules.safety.service.config import load_settings
from app.modules.safety.service.learn_enroll import enroll as enroll_face
from app.modules.safety.service.learn_face.fake import FakeFaceVerifier
from app.modules.safety.service.learn_ledger import LedgerFilters
from tests.modules.safety.conftest import (
    add_hr_employee,
    add_identity_user,
    unique_tag,
)
from tests.modules.safety.test_learn_face import GOOD_IMAGE
from tests.modules.safety.test_learn_sessions import START, _course_with_lessons, _tick

NOW = datetime(2026, 12, 15, 10, 0, tzinfo=UTC)


async def _mk_task(
    db_session: AsyncSession,
    *,
    employee_no: str | None = None,
    with_archive: bool = False,
) -> tuple[LearnAssignment, list[Any], str]:
    """一个任务（默认未开始）：返回 (任务, 小节列表, 工号)。"""
    if employee_no is None:
        employee_no = await add_hr_employee(
            db_session,
            department=f"L4TEST-车间{unique_tag()}",
            number=f"L4T-{unique_tag()}",
            name=f"L4TEST-台账{unique_tag()}",
        )
        await add_identity_user(
            db_session, name=f"L4TEST-{employee_no}", employee_no=employee_no,
            department="L4TEST-车间",
        )
    course, lessons = await _course_with_lessons(db_session, video_count=1, duration=600.0)
    created = (
        await learn_assignments.assign_course(
            db_session, course=course, employee_nos=[employee_no], operator=Operator.system()
        )
    ).created
    assert len(created) == 1
    return created[0], lessons, employee_no


async def _rows(db_session: AsyncSession, filters: LedgerFilters) -> list[dict[str, Any]]:
    rows, _total = await learn_ledger.ledger_rows(db_session, filters, page=1, page_size=100)
    return rows


async def test_ledger_status_judgments(db_session: AsyncSession) -> None:
    """状态判定：未开始/进行中/已完成/已暂停（原因）/异常待处理/已逾期（叠加）。"""
    assignment, lessons, employee_no = await _mk_task(db_session)
    from app.modules.safety.repository import upsert_raw_settings

    await upsert_raw_settings(db_session, {"learn.face_mode": "optional"})  # 不拦未注册的
    settings = await load_settings(db_session)

    # 未开始（没开过会话）
    rows = await _rows(db_session, LedgerFilters(status="not_started"))
    row = next(r for r in rows if r["id"] == str(assignment.id))
    assert row["status"] == "not_started" and row["overdue"] is False

    # 进行中：开过会话
    view = await learn_sessions.start_session(
        db_session, employee_no=employee_no, assignment_id=assignment.id,
        lesson_id=lessons[0].id, settings=settings, moment=START,
        face_verifier=FakeFaceVerifier(),
    )
    await db_session.flush()
    rows = await _rows(db_session, LedgerFilters(status="in_progress"))
    row = next(r for r in rows if r["id"] == str(assignment.id))
    assert row["status"] == "in_progress"

    # 已暂停（人脸暂停，原因 face）
    session_row = (
        await db_session.execute(
            select(LearnSession).where(LearnSession.session_token == view["session_token"])
        )
    ).scalar_one()
    session_row.status = SESSION_PAUSED
    await db_session.flush()
    rows = await _rows(db_session, LedgerFilters(status="paused"))
    row = next(r for r in rows if r["id"] == str(assignment.id))
    assert row["status"] == "paused" and row["paused_reason"] == "challenge_timeout"

    # 异常待处理：标上异常
    assignment.abnormal_at = NOW
    assignment.abnormal_reason = "face_failed"
    await db_session.flush()
    rows = await _rows(db_session, LedgerFilters(status="abnormal"))
    assert any(r["id"] == str(assignment.id) for r in rows)
    row = next(r for r in rows if r["id"] == str(assignment.id))
    assert row["status"] == "abnormal"

    # 处理后不再异常
    assignment.resolved_at = NOW + timedelta(hours=1)
    await db_session.flush()
    rows = await _rows(db_session, LedgerFilters(status="abnormal"))
    assert not any(r["id"] == str(assignment.id) for r in rows)

    # 已逾期：截止时间早于现在且未完成（叠加在基础状态上；
    # 上一步「处理过」的 resolved_at 清掉，模拟又出了新异常）
    assignment.resolved_at = None
    assignment.deadline_at = START
    await db_session.flush()
    rows = await _rows(db_session, LedgerFilters(status="overdue"))
    row = next(r for r in rows if r["id"] == str(assignment.id))
    assert row["overdue"] is True and row["status"] == "abnormal"


async def test_ledger_filters_and_aggregates(db_session: AsyncSession) -> None:
    """筛选（关键字/必修未完成）与聚合（进度、分类型时长、人脸统计、发卡状态）。"""
    assignment, lessons, employee_no = await _mk_task(db_session)
    from app.modules.safety.repository import upsert_raw_settings

    await upsert_raw_settings(db_session, {"learn.face_mode": "optional"})
    settings = await load_settings(db_session)
    await learn_sessions.start_session(
        db_session, employee_no=employee_no, assignment_id=assignment.id,
        lesson_id=lessons[0].id, settings=settings, moment=START,
        face_verifier=FakeFaceVerifier(),
    )
    session_row = (
        await db_session.execute(
            select(LearnSession).where(LearnSession.assignment_id == assignment.id)
        )
    ).scalar_one()
    session_row.challenge_id = None
    session_row.status = "active"
    session_row.face_issued = 2
    session_row.face_passed = 1
    session_row.challenge_issued = 3
    session_row.challenge_passed = 2
    session_row.challenge_timeout = 1
    await db_session.flush()

    rows = await _rows(db_session, LedgerFilters(keyword=assignment.employee_no))
    assert len(rows) == 1
    row = rows[0]
    assert row["lesson_total"] == 1 and row["lesson_done"] == 0
    assert row["face_issued"] == 2 and row["face_passed"] == 1
    assert row["tap_issued"] == 3 and row["tap_timeout"] == 1
    assert row["card_status"] == "pending"

    required = await _rows(db_session, LedgerFilters(status="required_pending"))
    assert any(r["id"] == str(assignment.id) for r in required)


async def test_ledger_remind_and_resolve(db_session: AsyncSession) -> None:
    """催办（入队学习提醒卡＋留痕；完成/撤回 409）与处理异常（409/成功）。"""
    assignment, _lessons, _employee_no = await _mk_task(db_session)

    created = await learn_ledger.remind_assignment(
        db_session, assignment.id, operator=Operator.system(), moment=NOW
    )
    await db_session.flush()
    assert created is True
    cards = (
        (
            await db_session.execute(
                select(CardDelivery).where(
                    CardDelivery.dedupe_key.like(f"learn_remind:{assignment.id}:%")
                )
            )
        )
        .scalars()
        .all()
    )
    assert len(cards) == 1

    # 已完成任务不能催
    assignment.status = "completed"
    await db_session.flush()
    with pytest.raises(AppException):
        await learn_ledger.remind_assignment(
            db_session, assignment.id, operator=Operator.system(), moment=NOW
        )
    assignment.status = "not_started"
    await db_session.flush()

    # 没有异常时处理 → 409
    with pytest.raises(AppException):
        await learn_ledger.resolve_abnormal(
            db_session, assignment.id, operator=Operator.system(), moment=NOW
        )
    assignment.abnormal_at = NOW
    assignment.abnormal_reason = "face_failed"
    await db_session.flush()
    result = await learn_ledger.resolve_abnormal(
        db_session, assignment.id, operator=Operator.system(), moment=NOW
    )
    await db_session.flush()
    assert result["resolved_at"] is not None
    refreshed = (
        await db_session.execute(
            select(LearnAssignment)
            .where(LearnAssignment.id == assignment.id)
            .execution_options(populate_existing=True)
        )
    ).scalar_one()
    assert refreshed.abnormal_reason == "face_failed"  # 原因保留作历史
    assert refreshed.resolved_at is not None


async def test_ledger_reset_face_profile(db_session: AsyncSession, storage_root: Any) -> None:
    """重置底照：必须写原因；成功软删＋留事件；之后工人可重注册。"""
    employee_no = await add_hr_employee(
        db_session, department="L4TEST-车间", number=f"L4T-{unique_tag()}",
        name=f"L4TEST-底照{unique_tag()}",
    )
    await add_identity_user(
        db_session, name=f"L4TEST-{employee_no}", employee_no=employee_no,
        department="L4TEST-车间",
    )
    settings = await load_settings(db_session)
    profile = await enroll_face(
        db_session, employee_no=employee_no, employee_name="L4TEST-底照",
        image=GOOD_IMAGE, content_type="image/jpeg", id_name=None, id_number=None,
        settings=settings, moment=START, verifier=FakeFaceVerifier(),
    )
    await db_session.flush()

    from app.modules.safety.service.learn_enroll import reset_face_profile

    with pytest.raises(AppException):
        await reset_face_profile(
            db_session, employee_no=employee_no, reason="  ",
            operator=Operator.system(), moment=NOW,
        )
    await reset_face_profile(
        db_session, employee_no=employee_no, reason="照片模糊",
        operator=Operator.system(), moment=NOW,
    )
    await db_session.flush()
    rows = (
        (
            await db_session.execute(
                select(LearnFaceProfile).where(LearnFaceProfile.employee_no == employee_no)
            )
        )
        .scalars()
        .all()
    )
    assert all(row.is_deleted for row in rows)
    again = await enroll_face(
        db_session, employee_no=employee_no, employee_name="L4TEST-底照",
        image=GOOD_IMAGE, content_type="image/jpeg", id_name=None, id_number=None,
        settings=settings, moment=NOW, verifier=FakeFaceVerifier(),
    )
    assert again.id != profile.id


async def test_ledger_export_workbook(db_session: AsyncSession) -> None:
    """导出 Excel：读回断言表头与一行内容。"""
    from openpyxl import load_workbook  # noqa: PLC0415

    assignment, _lessons, _employee_no = await _mk_task(db_session)
    rows = await _rows(db_session, LedgerFilters(keyword=assignment.employee_no))
    assert rows
    wb = learn_ledger.export_workbook(rows)
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    wb2 = load_workbook(buf)
    ws = wb2.active
    assert ws is not None
    headers = [cell.value for cell in next(ws.iter_rows(min_row=1, max_row=1))]
    assert headers[0] == "姓名" and len(headers) == 17
    data_row = [cell.value for cell in next(ws.iter_rows(min_row=2, max_row=2))]
    assert data_row[0] == rows[0]["employee_name"]
    assert data_row[3] == rows[0]["course_title"]


# ── HTTP 契约 ──


async def test_ledger_endpoints_over_http(
    db_client: AsyncClient, db_session: AsyncSession
) -> None:
    """台账列表/详情/导出（HTTP）：列表带本用例关键字只中自己的任务。"""
    assignment, _lessons, employee_no = await _mk_task(db_session)
    res = await db_client.get(
        "/api/v1/safety/learn/ledger",
        params={"keyword": employee_no, "page_size": 10},
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["meta"]["total"] == 1
    assert body["data"][0]["employee_no"] == employee_no

    detail = await db_client.get(f"/api/v1/safety/learn/ledger/{assignment.id}")
    assert detail.status_code == 200, detail.text
    assert detail.json()["data"]["id"] == str(assignment.id)
    assert "events" in detail.json()["data"]

    export = await db_client.get(
        "/api/v1/safety/learn/ledger/export", params={"keyword": employee_no}
    )
    assert export.status_code == 200
    assert "spreadsheetml" in export.headers["content-type"]

    missing = await db_client.get(f"/api/v1/safety/learn/ledger/{uuid.uuid4()}")
    assert missing.status_code == 404


async def test_ledger_actions_over_http(
    db_client: AsyncClient, db_session: AsyncSession
) -> None:
    """催办与处理异常（HTTP 写路径）；重置底照缺原因 422。"""
    assignment, _lessons, employee_no = await _mk_task(db_session)
    from app.modules.safety.service.learn_enroll import enroll as enroll_face

    settings = await load_settings(db_session)
    await enroll_face(
        db_session, employee_no=employee_no, employee_name="L4TEST-台账",
        image=GOOD_IMAGE, content_type="image/jpeg", id_name=None, id_number=None,
        settings=settings, moment=START, verifier=FakeFaceVerifier(),
    )
    await db_session.flush()

    remind = await db_client.post(f"/api/v1/safety/learn/assignments/{assignment.id}/remind")
    assert remind.status_code == 200, remind.text
    assert remind.json()["data"]["queued"] is True

    resolve_empty = await db_client.post(
        f"/api/v1/safety/learn/assignments/{assignment.id}/resolve"
    )
    assert resolve_empty.status_code == 409

    reset = await db_client.post(
        f"/api/v1/safety/learn/face-profiles/{employee_no}/reset", json={"reason": ""}
    )
    assert reset.status_code == 422
    reset_ok = await db_client.post(
        f"/api/v1/safety/learn/face-profiles/{employee_no}/reset",
        json={"reason": "换人了"},
    )
    assert reset_ok.status_code == 200, reset_ok.text


async def test_e2e_face_to_ledger_export(
    db_session: AsyncSession, storage_root: Any, archive_factory: Callable[..., Any]
) -> None:
    """端到端：注册 → 开课人脸通过 → 学习 → 档案显示人脸 → 台账可见 → 导出。"""
    from app.modules.safety.constants import EVENT_LESSON_COMPLETED
    from app.modules.safety.models import LearnEvent
    from app.modules.safety.service import learn_archive_records

    archive = await archive_factory(tag="L4T", suffix=unique_tag())
    employee_no = archive.employee_number
    await add_hr_employee(
        db_session, department=archive.department, number=employee_no, name=archive.name
    )
    await add_identity_user(
        db_session, name=f"L4TEST-{employee_no}", employee_no=employee_no,
        department=archive.department,
    )
    settings = await load_settings(db_session)
    await enroll_face(
        db_session, employee_no=employee_no, employee_name=archive.name,
        image=GOOD_IMAGE, content_type="image/jpeg", id_name=None, id_number=None,
        settings=settings, moment=START, verifier=FakeFaceVerifier(),
    )
    assignment, lessons, _no = await _mk_task(db_session, employee_no=employee_no)
    view = await learn_sessions.start_session(
        db_session, employee_no=employee_no, assignment_id=assignment.id,
        lesson_id=lessons[0].id, settings=settings, moment=START,
        face_verifier=FakeFaceVerifier(),
    )
    assert view["challenge"] is not None
    await learn_sessions.pass_face_challenge(
        db_session, employee_no=employee_no,
        challenge_id=uuid.UUID(view["challenge"]["challenge_id"]),
        image=GOOD_IMAGE, settings=settings, moment=_tick(START, 20),
        face_verifier=FakeFaceVerifier(),
    )
    # 学到片尾（600 秒片：分界线到 595 即完成；40 拍 × 15 秒；
    # 时刻从人脸通过那一拍（+20s）起算，避免 elapsed 为负被判跳看）
    moment = _tick(START, 20)
    position = 15.0
    for _step in range(40):
        moment = _tick(moment, 15)
        outcome = await learn_sessions.heartbeat(
            db_session, employee_no=employee_no, token=view["session_token"],
            position=position, page=None, settings=settings, moment=moment,
            face_verifier=FakeFaceVerifier(),
        )
        assert outcome.status_code == 200, outcome.message
        if outcome.challenge is not None:
            # 到了点按验证的阈值：当场通过，再继续下一拍
            await learn_sessions.pass_challenge(
                db_session, employee_no=employee_no,
                challenge_id=uuid.UUID(outcome.challenge["challenge_id"]),
                settings=settings, moment=_tick(moment, 5),
            )
            moment = _tick(moment, 5)
        position += 15
    await db_session.flush()
    assignment_row = (
        await db_session.execute(
            select(LearnAssignment)
            .where(LearnAssignment.id == assignment.id)
            .execution_options(populate_existing=True)
        )
    ).scalar_one()
    assert assignment_row.status == "completed"
    assert assignment_row.completed_at is not None

    # 档案培训记录显示「人脸核验」
    assert assignment_row.archive_id == archive.id
    records = await learn_archive_records.collect_training_records(db_session, archive)
    company = next(item for item in records.levels if item.level_code == "company")
    assert company.online_entries
    assert company.online_entries[0].verification_method == "face"

    # 台账可见（已完成）＋人脸统计
    rows = await _rows(db_session, LedgerFilters(keyword=employee_no))
    assert rows and rows[0]["status"] == "completed"
    assert rows[0]["face_passed"] == 1 and rows[0]["face_issued"] == 1
    wb = learn_ledger.export_workbook(rows)
    assert wb.active.max_row == 2

    # 完成事件已留痕
    event = (
        await db_session.execute(
            select(LearnEvent).where(
                LearnEvent.assignment_id == assignment.id,
                LearnEvent.event_type == EVENT_LESSON_COMPLETED,
            )
        )
    ).scalar_one()
    assert event is not None


# ── 日期筛选与导出时区（验收修复）──


async def _start_with_heartbeat(
    db_session: AsyncSession,
    assignment: LearnAssignment,
    lessons: list[Any],
    employee_no: str,
    *,
    heartbeat_at: datetime,
) -> None:
    """开一个会话并把「最后一拍」摆到指定时刻（台账最后学习时间的数据源）。"""
    from app.modules.safety.repository import upsert_raw_settings

    await upsert_raw_settings(db_session, {"learn.face_mode": "optional"})
    settings = await load_settings(db_session)
    view = await learn_sessions.start_session(
        db_session, employee_no=employee_no, assignment_id=assignment.id,
        lesson_id=lessons[0].id, settings=settings, moment=START,
        face_verifier=FakeFaceVerifier(),
    )
    await db_session.flush()
    session_row = (
        await db_session.execute(
            select(LearnSession).where(LearnSession.session_token == view["session_token"])
        )
    ).scalar_one()
    session_row.last_heartbeat_at = heartbeat_at
    await db_session.flush()


async def test_ledger_study_time_filters_over_http(
    db_client: AsyncClient, db_session: AsyncSession
) -> None:
    """带 study_from/study_to 的列表 200 且筛选正确；不带时区的值按北京时间补。"""
    assignment, lessons, employee_no = await _mk_task(db_session)
    # 最后一拍 UTC 2026-12-15 17:00 ＝ 北京时间 2026-12-16 01:00
    await _start_with_heartbeat(
        db_session, assignment, lessons, employee_no,
        heartbeat_at=datetime(2026, 12, 15, 17, 0, tzinfo=UTC),
    )

    # 命中区间（UTC 起点＋带时区终点）：自己的任务在，且只中自己的
    hit = await db_client.get(
        "/api/v1/safety/learn/ledger",
        params={
            "keyword": employee_no,
            "study_from": "2026-12-15T00:00:00Z",
            "study_to": "2026-12-16T12:00:00+08:00",
        },
    )
    assert hit.status_code == 200, hit.text
    assert hit.json()["meta"]["total"] == 1
    assert hit.json()["data"][0]["employee_no"] == employee_no

    # 不带时区的区间按北京时间解释：北京 12-16 当天（含 01:00）能命中
    naive = await db_client.get(
        "/api/v1/safety/learn/ledger",
        params={
            "keyword": employee_no,
            "study_from": "2026-12-16T00:00:00",
            "study_to": "2026-12-17T00:00:00",
        },
    )
    assert naive.status_code == 200, naive.text
    assert naive.json()["meta"]["total"] == 1

    # 区间外：0 行
    miss = await db_client.get(
        "/api/v1/safety/learn/ledger",
        params={
            "keyword": employee_no,
            "study_from": "2026-12-01T00:00:00Z",
            "study_to": "2026-12-02T00:00:00Z",
        },
    )
    assert miss.status_code == 200, miss.text
    assert miss.json()["meta"]["total"] == 0

    # 坏日期 422
    bad = await db_client.get(
        "/api/v1/safety/learn/ledger",
        params={"keyword": employee_no, "study_from": "not-a-date"},
    )
    assert bad.status_code == 422


async def test_ledger_export_beijing_time_over_http(
    db_client: AsyncClient, db_session: AsyncSession
) -> None:
    """导出 Excel 的截止/最后学习时间按北京时间落格（原来直接截 UTC 串会差 8 小时）。"""
    from openpyxl import load_workbook  # noqa: PLC0415

    assignment, lessons, employee_no = await _mk_task(db_session)
    # 截止 UTC 12-30 18:00 ＝ 北京 12-31 02:00：直接 [:10] 会错成 12-30
    assignment.deadline_at = datetime(2026, 12, 31, 2, 0, tzinfo=APP_TZ)
    await db_session.flush()
    await _start_with_heartbeat(
        db_session, assignment, lessons, employee_no,
        heartbeat_at=datetime(2026, 12, 15, 17, 0, tzinfo=UTC),
    )

    export = await db_client.get(
        "/api/v1/safety/learn/ledger/export", params={"keyword": employee_no}
    )
    assert export.status_code == 200, export.text
    wb = load_workbook(io.BytesIO(export.content))
    ws = wb.active
    assert ws is not None
    data_row = [cell.value for cell in next(ws.iter_rows(min_row=2, max_row=2))]
    assert data_row[11] == "2026-12-31"  # 截止时间（北京时间日期）
    assert data_row[16] == "2026-12-16 01:00:00"  # 最后学习时间（北京时间）


async def test_ledger_export_limit_over_http(
    db_client: AsyncClient,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """超过导出上限返回 422 并提示收窄筛选，不静默截断（上限常量在用例里打小）。"""
    from app.modules.safety import router_learn

    monkeypatch.setattr(router_learn, "LEDGER_EXPORT_ROW_LIMIT", 1)
    course, _lessons = await _course_with_lessons(db_session, video_count=1, duration=600.0)
    employees = [
        await add_hr_employee(
            db_session,
            department=f"L4TEST-车间{unique_tag()}",
            number=f"L4T-{unique_tag()}",
            name=f"L4TEST-导出{unique_tag()}",
        )
        for _ in range(2)
    ]
    outcome = await learn_assignments.assign_course(
        db_session, course=course, employee_nos=employees, operator=Operator.system()
    )
    assert len(outcome.created) == 2

    res = await db_client.get(
        "/api/v1/safety/learn/ledger/export", params={"keyword": "L2TEST-课"}
    )
    assert res.status_code == 422
    assert "收窄" in res.json()["message"]


async def test_ledger_filter_options_over_http(
    db_client: AsyncClient, db_session: AsyncSession
) -> None:
    """筛选选项接口：部门（HR 归一名）与课程全量；已撤回任务的课程与部门不出现。"""
    course_a, _lessons_a = await _course_with_lessons(db_session, video_count=1, duration=600.0)
    dept_a = f"L4TEST-选项甲 {unique_tag()}"
    dept_b = f"L4TEST-选项乙 {unique_tag()}"
    employee_a = await add_hr_employee(
        db_session, department=dept_a, number=f"L4T-{unique_tag()}", name=f"L4TEST-选项{unique_tag()}"
    )
    employee_b = await add_hr_employee(
        db_session, department=dept_b, number=f"L4T-{unique_tag()}", name=f"L4TEST-选项{unique_tag()}"
    )
    outcome = await learn_assignments.assign_course(
        db_session, course=course_a, employee_nos=[employee_a, employee_b],
        operator=Operator.system(),
    )
    assert len(outcome.created) == 2

    res = await db_client.get("/api/v1/safety/learn/ledger/filters")
    assert res.status_code == 200, res.text
    data = res.json()["data"]
    assert dept_a in data["departments"] and dept_b in data["departments"]
    assert {"id": str(course_a.id), "title": course_a.title} in data["courses"]

    # 撤回乙的任务后：乙的部门不再出现；甲的课程仍在
    assignment_b = next(a for a in outcome.created if a.employee_no == employee_b)
    await learn_assignments.recall_assignment(
        db_session, assignment_b.id, operator=Operator.system()
    )
    await db_session.flush()
    after = (await db_client.get("/api/v1/safety/learn/ledger/filters")).json()["data"]
    assert dept_b not in after["departments"]
    assert dept_a in after["departments"]
    assert {"id": str(course_a.id), "title": course_a.title} in after["courses"]
