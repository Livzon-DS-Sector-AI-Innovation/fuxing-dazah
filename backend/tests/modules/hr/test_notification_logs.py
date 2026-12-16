"""邮件通知记录（offer / 离职证明发送日志）的查看与删除。

列表：服务端不做类型/关键字筛选（前端拿到全量分页后自行过滤），因此覆盖记录可见性
（成功与失败行）、分页（窗口与越界页）、数据范围（offer 行无员工归属对受限用户隐藏，
离职证明行按员工部门收敛）。
删除：通知记录页的行内删除、勾选批量删除，以及删除的权限、数据范围和审计留痕。
"""

import uuid
from datetime import date
from typing import Any
from unittest.mock import patch

import pytest
from fastapi import HTTPException
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.main import app
from app.modules.hr.api.notification_logs import (
    batch_delete_notification_logs,
    delete_notification_log,
)
from app.modules.hr.deps import HrAccessContext, get_hr_scope
from app.modules.hr.models import EmailLog, Employee
from app.modules.hr.repository import EmailLogRepository
from app.modules.hr.schemas import NotificationLogBatchDelete
from app.platform.audit.models import AuditLog
from app.platform.identity.models import User
from tests.modules.hr.conftest import _rand
from tests.modules.hr.support import use_scope

LIST_URL = "/api/v1/hr/notification-logs"
BATCH_DELETE_URL = "/api/v1/hr/notification-logs/batch-delete"


def _log(**kw: Any) -> EmailLog:
    """造一条通知记录：不传的列取默认值（录用通知、发送成功）。"""
    values = dict(
        email_type=kw.pop("email_type", "offer"),
        employee_name=kw.pop("employee_name", _rand("通知收件人")),
        recipient=kw.pop("recipient", "someone@example.com"),
        subject=kw.pop("subject", "通知邮件"),
        status=kw.pop("status", "sent"),
    )
    values.update(kw)
    return EmailLog(**values)


async def _seed(db: AsyncSession, *logs: EmailLog) -> None:
    db.add_all(logs)
    await db.flush()


async def _listed_names(client: AsyncClient) -> list[str | None]:
    """通知记录列表当前显示的员工名（取前 100 条）。"""
    res = await client.get(LIST_URL, params={"page_size": 100})
    assert res.status_code == 200, res.text
    return [r["employee_name"] for r in res.json()["data"]]


# ─── 列表 ───


async def test_success_and_failure_rows_visible_with_error_message(
    db_session: AsyncSession, client: AsyncClient,
) -> None:
    """成功行与失败行都在台账里；失败行必须带出错误原因，成功行无错误信息。"""
    marker = _rand("通知标记")
    db_session.add_all([
        _log(email_type="offer", employee_name=f"{marker}录用", recipient="offer@example.com",
             subject="入职 Offer"),
        _log(email_type="departure_cert", employee_name=f"{marker}离职",
             recipient="left@example.com", status="failed",
             error_message="收件地址不存在"),
    ])
    await db_session.flush()

    rows = (await client.get(LIST_URL, params={"page_size": 100})).json()["data"]
    by_name = {r["employee_name"]: r for r in rows if r["employee_name"].startswith(marker)}

    sent = by_name[f"{marker}录用"]
    assert sent["email_type"] == "offer" and sent["status"] == "sent"
    assert sent["error_message"] is None
    assert sent["recipient"] == "offer@example.com"

    failed = by_name[f"{marker}离职"]
    assert failed["email_type"] == "departure_cert" and failed["status"] == "failed"
    assert failed["error_message"] == "收件地址不存在"


