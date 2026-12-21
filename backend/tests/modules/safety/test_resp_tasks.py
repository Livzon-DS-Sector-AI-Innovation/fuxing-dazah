"""发起签署任务（R1-T02）：清单生成、快照、编号、范围过滤、防重的对外行为。"""

from __future__ import annotations

import uuid

from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.safety.constants import (
    RESP_STATUS_CAPTURED,
    RESP_STATUS_ROW_PENDING,
    RESP_STATUS_VOIDED,
    RESP_TEMPLATE_RETIRED,
)
from app.modules.safety.models import RespSignature, RespTask, RespTemplate
from app.modules.safety.service import resp_templates
from app.platform.identity.models import User
from tests.modules.safety.conftest import (
    add_hr_employee,
    add_identity_user,
    unique_tag,
)

YEAR = 2027


async def _make_employee_with_account(
    db_session: AsyncSession, *, department: str, tag: str | None = None
) -> tuple[str, str]:
    """造一名带飞书账号的在职员工，返回（工号, 飞书 user_id）。"""
    tag = tag or unique_tag()
    number = await add_hr_employee(
        db_session, department=department, number=f"R1T-{tag}", name=f"R1TEST-员工{tag}"
    )
    feishu_user_id = await add_identity_user(
        db_session,
        name=f"R1TEST-员工{tag}",
        employee_no=number,
        department=department,
    )
    return number, feishu_user_id


async def _make_template(db_session: AsyncSession, *, operator_id: uuid.UUID) -> RespTemplate:
    return await resp_templates.upload_template(
        db_session,
        name=f"R1TEST-模板{unique_tag()}",
        data=b"%PDF-1.4\n% template\n%%EOF\n",
        operator_id=operator_id,
    )


async def _operator(db_session: AsyncSession) -> uuid.UUID:
    """造一个真实用户行当操作人（created_by 有外键，随机 UUID 会撞约束）。"""
    user = User(id=uuid.uuid4(), name=f"R1TEST-管理员{unique_tag()}")
    db_session.add(user)
    await db_session.flush()
    return user.id


def _post_tasks(client: AsyncClient, **overrides) -> AsyncClient:
    template_id = overrides.pop("template_id")
    payload = {
        "title": f"{YEAR} 年度安全生产责任书签订",
        "year": YEAR,
        "template_id": str(template_id),
        "scope_kind": "all",
        "departments": [],
        **overrides,
    }
    return client.post("/api/v1/safety/resp/tasks", json=payload)


async def test_initiate_requires_manage_permission(
    db_client: AsyncClient, db_session: AsyncSession, no_safety_permissions
):
    """无 `safety:resp:manage` 时发起 403。"""
    template = await _make_template(db_session, operator_id=await _operator(db_session))
    res = await _post_tasks(db_client, template_id=template.id)
    assert res.status_code == 403


async def test_initiate_builds_records_skips_unresolved(
    db_client: AsyncClient, db_session: AsyncSession
):
    template = await _make_template(db_session, operator_id=await _operator(db_session))
    dept = f"R1TEST-车间{unique_tag()}"
    number_a, feishu_a = await _make_employee_with_account(db_session, department=dept)
    number_b, feishu_b = await _make_employee_with_account(db_session, department=dept)
    # 没有飞书账号的人：发起不失败，但跳过并计数
    await add_hr_employee(
        db_session, department=dept, number=f"R1T-{unique_tag()}", name=f"R1TEST-无账号{unique_tag()}"
    )

    res = await _post_tasks(
        db_client,
        template_id=template.id,
        scope_kind="departments",
        departments=[dept],
    )
    assert res.status_code == 200
    body = res.json()["data"]
    assert body["task"]["total_count"] == 2
    assert body["created_count"] == 2
    assert body["skipped_unresolved"] == 1

    records = (
        await db_session.execute(
            select(RespSignature)
            .where(RespSignature.task_id == uuid.UUID(body["task"]["id"]))
            .order_by(RespSignature.resp_no)
        )
    ).scalars().all()
    assert len(records) == 2
    assert [r.resp_no for r in records] == [
        f"RZS-{YEAR}-000001",
        f"RZS-{YEAR}-000002",
    ]
    assert {r.feishu_user_id for r in records} == {feishu_a, feishu_b}
    first = records[0]
    assert first.status == RESP_STATUS_ROW_PENDING
    assert first.employee_no in {number_a, number_b}
    # 模板快照在任务上；签署记录带附件哈希（＝模板哈希），供取证换件比对
    task = await db_session.get(RespTask, uuid.UUID(body["task"]["id"]))
    assert task is not None
    assert task.template_sha256 == template.sha256
    assert task.template_version == template.version
    assert first.attachment_sha256 == template.sha256


