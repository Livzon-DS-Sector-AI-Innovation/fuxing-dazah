"""邮件通知记录（offer / 离职证明发送日志）的删除。

覆盖通知记录页的行内删除、勾选批量删除，以及删除的权限、数据范围和审计留痕。
"""

import uuid
from datetime import date
from unittest.mock import patch

import pytest
from fastapi import HTTPException
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.hr.api import (
    batch_delete_notification_logs,
    delete_notification_log,
)
from app.modules.hr.deps import HrAccessContext
from app.modules.hr.models import EmailLog, Employee
from app.modules.hr.repository import EmailLogRepository
from app.modules.hr.schemas import NotificationLogBatchDelete
from app.platform.audit.models import AuditLog
from app.platform.identity.models import User

LIST_URL = "/api/v1/hr/notification-logs"
BATCH_DELETE_URL = "/api/v1/hr/notification-logs/batch-delete"


def _rand(prefix: str) -> str:
    return f"{prefix}{uuid.uuid4().hex[:8]}"


def _log(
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


async def _seed(db: AsyncSession, *logs: EmailLog) -> None:
    db.add_all(logs)
    await db.flush()


async def _listed_names(client: AsyncClient) -> list[str | None]:
    """通知记录列表当前显示的员工名（取前 100 条）。"""
    res = await client.get(LIST_URL, params={"page_size": 100})
    assert res.status_code == 200, res.text
    return [r["employee_name"] for r in res.json()["data"]]


# ─── 行内删除 ───


async def test_delete_one_hides_only_that_log(db_session: AsyncSession, client: AsyncClient) -> None:
    """行内删除只动这一条：它不再出现在列表、其余记录照常显示；行本身还留在表里（软删除）。"""
    keep, gone = _log("保留的记录"), _log("要删的记录")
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

    log = _log("只能删一次")
    await _seed(db_session, log)
    assert (await client.delete(f"{LIST_URL}/{log.id}")).status_code == 200
    assert (await client.delete(f"{LIST_URL}/{log.id}")).status_code == 404


# ─── 勾选批量删除 ───


async def test_batch_delete_skips_ids_already_gone(db_session: AsyncSession, client: AsyncClient) -> None:
    """勾选批量删除：已被删掉的、不存在的 id 被跳过，按实际删掉的条数回报。"""
    a, b, keep = _log("批量甲"), _log("批量乙"), _log("批量丙")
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


# ─── 权限与数据范围 ───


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
    own_log = _log("本部员工", email_type="departure_cert", employee_id=emp_mine.id)
    other_log = _log("他部员工", email_type="departure_cert", employee_id=emp_other.id)
    offer_log = _log("外部候选人")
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
    single = _log("单条删除", recipient="one@example.com", subject="录用通知-甲")
    a = _log("批量甲", recipient="a@example.com")
    b = _log("批量乙", recipient="b@example.com")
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
