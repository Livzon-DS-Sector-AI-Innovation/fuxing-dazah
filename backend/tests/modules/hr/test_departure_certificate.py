"""离职证明（/departure-records/{id}/preview-certificate、/send-certificate）— 业务规则测试。

预览返回证明 HTML（内容取自离职台账，缺身份证/入职时间时从员工档案兜底，
同名多人不猜测）；发送走邮件并写 EmailLog 留痕（成功/失败都留痕）；
记录不存在 404。邮件一律 mock，绝不真实发送。
"""

from datetime import date
from unittest.mock import AsyncMock, patch

from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.hr.models import DepartureRecord, EmailLog, Employee
from tests.modules.hr.conftest import _rand

MAIL_TARGET = "app.modules.hr.mail_service.send_email"


async def _seed_departure(
    db: AsyncSession, *, with_id_card: bool = True, employee_number: str | None = None,
) -> DepartureRecord:
    """落一条内容齐全的离职台账行（证明字段来源）。"""
    rec = DepartureRecord(
        name=_rand("证明员工"), employee_number=employee_number,
        department=_rand("证明部"), position="操作工",
        id_card="350102199001011234" if with_id_card else None,
        livo_entry_date=date(2020, 3, 1), offboarding_date=date(2026, 5, 20),
        offboarding_type="辞职",
    )
    db.add(rec)
    await db.flush()
    return rec


async def test_preview_certificate_renders_record_content(
    db_session: AsyncSession, client: AsyncClient,
) -> None:
    """预览返回证明 HTML：标题与正文取自离职台账（姓名/身份证号/部门岗位/
    入职时间/离职日期/离职类型）。"""
    rec = await _seed_departure(db_session)
    resp = await client.post(f"/api/v1/hr/departure-records/{rec.id}/preview-certificate")
    assert resp.status_code == 200, resp.text
    assert resp.headers["content-type"].startswith("text/html")
    body = resp.text
    assert "解除劳动关系证明" in body
    assert rec.name in body
    assert rec.id_card is not None
    assert rec.id_card in body
    assert rec.department in body
    assert "辞职" in body
    assert "2026年5月20日" in body  # 离职日期格式化为中文日期


async def test_preview_fills_missing_fields_from_single_archive_match(
    db_session: AsyncSession, client: AsyncClient,
) -> None:
    """台账缺身份证/入职时间时，档案里同名且唯一的人兜底补齐（避免证明开不出）。"""
    rec = await _seed_departure(db_session, with_id_card=False)
    rec.livo_entry_date = None
    db_session.add(Employee(
        employee_number=_rand("ARC"), name=rec.name, department=rec.department,
        position="操作工", status="离职", hire_date=date(2019, 7, 1),
        id_card="350102198811112222",
    ))
    await db_session.flush()

    resp = await client.post(f"/api/v1/hr/departure-records/{rec.id}/preview-certificate")
    assert resp.status_code == 200, resp.text
    assert "350102198811112222" in resp.text  # 档案身份证兜底
    assert "2019年7月1日" in resp.text  # 档案入职日期兜底


async def test_preview_skips_fallback_when_multiple_same_name_employees(
    db_session: AsyncSession, client: AsyncClient,
) -> None:
    """同名多人时不做猜测（避免错打他人证件号）：身份证与入职时间留空。"""
    rec = await _seed_departure(db_session, with_id_card=False)
    rec.livo_entry_date = None
    db_session.add_all([
        Employee(employee_number=_rand("AMB1"), name=rec.name, department="甲部门",
                 position="操作工", status="在职", hire_date=date(2019, 7, 1),
                 id_card="350102198811113333"),
        Employee(employee_number=_rand("AMB2"), name=rec.name, department="乙部门",
                 position="操作工", status="在职", hire_date=date(2020, 8, 1),
                 id_card="350102198811114444"),
    ])
    await db_session.flush()

    resp = await client.post(f"/api/v1/hr/departure-records/{rec.id}/preview-certificate")
    assert resp.status_code == 200, resp.text
    assert "350102198811113333" not in resp.text
    assert "350102198811114444" not in resp.text


async def test_preview_unknown_record_404(client: AsyncClient) -> None:
    """离职台账记录不存在 → 404，不出空白证明。"""
    from uuid import uuid4

    resp = await client.post(f"/api/v1/hr/departure-records/{uuid4()}/preview-certificate")
    assert resp.status_code == 404, resp.text


async def test_send_certificate_sends_mail_and_writes_log(
    db_session: AsyncSession, client: AsyncClient,
) -> None:
    """发送成功：邮件（mock）收件人正确、附件为证明 PDF；EmailLog 留痕
    （类型 departure_cert、收件人、主题、状态 sent）。"""
    rec = await _seed_departure(db_session)
    with patch(MAIL_TARGET, new=AsyncMock(return_value=True)) as mock_send:
        resp = await client.post(
            f"/api/v1/hr/departure-records/{rec.id}/send-certificate",
            data={"employee_email": "leaver@example.com"},
        )
    assert resp.status_code == 200, resp.text

    assert mock_send.await_args is not None
    kwargs = mock_send.await_args.kwargs
    assert kwargs["to"] == "leaver@example.com"
    assert kwargs["subject"] == "解除劳动关系证明"
    attachments = kwargs["attachments"]
    assert attachments and attachments[0][0] == f"解除劳动关系证明_{rec.name}.pdf"

    log = (await db_session.execute(
        select(EmailLog).where(
            EmailLog.recipient == "leaver@example.com",
            EmailLog.email_type == "departure_cert",
        )
    )).scalars().one()
    assert log.employee_name == rec.name
    assert log.status == "sent"
    assert log.subject == "解除劳动关系证明"
    assert log.error_message is None


async def test_send_certificate_failure_is_logged_and_returns_500(
    db_session: AsyncSession, client: AsyncClient,
) -> None:
    """发送失败也要留痕（EmailLog 状态 failed + 错误信息）并返回 500——
    不能静默吞掉：HR 需要知道证明没发出去。"""
    rec = await _seed_departure(db_session)
    with patch(MAIL_TARGET, new=AsyncMock(side_effect=RuntimeError("smtp 连接超时"))):
        resp = await client.post(
            f"/api/v1/hr/departure-records/{rec.id}/send-certificate",
            data={"employee_email": "leaver@example.com"},
        )
    assert resp.status_code == 500, resp.text

    log = (await db_session.execute(
        select(EmailLog).where(
            EmailLog.recipient == "leaver@example.com",
            EmailLog.email_type == "departure_cert",
        )
    )).scalars().one()
    assert log.status == "failed"
    assert "smtp 连接超时" in (log.error_message or "")


async def test_send_certificate_unknown_record_404(client: AsyncClient) -> None:
    """离职台账记录不存在 → 404，不发邮件不写日志。"""
    from uuid import uuid4

    with patch(MAIL_TARGET, new=AsyncMock(return_value=True)) as mock_send:
        resp = await client.post(
            f"/api/v1/hr/departure-records/{uuid4()}/send-certificate",
            data={"employee_email": "leaver@example.com"},
        )
    assert resp.status_code == 404, resp.text
    mock_send.assert_not_awaited()
