"""档案更正：带原因、字段白名单、自动重解析飞书账号、逐字段留痕、异常标记随之更新。

「入档即固定」的出口：任何修改都必须留下原值、新值、操作人、时间、原因。
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterator
from datetime import date
from typing import Any

from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.safety.models import ArchiveChangeLog
from tests.modules.safety.conftest import (
    ArchiveFactory,
    add_hr_employee,
    add_identity_user,
    unique_tag,
)

LONG_TENURED = date(2018, 3, 1)


def _url(archive_id: uuid.UUID | str) -> str:
    return f"/api/v1/safety/archives/{archive_id}/corrections"


async def _logs(
    db_session: AsyncSession, archive_id: uuid.UUID
) -> list[ArchiveChangeLog]:
    stmt = (
        select(ArchiveChangeLog)
        .where(ArchiveChangeLog.archive_id == archive_id)
        .order_by(ArchiveChangeLog.changed_at, ArchiveChangeLog.created_at)
    )
    return list((await db_session.execute(stmt)).scalars().all())


def _fields(logs: list[ArchiveChangeLog]) -> list[tuple[str, str | None, str | None]]:
    return [(row.field_name, row.old_value, row.new_value) for row in logs]


def _issue_codes(data: dict[str, Any]) -> set[str]:
    return {str(issue["code"]) for issue in data.get("issues") or []}


async def _trainer_with_account(
    db_session: AsyncSession, tag: str, dept: str
) -> tuple[str, str]:
    """造一位在 HR 有工号、在身份库有账号的培训师，返回 (工号, 飞书 user_id)。"""
    number = f"M1T-{tag}-OFF"
    await add_hr_employee(
        db_session,
        department=dept,
        position="安全员",
        number=number,
        name="M1TEST-安全员",
        hire_date=LONG_TENURED,
    )
    user_id = await add_identity_user(
        db_session,
        name="M1TEST-安全员",
        employee_no=number,
        department=dept,
        feishu_user_id=f"m1u-{tag}-off",
    )
    return number, user_id


# ── 更正培训师：自动重解析账号，两个字段都留痕 ──


async def test_correcting_trainer_name_resolves_account_and_logs_both_fields(
    db_client: AsyncClient,
    db_session: AsyncSession,
    archive_factory: ArchiveFactory,
) -> None:
    tag = unique_tag()
    dept = f"M1TEST-{tag}-部门"
    archive = await archive_factory(
        tag=tag,
        suffix="A",
        issues=[{"code": "DEPT_OFFICER_MISSING", "message": "部门未配置分管安全员，待补正", "field": "department_trainer_name"}],
    )
    _number, user_id = await _trainer_with_account(db_session, tag, dept)

    res = await db_client.post(
        _url(archive.id),
        json={
            "reason": "部门补配了安全员",
            "fields": {"department_trainer_name": "M1TEST-安全员"},
        },
    )

    assert res.status_code == 200, res.text
    data = res.json()["data"]
    assert data["department_trainer_name"] == "M1TEST-安全员"
    assert data["department_trainer_feishu_user_id"] == user_id
    assert "DEPT_OFFICER_MISSING" not in _issue_codes(data)
    assert "DEPT_OFFICER_FEISHU_UNRESOLVED" not in _issue_codes(data)

    logs = _fields(await _logs(db_session, archive.id))
    assert logs[0:2] == [
        ("department_trainer_name", None, "M1TEST-安全员"),
        ("department_trainer_feishu_user_id", None, user_id),
    ]
    issues_logs = [row for row in logs if row[0] == "issues"]
    assert len(issues_logs) == 1
    assert json.loads(issues_logs[0][2] or "[]") == []  # 待补正标记已清除
    for row in await _logs(db_session, archive.id):
        assert row.reason == "部门补配了安全员"
        assert row.operator_name == "safety测试用户"


async def test_unresolved_trainer_keeps_name_but_flags_it(
    db_client: AsyncClient, archive_factory: ArchiveFactory
) -> None:
    tag = unique_tag()
    archive = await archive_factory(tag=tag, suffix="A")

    res = await db_client.post(
        _url(archive.id),
        json={"reason": "先填上人", "fields": {"company_trainer_name": "许垚鹏"}},
    )

    data = res.json()["data"]
    assert data["company_trainer_name"] == "许垚鹏"
    assert data["company_trainer_feishu_user_id"] is None
    assert "COMPANY_TRAINER_FEISHU_UNRESOLVED" in _issue_codes(data)


async def test_clearing_employee_account_adds_unresolved_issue(
    db_client: AsyncClient, db_session: AsyncSession, archive_factory: ArchiveFactory
) -> None:
    tag = unique_tag()
    archive = await archive_factory(
        tag=tag, suffix="A", extra={"feishu_user_id": f"m1u-{tag}-old"}
    )

    res = await db_client.post(
        _url(archive.id),
        json={"reason": "账号注销", "fields": {"feishu_user_id": None}},
    )

    assert res.status_code == 200, res.text
    data = res.json()["data"]
    assert data["feishu_user_id"] is None
    assert "EMPLOYEE_FEISHU_UNRESOLVED" in _issue_codes(data)
    assert _fields(await _logs(db_session, archive.id))[0] == (
        "feishu_user_id",
        f"m1u-{tag}-old",
        None,
    )


async def test_correction_with_same_value_logs_nothing(
    db_client: AsyncClient, db_session: AsyncSession, archive_factory: ArchiveFactory
) -> None:
    tag = unique_tag()
    archive = await archive_factory(
        tag=tag,
        suffix="A",
        extra={"department_manager_name": "M1TEST-经理", "department_manager_feishu_user_id": "mgr-uid"},
    )

    res = await db_client.post(
        _url(archive.id),
        json={"reason": "重复提交", "fields": {"department_manager_name": "M1TEST-经理"}},
    )

    assert res.status_code == 200
    assert res.json()["data"]["department_manager_feishu_user_id"] == "mgr-uid"
    assert await _logs(db_session, archive.id) == []


# ── 校验与鉴权 ──


async def test_correction_needs_a_reason(
    db_client: AsyncClient, archive_factory: ArchiveFactory
) -> None:
    archive = await archive_factory(tag=unique_tag(), suffix="A")

    res = await db_client.post(
        _url(archive.id), json={"reason": "  ", "fields": {"company_trainer_name": "许垚鹏"}}
    )

    assert res.status_code == 422


async def test_fields_outside_the_allow_list_are_rejected(
    db_client: AsyncClient, archive_factory: ArchiveFactory
) -> None:
    archive = await archive_factory(tag=unique_tag(), suffix="A")

    res = await db_client.post(
        _url(archive.id), json={"reason": "试着改姓名", "fields": {"name": "别人"}}
    )

    assert res.status_code == 422
    assert "name" in res.json()["detail"]


async def test_correction_of_unknown_archive_is_404(db_client: AsyncClient) -> None:
    res = await db_client.post(
        _url(uuid.uuid4()), json={"reason": "x", "fields": {"feishu_user_id": None}}
    )

    assert res.status_code == 404


async def test_correction_requires_manage_permission(
    db_client: AsyncClient, read_only_permissions: Iterator[None]
) -> None:
    res = await db_client.post(
        _url("00000000-0000-0000-0000-000000000000"),
        json={"reason": "x", "fields": {"feishu_user_id": None}},
    )

    assert res.status_code == 403
