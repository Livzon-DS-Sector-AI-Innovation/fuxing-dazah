"""工人端 /me/assignments 分页与 /me/records 汇总桶的契约用例（指派缺陷清单第 4/5 条）。

- 分页：默认 page_size=20、上限 100、status 筛选时 total 只算该状态。
- 汇总桶（今天/本周/本月/累计）：路由里的时钟没有注入点，monkeypatch
  ``router_learn_worker.now`` 定住；学习记录直接插行（桶口径就是 study_date）。
  只写用例不改路由；边界：北京时间 0 点前后、周一边界、月初边界、跨零点继续学。
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.time import APP_TZ
from app.modules.safety import router_learn_worker
from app.modules.safety.constants import ASSIGNMENT_COMPLETED
from app.modules.safety.models import (
    LearnAssignment,
    LearnCourse,
    LearnLesson,
    LearnStudyRecord,
)
from tests.modules.safety.conftest import unique_tag

ME = "/api/v1/safety/learn/me"


def _freeze_now(monkeypatch: pytest.MonkeyPatch, moment: datetime) -> None:
    """把工人端路由里的时钟定住（路由没有 moment 入参，只能打补丁）。"""
    monkeypatch.setattr(router_learn_worker, "now", lambda: moment)


async def _plain_assignment(db: AsyncSession, *, employee_no: str) -> LearnAssignment:
    """一门课＋一个任务（没有学习记录）。"""
    course = LearnCourse(
        title=f"L2TEST-课{unique_tag()}", level_tag="company", is_required=True, status="published"
    )
    db.add(course)
    await db.flush()
    assignment = LearnAssignment(
        employee_no=employee_no,
        employee_name=f"L2TEST-{employee_no}",
        course_id=course.id,
        course_title=course.title,
        level_tag=course.level_tag,
        is_required=True,
    )
    db.add(assignment)
    await db.flush()
    return assignment


async def _assignment_with_records(
    db: AsyncSession, *, employee_no: str, records: list[tuple[date, str, int]]
) -> LearnAssignment:
    """一门课＋一个任务＋每条学习记录一节（记录接口内联任务表与小节表）。"""
    course = LearnCourse(
        title=f"L2TEST-课{unique_tag()}", level_tag="company", is_required=True, status="published"
    )
    db.add(course)
    await db.flush()
    assignment = LearnAssignment(
        employee_no=employee_no,
        employee_name=f"L2TEST-{employee_no}",
        course_id=course.id,
        course_title=course.title,
        level_tag=course.level_tag,
        is_required=True,
        status="in_progress",
    )
    db.add(assignment)
    await db.flush()
    for index, (study_date, record_type, seconds) in enumerate(records, 1):
        lesson = LearnLesson(
            course_id=course.id,
            title=f"L2TEST-节{index}",
            lesson_type=record_type,
            position=index,
        )
        db.add(lesson)
        await db.flush()
        db.add(
            LearnStudyRecord(
                employee_no=employee_no,
                assignment_id=assignment.id,
                lesson_id=lesson.id,
                lesson_version=lesson.version,
                study_date=study_date,
                record_type=record_type,
                recorded_seconds=seconds,
            )
        )
    await db.flush()
    return assignment


def _summary(payload: dict[str, Any]) -> dict[str, Any]:
    summary: dict[str, Any] = payload["data"]["summary"]
    return summary


# ── /me/assignments 分页（第 4 条）──


async def test_my_assignments_pagination_and_status_total(
    worker_client: AsyncClient, worker_user: Any, db_session: AsyncSession
) -> None:
    """默认 page_size=20；手动翻页正确；status 筛选时 total 只算该状态；超上限 422。"""
    employee_no = worker_user.employee_no
    for _ in range(3):
        await _plain_assignment(db_session, employee_no=employee_no)
    rows = list(
        (
            await db_session.execute(
                select(LearnAssignment).where(LearnAssignment.employee_no == employee_no)
            )
        ).scalars()
    )
    rows[0].status = ASSIGNMENT_COMPLETED
    rows[0].completed_at = datetime(2026, 12, 14, 9, 0, tzinfo=APP_TZ)
    await db_session.flush()

    res = await worker_client.get(f"{ME}/assignments")
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["meta"]["total"] == 3
    assert body["meta"]["page"] == 1
    assert body["meta"]["page_size"] == 20  # 默认页大小
    assert len(body["data"]) == 3

    paged = (await worker_client.get(f"{ME}/assignments?page=2&page_size=2")).json()
    assert paged["meta"]["total"] == 3  # total 不随页变
    assert len(paged["data"]) == 1

    done = (await worker_client.get(f"{ME}/assignments?status=completed")).json()
    assert done["meta"]["total"] == 1
    assert {row["status"] for row in done["data"]} == {"completed"}

    todo = (await worker_client.get(f"{ME}/assignments?status=not_started")).json()
    assert todo["meta"]["total"] == 2  # 筛选后的总数

    too_big = await worker_client.get(f"{ME}/assignments?page_size=101")
    assert too_big.status_code == 422  # page_size 上限 100


# ── /me/records 汇总桶（第 5 条）──


async def test_records_summary_day_boundary_at_midnight(
    worker_client: AsyncClient,
    worker_user: Any,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """自然日边界：0 点前 12-15 的记录算「今天」；过了北京时间 0 点不算，落本周/本月/累计。"""
    employee_no = worker_user.employee_no
    await _assignment_with_records(
        db_session,
        employee_no=employee_no,
        records=[(date(2026, 12, 15), "video", 600)],
    )

    _freeze_now(monkeypatch, datetime(2026, 12, 15, 23, 59, tzinfo=APP_TZ))
    before = _summary((await worker_client.get(f"{ME}/records")).json())
    assert before["today"]["video"] == 600
    assert before["week"]["video"] == 600
    assert before["month"]["video"] == 600
    assert before["total"]["video"] == 600

    _freeze_now(monkeypatch, datetime(2026, 12, 16, 0, 1, tzinfo=APP_TZ))
    after = _summary((await worker_client.get(f"{ME}/records")).json())
    assert after["today"]["video"] == 0  # 不再算今天
    assert after["week"]["video"] == 600  # 12-15（周二）仍在本周（周一起 12-14）
    assert after["month"]["video"] == 600
    assert after["total"]["video"] == 600


async def test_records_summary_week_boundary_monday(
    worker_client: AsyncClient,
    worker_user: Any,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """周一边界：上周日的记录不算本周；周一的算今天＋本周。"""
    employee_no = worker_user.employee_no
    await _assignment_with_records(
        db_session,
        employee_no=employee_no,
        records=[(date(2026, 12, 13), "video", 600), (date(2026, 12, 14), "video", 300)],
    )

    # 周一 09:00（12-14 是周一）：本周从 12-14 起，周日（12-13）的出局
    _freeze_now(monkeypatch, datetime(2026, 12, 14, 9, 0, tzinfo=APP_TZ))
    summary = _summary((await worker_client.get(f"{ME}/records")).json())
    assert summary["today"]["video"] == 300
    assert summary["week"]["video"] == 300  # 只算周一那条
    assert summary["month"]["video"] == 900
    assert summary["total"]["video"] == 900

    # 回到周日 09:00：12-13 当天算今天，且属于上周（12-07 起）
    _freeze_now(monkeypatch, datetime(2026, 12, 13, 9, 0, tzinfo=APP_TZ))
    sunday = _summary((await worker_client.get(f"{ME}/records")).json())
    assert sunday["today"]["video"] == 600
    # 12-14 的记录比钟面晚（测试造数里才会出现未来日期）：按日期比较仍落「本周」桶
    assert sunday["week"]["video"] == 900


async def test_records_summary_month_boundary(
    worker_client: AsyncClient,
    worker_user: Any,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """月初边界：上月最后一天（11-30）不算本月，但跨月的那一周仍算本周。"""
    employee_no = worker_user.employee_no
    await _assignment_with_records(
        db_session,
        employee_no=employee_no,
        records=[(date(2026, 11, 30), "video", 240), (date(2026, 12, 1), "doc", 360)],
    )

    _freeze_now(monkeypatch, datetime(2026, 12, 1, 9, 0, tzinfo=APP_TZ))
    summary = _summary((await worker_client.get(f"{ME}/records")).json())
    assert summary["today"]["video"] == 0
    assert summary["today"]["doc"] == 360
    assert summary["week"]["video"] == 240  # 本周从周一 11-30 起：上月 30 日在本周、不在本月
    assert summary["week"]["doc"] == 360
    assert summary["month"]["video"] == 0  # 不算本月
    assert summary["month"]["doc"] == 360
    assert summary["total"]["video"] == 240
    assert summary["total"]["doc"] == 360


async def test_records_summary_across_midnight(
    worker_client: AsyncClient,
    worker_user: Any,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """跨零点继续学：昨天的进累计/本周，今天的进今天；两类小节分开计。"""
    employee_no = worker_user.employee_no
    await _assignment_with_records(
        db_session,
        employee_no=employee_no,
        records=[
            (date(2026, 12, 15), "video", 600),
            (date(2026, 12, 16), "doc", 120),
        ],
    )

    _freeze_now(monkeypatch, datetime(2026, 12, 16, 8, 0, tzinfo=APP_TZ))
    payload = (await worker_client.get(f"{ME}/records")).json()
    summary = payload["data"]["summary"]
    assert summary["today"]["video"] == 0
    assert summary["today"]["doc"] == 120
    assert summary["week"]["video"] == 600 and summary["week"]["doc"] == 120
    assert summary["month"] == summary["week"]  # 同一自然月
    assert summary["total"]["video"] + summary["total"]["doc"] == 720
    assert payload["data"]["challenge_stats"] == {
        "issued": 0,
        "passed": 0,
        "timeout": 0,
        "all_responded": False,
    }
    # 明细两行都在（按日倒序：今天的在前）
    items = payload["data"]["items"]
    assert len(items) == 2
    assert items[0]["date"] == "2026-12-16"


async def test_records_summary_keeps_recalled_and_completed(
    worker_client: AsyncClient,
    worker_user: Any,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """已完成/已撤回任务的学习记录仍在工人端「学习记录」里（Q7 甲：只在此处可见）。"""
    employee_no = worker_user.employee_no
    assignment = await _assignment_with_records(
        db_session,
        employee_no=employee_no,
        records=[(date(2026, 12, 15), "video", 600)],
    )

    _freeze_now(monkeypatch, datetime(2026, 12, 15, 20, 0, tzinfo=APP_TZ))
    payload = (await worker_client.get(f"{ME}/records")).json()
    assert _summary(payload)["total"]["video"] == 600

    assignment.status = ASSIGNMENT_COMPLETED
    await db_session.flush()
    payload = (await worker_client.get(f"{ME}/records")).json()
    assert _summary(payload)["total"]["video"] == 600  # 已完成也照算

    assignment.status = "recalled"
    await db_session.flush()
    payload = (await worker_client.get(f"{ME}/records")).json()
    assert _summary(payload)["total"]["video"] == 600  # 撤回任务的学习记录工人端仍可见
