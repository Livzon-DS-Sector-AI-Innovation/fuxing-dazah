"""档案列表与详情接口：分页、筛选、响应契约、鉴权。

请求与测试数据共用同一个回滚事务（db_client）；列表断言都带本次专属的部门筛选，
不受库里其它档案影响。
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import date

from httpx import AsyncClient

from tests.modules.safety.conftest import ArchiveFactory, unique_tag


def _dept(tag: str) -> str:
    return f"M1TEST-{tag}-部门"


async def test_list_returns_paginated_envelope_newest_hire_first(
    db_client: AsyncClient, archive_factory: ArchiveFactory
) -> None:
    tag = unique_tag()
    older = await archive_factory(tag=tag, suffix="A", hire_date=date(2026, 12, 1))
    newer = await archive_factory(tag=tag, suffix="B", hire_date=date(2026, 12, 20))
    middle = await archive_factory(tag=tag, suffix="C", hire_date=date(2026, 12, 10))

    first_page = await db_client.get(
        "/api/v1/safety/archives",
        params={"department": _dept(tag), "page": 1, "page_size": 2},
    )
    second_page = await db_client.get(
        "/api/v1/safety/archives",
        params={"department": _dept(tag), "page": 2, "page_size": 2},
    )

    assert first_page.status_code == 200, first_page.text
    body = first_page.json()
    assert body["meta"] == {"page": 1, "page_size": 2, "total": 3}
    # 入职日期倒序：最新入职的排最前
    assert [row["employee_number"] for row in body["data"]] == [
        newer.employee_number,
        middle.employee_number,
    ]
    assert [row["employee_number"] for row in second_page.json()["data"]] == [
        older.employee_number
    ]

    first = body["data"][0]
    assert first["archive_no"] == f"2026-{newer.employee_number}"
    assert first["overall_status"] == "待启动"
    assert first["current_level"] == "company"
    assert first["department"] == _dept(tag)
    assert first["hire_date"] == "2026-12-20"
    assert first["issues"] is None


async def test_list_filters_by_status_level_and_keyword(
    db_client: AsyncClient, archive_factory: ArchiveFactory
) -> None:
    tag = unique_tag()
    in_progress = await archive_factory(
        tag=tag, suffix="A", name="张三丰", status="引导中", level="department"
    )
    pending = await archive_factory(tag=tag, suffix="B", name="李四方")
    base = "/api/v1/safety/archives"

    by_status = await db_client.get(base, params={"department": _dept(tag), "status": "引导中"})
    assert [r["employee_number"] for r in by_status.json()["data"]] == [in_progress.employee_number]

    by_level = await db_client.get(base, params={"department": _dept(tag), "level": "company"})
    assert [r["employee_number"] for r in by_level.json()["data"]] == [pending.employee_number]

    by_name = await db_client.get(base, params={"department": _dept(tag), "keyword": "三丰"})
    assert [r["employee_number"] for r in by_name.json()["data"]] == [in_progress.employee_number]

    by_number = await db_client.get(base, params={"department": _dept(tag), "keyword": pending.employee_number})
    assert [r["employee_number"] for r in by_number.json()["data"]] == [pending.employee_number]

    by_archive_no = await db_client.get(base, params={"department": _dept(tag), "keyword": in_progress.archive_no})
    assert [r["employee_number"] for r in by_archive_no.json()["data"]] == [in_progress.employee_number]


async def test_keyword_treats_wildcards_as_literal(
    db_client: AsyncClient, archive_factory: ArchiveFactory
) -> None:
    tag = unique_tag()
    await archive_factory(tag=tag, suffix="A")

    res = await db_client.get(
        "/api/v1/safety/archives",
        params={"department": _dept(tag), "keyword": "%"},
    )

    assert res.status_code == 200
    assert res.json()["meta"]["total"] == 0


async def test_detail_returns_levels_candidates_issues_and_change_logs(
    db_client: AsyncClient, archive_factory: ArchiveFactory
) -> None:
    tag = unique_tag()
    archive = await archive_factory(
        tag=tag,
        suffix="A",
        issues=[{"code": "DEPT_OFFICER_MISSING", "message": "部门未配置分管安全员，待补正", "field": "department_trainer_name"}],
    )

    res = await db_client.get(f"/api/v1/safety/archives/{archive.id}")

    assert res.status_code == 200, res.text
    data = res.json()["data"]
    assert data["id"] == str(archive.id)
    assert data["employee_number"] == archive.employee_number
    assert data["issues"] == archive.issues
    assert data["change_logs"] == []
    assert data["transit_synced_at"] is None and data["transit_sync_error"] is None

    levels = data["levels"]
    assert [lv["level_code"] for lv in levels] == ["company", "department", "team"]
    assert [lv["required_hours"] for lv in levels] == [8, 16, 48]
    assert levels[0]["training_content_snapshot"] == [{"item_no": 1, "text": "条目"}]
    assert levels[0]["training_content_version"] == "2026-12-03"
    # 考试成绩不进级次行：详情的 exam_sessions 里（M3 起）
    assert "exam_score" not in levels[0]
    assert levels[2]["trainer_candidates"] == [
        {"employee_number": "L1", "name": "M1TEST-班长", "position": "萃取班长", "source_rule": "同工序班长"}
    ]
    assert levels[0]["trainer_candidates"] is None


async def test_detail_of_unknown_archive_is_404(db_client: AsyncClient) -> None:
    res = await db_client.get(f"/api/v1/safety/archives/{uuid.uuid4()}")

    assert res.status_code == 404
    assert "不存在" in res.json()["message"]


async def test_archive_endpoints_require_read_permission(
    db_client: AsyncClient,
    archive_factory: ArchiveFactory,
    no_safety_permissions: Iterator[None],
) -> None:
    archive = await archive_factory(tag=unique_tag(), suffix="A")

    listing = await db_client.get("/api/v1/safety/archives")
    detail = await db_client.get(f"/api/v1/safety/archives/{archive.id}")

    assert listing.status_code == 403
    assert detail.status_code == 403


async def test_list_rejects_out_of_range_pagination(db_client: AsyncClient) -> None:
    assert (await db_client.get("/api/v1/safety/archives", params={"page": 0})).status_code == 422
    assert (await db_client.get("/api/v1/safety/archives", params={"page_size": 201})).status_code == 422

