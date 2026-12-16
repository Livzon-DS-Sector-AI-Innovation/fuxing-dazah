"""候选人 Offer 发送（POST /candidates/{cid}/send-offer）成功与失败路径。

前置状态/邮箱校验的 400 分支已在 test_recruitment_fixes.py 覆盖，这里补
发送主链路的业务规则：
- 已进入录用阶段的候选人发 Offer：生成 PDF 附件经 SMTP 发出；候选人档案
  offer_status 置「已发送」并记发送日期；email_logs 落一条 sent 记录，
  且能在通知记录页（GET /notification-logs）查到
- SMTP 发送失败：email_logs 落 failed 记录并带错误原因；候选人 offer_status
  不变（不能假装发过）；路由返回 500 并提示检查 SMTP 配置
邮件发送全程 mock（绝不真连 SMTP）；Offer PDF 由本地生成器产出。
"""

from datetime import date
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.hr.models import Candidate, JobRequirement
from tests.modules.hr.conftest import _rand

_URL = "/api/v1/hr/candidates/{cid}/send-offer"


def _mk_candidate(db: AsyncSession, *, status: str = "已录用") -> Candidate:
    jd = JobRequirement(id=uuid4(), position_name=_rand("岗位"), department=_rand("部门"), headcount=1)
    c = Candidate(
        id=uuid4(), name=_rand("录用候选"), status=status,
        job_requirement_id=jd.id, department="质量部", position="QA工程师",
    )
    db.add_all([jd, c])
    return c


async def test_send_offer_success_updates_candidate_and_logs(
    db_session: AsyncSession, client: AsyncClient,
) -> None:
    """发送成功：邮件带 PDF 附件发出、候选人标记已发送、通知记录页可查 sent 记录。"""
    c = _mk_candidate(db_session)
    await db_session.flush()

    fake_send = AsyncMock(return_value=True)
    with patch("app.modules.hr.mail_service.send_email", fake_send):
        res = await client.post(_URL.format(cid=c.id), data={
            "candidate_email": "candidate@example.com",
            "candidate_name": "录用候选甲",
            "position": "QA工程师",
            "department": "质量部",
            "base_salary": "8000",
            "salary_range": "8000-12000",
        })
    assert res.status_code == 200, res.text
    assert res.json()["message"] == "Offer已发送"

    # 邮件按 SMTP 配置发出：收件人、主题带岗位、附件是有效 PDF
    assert fake_send.await_count == 1
    assert fake_send.await_args is not None
    kwargs = fake_send.await_args.kwargs
    assert kwargs["to"] == "candidate@example.com"
    assert "QA工程师" in kwargs["subject"]
    filename, content = kwargs["attachments"][0]
    assert filename.startswith("入职Offer_") and filename.endswith(".pdf")
    assert content[:5] == b"%PDF-"

    # 候选人档案：offer 状态与发送日期落库
    await db_session.refresh(c)
    assert c.offer_status == "已发送"
    assert c.offer_sent_at == date.today()

    # 发送记录出现在通知记录页（email_logs）
    logs = (await client.get("/api/v1/hr/notification-logs", params={"page_size": 100})).json()["data"]
    row = next(r for r in logs if r["employee_name"] == "录用候选甲")
    assert row["email_type"] == "offer"
    assert row["recipient"] == "candidate@example.com"
    assert row["status"] == "sent"
    assert row["error_message"] is None


async def test_send_offer_smtp_failure_logs_reason_and_keeps_candidate(
    db_session: AsyncSession, client: AsyncClient,
) -> None:
    """SMTP 失败：500 提示检查配置；记录 failed + 错误原因；候选人不能被标成已发送。"""
    c = _mk_candidate(db_session)
    await db_session.flush()

    fake_send = AsyncMock(side_effect=RuntimeError("SMTP 未配置"))
    with patch("app.modules.hr.mail_service.send_email", fake_send):
        res = await client.post(_URL.format(cid=c.id), data={
            "candidate_email": "candidate2@example.com",
            "candidate_name": "录用候选乙",
        })
    assert res.status_code == 500
    assert "Offer 邮件发送失败" in res.json()["message"]
    assert "SMTP 未配置" in res.json()["message"]

    # 候选人档案不动：没发出去就不能算已发送
    await db_session.refresh(c)
    assert c.offer_status is None
    assert c.offer_sent_at is None

    # 失败也留痕：通知记录页能看到 failed 行及错误原因（HR 据此补发）
    logs = (await client.get("/api/v1/hr/notification-logs", params={"page_size": 100})).json()["data"]
    row = next(r for r in logs if r["employee_name"] == "录用候选乙")
    assert row["status"] == "failed"
    assert row["error_message"] == "SMTP 未配置"