async def test_duplicate_annual_task_conflicts_unless_forced(
    db_client: AsyncClient, db_session: AsyncSession
):
    template = await _make_template(db_session, operator_id=await _operator(db_session))
    first = await _post_tasks(db_client, template_id=template.id)
    assert first.status_code == 200
    second = await _post_tasks(db_client, template_id=template.id)
    assert second.status_code == 409
    forced = await _post_tasks(db_client, template_id=template.id, force=True)
    assert forced.status_code == 200


async def test_department_scope_filters_employees(
    db_client: AsyncClient, db_session: AsyncSession
):
    template = await _make_template(db_session, operator_id=await _operator(db_session))
    dept_a = f"R1TEST-车间甲{unique_tag()}"
    dept_b = f"R1TEST-车间乙{unique_tag()}"
    await _make_employee_with_account(db_session, department=dept_a)
    await _make_employee_with_account(db_session, department=dept_a)
    await _make_employee_with_account(db_session, department=dept_b)

    res = await _post_tasks(
        db_client,
        template_id=template.id,
        scope_kind="departments",
        departments=[dept_a],
    )
    assert res.status_code == 200
    assert res.json()["data"]["task"]["total_count"] == 2


async def test_template_must_be_active(db_client: AsyncClient, db_session: AsyncSession):
    template = await _make_template(db_session, operator_id=await _operator(db_session))
    template.status = RESP_TEMPLATE_RETIRED
    await db_session.flush()
    res = await _post_tasks(db_client, template_id=template.id)
    assert res.status_code == 400


async def test_list_and_detail(db_client: AsyncClient, db_session: AsyncSession):
    template = await _make_template(db_session, operator_id=await _operator(db_session))
    dept = f"R1TEST-车间{unique_tag()}"
    await _make_employee_with_account(db_session, department=dept)
    res = await _post_tasks(
        db_client,
        template_id=template.id,
        scope_kind="departments",
        departments=[dept],
    )
    assert res.status_code == 200

    res = await db_client.get("/api/v1/safety/resp/tasks")
    assert res.status_code == 200
    tasks = res.json()["data"]
    assert len(tasks) == 1
    assert tasks[0]["year"] == YEAR
    assert tasks[0]["total_count"] == 1

    task_id = tasks[0]["id"]
    res = await db_client.get(f"/api/v1/safety/resp/tasks/{task_id}")
    assert res.status_code == 200
    detail = res.json()["data"]
    assert detail["task"]["id"] == task_id
    assert len(detail["records"]) == 1
    assert detail["records"][0]["status"] == RESP_STATUS_ROW_PENDING


async def test_missing_template_400(db_client: AsyncClient, db_session: AsyncSession):
    res = await _post_tasks(db_client, template_id=uuid.uuid4())
    assert res.status_code == 404