async def test_pagination_window_and_out_of_range_page(
    db_session: AsyncSession, client: AsyncClient,
) -> None:
    """分页：page_size 生效、meta 回显参数且 total 覆盖新插行；越界页返回空列表而非报错。"""
    marker = _rand("分页标记")
    db_session.add_all([
        _log(employee_name=f"{marker}一"),
        _log(employee_name=f"{marker}二"),
        _log(employee_name=f"{marker}三"),
    ])
    await db_session.flush()

    res = await client.get(LIST_URL, params={"page": 1, "page_size": 2})
    body = res.json()
    assert len(body["data"]) == 2  # 窗口大小生效
    assert body["meta"] == {"page": 1, "page_size": 2, "total": body["meta"]["total"]}
    assert body["meta"]["total"] >= 3

    # 三条新插行都能通过翻页取到（共享库还有其他记录，逐页收集）
    names: list[str] = []
    page = 1
    while True:
        body = (await client.get(
            LIST_URL, params={"page": page, "page_size": 20},
        )).json()
        if not body["data"]:
            break
        names.extend(r["employee_name"] for r in body["data"])
        page += 1
        assert page < 500  # 防死循环
    for suffix in ("一", "二", "三"):
        assert f"{marker}{suffix}" in names

    # 越界页：空数据、200、total 仍在
    far = await client.get(
        LIST_URL, params={"page": 99999, "page_size": 20},
    )
    assert far.status_code == 200
    assert far.json()["data"] == []
    assert far.json()["meta"]["total"] >= 3


async def test_scope_hides_ownerless_offer_rows_and_filters_departure_rows(
    db_session: AsyncSession, client: AsyncClient, test_user: User,
) -> None:
    """数据范围：offer 行无员工归属 → 受限用户不可见（离职证明才归部门管）；
    离职证明行按员工体现部门收敛，授权部门可见、其他部门不可见。"""
    dept_a, dept_b = _rand("通知授权部"), _rand("通知他部")
    mine = Employee(
        employee_number=_rand("NTF"), name=f"通知员工{_rand()}",
        department=dept_a, position="操作工", status="在职", hire_date=date.today(),
    )
    others = Employee(
        employee_number=_rand("NTF"), name=f"通知员工{_rand()}",
        department=dept_b, position="操作工", status="在职", hire_date=date.today(),
    )
    db_session.add_all([mine, others])
    await db_session.flush()  # 先落员工行拿到 ID，才能挂到邮件日志的 employee_id 上
    marker = _rand("范围通知")
    db_session.add_all([
        # offer：无员工归属
        _log(email_type="offer", employee_name=f"{marker}offer行"),
        # 离职证明：归属授权部门员工
        _log(email_type="departure_cert", employee_id=mine.id,
             employee_name=mine.name, subject="离职证明"),
        # 离职证明：归属其他部门员工
        _log(email_type="departure_cert", employee_id=others.id,
             employee_name=others.name, subject="离职证明"),
    ])
    await db_session.flush()

    use_scope(app, test_user, departments=frozenset({dept_a}))
    rows = (await client.get(LIST_URL, params={"page_size": 100})).json()["data"]
    names = {r["employee_name"] for r in rows}
    assert f"{marker}offer行" not in names      # 无归属行对受限用户隐藏
    assert mine.name in names                   # 授权部门的离职证明可见
    assert others.name not in names             # 其他部门不可见

    # 全量范围用户：offer 行照常可见（通知记录页是 HR 自己的工具）
    async def _full_scope() -> HrAccessContext:
        return HrAccessContext(
            user=test_user, data_scope="all", department=None,
            employee_number=test_user.employee_no,
        )

    app.dependency_overrides[get_hr_scope] = _full_scope
    rows_all = (await client.get(LIST_URL, params={"page_size": 100})).json()["data"]
    assert f"{marker}offer行" in {r["employee_name"] for r in rows_all}


# ─── 行内删除 ───


def _sent_log(
    employee_name: str,
    *,
    email_type: str = "offer",
    employee_id: uuid.UUID | None = None,
    recipient: str = "someone@example.com",
    subject: str = "录用通知",
) -> EmailLog:
    """造一条发成功的通知记录，默认是录用通知。"""
    return EmailLog(
        email_type=email_type, employee_id=employee_id, employee_name=employee_name,
        recipient=recipient, subject=subject, status="sent",
    )


async def test_delete_one_hides_only_that_log(db_session: AsyncSession, client: AsyncClient) -> None:
    """行内删除只动这一条：它不再出现在列表、其余记录照常显示；行本身还留在表里（软删除）。"""
    keep, gone = _sent_log("保留的记录"), _sent_log("要删的记录")
    await _seed(db_session, keep, gone)

    res = await client.delete(f"{LIST_URL}/{gone.id}")
    assert res.status_code == 200, res.text

    names = await _listed_names(client)
    assert "保留的记录" in names
    assert "要删的记录" not in names

    flags = (await db_session.execute(
        select(EmailLog.is_deleted).where(EmailLog.id.in_([keep.id, gone.id]))
    )).scalars().all()
    assert sorted(flags) == [False, True]


async def test_deleting_missing_log_returns_404(db_session: AsyncSession, client: AsyncClient) -> None:
    """删不存在的、或已经删过的记录返回 404，不会误报成功。"""
    missing = await client.delete(f"{LIST_URL}/{uuid.uuid4()}")
    assert missing.status_code == 404

    log = _sent_log("只能删一次")
    await _seed(db_session, log)
    assert (await client.delete(f"{LIST_URL}/{log.id}")).status_code == 200
    assert (await client.delete(f"{LIST_URL}/{log.id}")).status_code == 404


# ─── 勾选批量删除 ───


async def test_batch_delete_skips_ids_already_gone(db_session: AsyncSession, client: AsyncClient) -> None:
    """勾选批量删除：已被删掉的、不存在的 id 被跳过，按实际删掉的条数回报。"""
    a, b, keep = _sent_log("批量甲"), _sent_log("批量乙"), _sent_log("批量丙")
    await _seed(db_session, a, b, keep)
    ids = [str(a.id), str(b.id), str(uuid.uuid4())]

    res = await client.post(BATCH_DELETE_URL, json={"ids": ids})
    assert res.status_code == 200, res.text
    assert res.json()["data"] == {"deleted": 2}
    assert "已删除 2 条" in res.json()["message"]
    names = await _listed_names(client)
    assert "批量甲" not in names and "批量乙" not in names
    assert "批量丙" in names

    # 页面上还勾着这几条时再点一次：不报错，提示无需重复操作
    again = await client.post(BATCH_DELETE_URL, json={"ids": ids})
    assert again.status_code == 200, again.text
    assert again.json()["data"] == {"deleted": 0}
    assert "已被删除" in again.json()["message"]


async def test_batch_delete_rejects_empty_selection(client: AsyncClient) -> None:
    """一条都没勾时批量删除被拒绝（422）。"""
    res = await client.post(BATCH_DELETE_URL, json={"ids": []})
    assert res.status_code == 422


# ─── 删除的权限与数据范围 ───


async def test_delete_needs_settings_manage_permission(client: AsyncClient) -> None:
    """只有查看权限的人能看通知记录，但删不了：单条删除和批量删除都要「管理系统设置」。"""
    log_id = str(uuid.uuid4())

    async def _profile_read_only(user_id: str, db: object) -> set[str]:
        return {"hr:profile:read"}

    with patch("app.platform.permission.deps.get_user_permissions", new=_profile_read_only):
        assert (await client.get(LIST_URL)).status_code == 200
        assert (await client.delete(f"{LIST_URL}/{log_id}")).status_code == 403
        batch = await client.post(BATCH_DELETE_URL, json={"ids": [log_id]})
        assert batch.status_code == 403