async def test_force_closes_previous_and_voids_unsigned(
    db_client: AsyncClient, db_session: AsyncSession
):
    """force 重建＝旧任务关闭＋未签记录作废，不再给同一批人挂两条活记录。"""
    template = await _make_template(db_session, operator_id=await _operator(db_session))
    dept = f"R1TEST-车间{unique_tag()}"
    await _make_employee_with_account(db_session, department=dept)
    first = await _post_tasks(
        db_client, template_id=template.id, scope_kind="departments", departments=[dept]
    )
    assert first.status_code == 200
    first_task_id = first.json()["data"]["task"]["id"]

    second = await _post_tasks(
        db_client, template_id=template.id, scope_kind="departments", departments=[dept], force=True
    )
    assert second.status_code == 200
    second_task_id = second.json()["data"]["task"]["id"]

    old_task = await db_session.get(RespTask, uuid.UUID(first_task_id))
    assert old_task is not None
    assert old_task.status == "closed"
    old_records = (
        await db_session.execute(
            select(RespSignature).where(RespSignature.task_id == old_task.id)
        )
    ).scalars().all()
    assert old_records
    assert all(r.status == RESP_STATUS_VOIDED for r in old_records)
    assert all(r.error == "任务关闭作废" for r in old_records)

    new_records = (
        await db_session.execute(
            select(RespSignature).where(RespSignature.task_id == uuid.UUID(second_task_id))
        )
    ).scalars().all()
    assert new_records
    assert all(r.status == RESP_STATUS_ROW_PENDING for r in new_records)


async def test_close_task_voids_unsigned_keeps_captured(
    db_client: AsyncClient, db_session: AsyncSession
):
    template = await _make_template(db_session, operator_id=await _operator(db_session))
    dept = f"R1TEST-车间{unique_tag()}"
    await _make_employee_with_account(db_session, department=dept)
    await _make_employee_with_account(db_session, department=dept)
    created = await _post_tasks(
        db_client, template_id=template.id, scope_kind="departments", departments=[dept]
    )
    task_id = created.json()["data"]["task"]["id"]
    records = (
        await db_session.execute(
            select(RespSignature)
            .where(RespSignature.task_id == uuid.UUID(task_id))
            .order_by(RespSignature.resp_no)
        )
    ).scalars().all()
    assert len(records) >= 2
    records[0].status = RESP_STATUS_CAPTURED  # 一条已签字的，另一条保持未签
    await db_session.flush()

    res = await db_client.post(f"/api/v1/safety/resp/tasks/{task_id}/close")
    assert res.status_code == 200
    assert res.json()["data"]["status"] == "closed"

    after = (
        await db_session.execute(
            select(RespSignature).where(RespSignature.task_id == uuid.UUID(task_id))
        )
    ).scalars().all()
    assert {r.status for r in after} == {RESP_STATUS_CAPTURED, RESP_STATUS_VOIDED}

    res = await db_client.post(f"/api/v1/safety/resp/tasks/{task_id}/close")
    assert res.status_code == 200  # 幂等


async def test_void_signature_rejects_signed(db_client: AsyncClient, db_session: AsyncSession):
    template = await _make_template(db_session, operator_id=await _operator(db_session))
    dept = f"R1TEST-车间{unique_tag()}"
    await _make_employee_with_account(db_session, department=dept)
    await _make_employee_with_account(db_session, department=dept)
    created = await _post_tasks(
        db_client, template_id=template.id, scope_kind="departments", departments=[dept]
    )
    task_id = created.json()["data"]["task"]["id"]
    records = (
        await db_session.execute(
            select(RespSignature)
            .where(RespSignature.task_id == uuid.UUID(task_id))
            .order_by(RespSignature.resp_no)
        )
    ).scalars().all()
    assert len(records) >= 2
    pending, signed = records[0], records[-1]
    signed.status = RESP_STATUS_CAPTURED
    await db_session.flush()

    res = await db_client.post(f"/api/v1/safety/resp/signatures/{pending.id}/void")
    assert res.status_code == 200
    assert res.json()["data"]["status"] == RESP_STATUS_VOIDED

    res = await db_client.post(f"/api/v1/safety/resp/signatures/{signed.id}/void")
    assert res.status_code == 400

    res = await db_client.post(f"/api/v1/safety/resp/signatures/{uuid.uuid4()}/void")
    assert res.status_code == 404