async def test_scoped_user_deletes_only_visible_logs(
    db_session: AsyncSession, test_user: User,
) -> None:
    """部门范围受限的人只能删自己列表里看得到的记录。

    离职证明按员工归属部门过滤：授权部门的能删；其它部门的、以及没有员工归属的录用通知
    （受限用户本来就看不到）都删不掉，混在批量里也会被跳过。
    """
    mine, other = _rand("范围部"), _rand("他部")
    emp_mine = Employee(
        name="本部员工", employee_number=_rand("SCOPE-M"), department=mine,
        position="测试岗", status="在职", hire_date=date(2026, 1, 1),
    )
    emp_other = Employee(
        name="他部员工", employee_number=_rand("SCOPE-O"), department=other,
        position="测试岗", status="在职", hire_date=date(2026, 1, 1),
    )
    db_session.add_all([emp_mine, emp_other])
    await db_session.flush()  # 先让员工拿到 id，日志才能挂上去
    own_log = _sent_log("本部员工", email_type="departure_cert", employee_id=emp_mine.id)
    other_log = _sent_log("他部员工", email_type="departure_cert", employee_id=emp_other.id)
    offer_log = _sent_log("外部候选人")
    await _seed(db_session, own_log, other_log, offer_log)
    ctx = HrAccessContext(
        user=test_user, data_scope="department", department=mine,
        employee_number=test_user.employee_no, scoped_departments=frozenset({mine}),
    )

    with pytest.raises(HTTPException) as exc:
        await delete_notification_log(other_log.id, db_session, ctx)
    assert exc.value.status_code == 404
    with pytest.raises(HTTPException):
        await delete_notification_log(offer_log.id, db_session, ctx)
    # 受限用户的列表口径与删除一致：三条里只看得到授权部门这一条
    total, visible = await EmailLogRepository.list_logs(db_session, 1, 100, ctx)
    assert total == 1 and [r.id for r in visible] == [own_log.id]

    await batch_delete_notification_logs(
        NotificationLogBatchDelete(ids=[own_log.id, other_log.id, offer_log.id]),
        db_session, ctx,
    )
    flags: dict[uuid.UUID, bool] = dict((await db_session.execute(
        select(EmailLog.id, EmailLog.is_deleted).where(
            EmailLog.id.in_([own_log.id, other_log.id, offer_log.id]),
        )
    )).tuples().all())
    assert flags == {own_log.id: True, other_log.id: False, offer_log.id: False}


# ─── 审计留痕 ───


async def test_delete_leaves_audit_trail(
    db_session: AsyncSession, client: AsyncClient, test_user: User,
) -> None:
    """删除会留审计：谁删的、删的是哪条（收件邮箱 / 类型 / 主题）事后查得到；批量删除记一条、列出全部被删记录。"""
    single = _sent_log("单条删除", recipient="one@example.com", subject="录用通知-甲")
    a = _sent_log("批量甲", recipient="a@example.com")
    b = _sent_log("批量乙", recipient="b@example.com")
    await _seed(db_session, single, a, b)

    assert (await client.delete(f"{LIST_URL}/{single.id}")).status_code == 200
    assert (await client.post(BATCH_DELETE_URL, json={"ids": [str(a.id), str(b.id)]})).status_code == 200

    entries = (await db_session.execute(
        select(AuditLog).where(
            AuditLog.action == "hr.notification_log.delete",
            AuditLog.user_id == test_user.id,
        )
    )).scalars().all()
    single_entries = [e for e in entries if e.resource_id is not None]
    batch_entries = [e for e in entries if e.resource_id is None]
    assert len(single_entries) == 1, "单条删除应记一条审计"
    assert len(batch_entries) == 1, "批量删除应记一条审计"

    single_entry = single_entries[0]
    assert single_entry.resource_type == "hr_notification_log"
    assert single_entry.resource_id == single.id
    assert single_entry.old_value is not None
    assert single_entry.old_value["recipient"] == "one@example.com"
    assert single_entry.old_value["subject"] == "录用通知-甲"
    assert single_entry.old_value["email_type"] == "offer"

    assert batch_entries[0].old_value is not None
    records = batch_entries[0].old_value["records"]
    assert sorted(r["recipient"] for r in records) == ["a@example.com", "b@example.com"]
