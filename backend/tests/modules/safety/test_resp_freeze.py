"""责任书固化（R1-T06 核心正文）：归档件装配、上链、幂等、失败重试的对外行为。

归档件的关键性质：正文与工人签字时看到的模板 PDF 逐字节一致（pyHanko 增量
写手保证模板字节是输出的前缀），末尾追加签署取证页后再做 PAdES 增量签名。
"""

from __future__ import annotations

import hashlib
import uuid
from datetime import datetime
from io import BytesIO

from fpdf import FPDF
from PIL import Image
from pyhanko.pdf_utils.reader import PdfFileReader
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.file_storage import read_object, store_object
from app.modules.safety.constants import (
    RESP_STATUS_CAPTURED,
    RESP_STATUS_FROZEN,
)
from app.modules.safety.models import RespSignature, RespTask, SignatureEvent
from app.modules.safety.service import resp_freeze, resp_templates, signature_chain
from app.platform.identity.models import User
from tests.modules.safety.conftest import unique_tag

FROZEN_AT = datetime(2027, 1, 10, 9, 0, 0)


def _template_pdf(pages: int = 2) -> bytes:
    pdf = FPDF()
    for i in range(pages):
        pdf.add_page()
        pdf.set_font("Helvetica", size=12)
        pdf.cell(text=f"template page {i + 1}")
    return pdf.output()


def _signature_png() -> bytes:
    img = Image.new("RGBA", (200, 60), (255, 255, 255, 255))
    buf = BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


async def _operator(db_session: AsyncSession) -> uuid.UUID:
    """造一个真实用户行当操作人（created_by 外键要求 users 表有该行）。"""
    user = User(id=uuid.uuid4(), name=f"R1TEST-操作员{unique_tag()}")
    db_session.add(user)
    await db_session.flush()
    return user.id


async def _make_captured(
    db_session: AsyncSession,
    *,
    operator_id: uuid.UUID,
    pages: int = 2,
    broken_task: bool = False,
) -> tuple[RespSignature, bytes]:
    """造一条「已取证」的签署记录（含模板、任务、签名图与观测事件）。"""
    template = await resp_templates.upload_template(
        db_session,
        name=f"R1TEST-固化模板{unique_tag()}",
        data=_template_pdf(pages),
        operator_id=operator_id,
    )
    task: RespTask | None = None
    task_id = uuid.uuid4()
    if not broken_task:
        task = RespTask(
            title=f"R1TEST-任务{unique_tag()}",
            year=2027,
            template_id=template.id,
            template_version=template.version,
            template_sha256=template.sha256,
            scope_kind="all",
            kind="annual",
            status="in_progress",
            total_count=1,
            created_by=operator_id,
        )
        db_session.add(task)
        await db_session.flush()
        task_id = task.id

    png = _signature_png()
    png_sha = hashlib.sha256(png).hexdigest()
    png_key = f"resp_signatures_test/{unique_tag()}.png"
    store_object("safety", png_key, png, content_type="image/png")

    signature = RespSignature(
        task_id=task_id,
        employee_no=f"R1T-{unique_tag()}",
        employee_name="R1TEST-签字人",
        department="R1TEST-车间",
        feishu_user_id=f"r1u{unique_tag().lower()}",
        resp_no=f"RZS-2027-{int(unique_tag()[:6], 16) % 900000 + 100000}",
        attachment_sha256=template.sha256,
        status=RESP_STATUS_CAPTURED,
        signature_storage_key=png_key,
        signature_sha256=png_sha,
        signature_size=len(png),
        signer_user_id="r1signer001",
        signer_name="R1TEST-签字人",
        signed_at=datetime(2027, 1, 9, 10, 30, 0),
        captured_at=datetime(2027, 1, 9, 11, 0, 0),
    )
    db_session.add(signature)
    await db_session.flush()
    await signature_chain.append_event(
        db_session,
        event_type=signature_chain.EVENT_RESP_SIGNATURE_OBSERVED,
        payload={
            "resp_no": signature.resp_no,
            "signature_sha256": png_sha,
            "signer_user_id": signature.signer_user_id,
        },
        archive_id=None,
    )
    template_bytes = _template_pdf(pages)
    return signature, template_bytes


async def test_freeze_produces_archive_with_template_prefix(
    db_session: AsyncSession, no_safety_permissions
):
    signature, template_bytes = await _make_captured(
        db_session, operator_id=await _operator(db_session)
    )

    ok = await resp_freeze.freeze_resp_signature(db_session, signature, at=FROZEN_AT)
    assert ok is True
    assert signature.status == RESP_STATUS_FROZEN
    assert signature.frozen_sha256 is not None
    assert signature.frozen_pdf_key == f"resp_archives/{signature.id}/{signature.frozen_sha256}.pdf"

    stored = read_object("safety", signature.frozen_pdf_key)
    assert stored is not None
    content, content_type = stored
    assert content_type == "application/pdf"
    # 归档件正文 = 模板原字节（增量写手保证前缀一致），整文件哈希与键一致
    assert content.startswith(template_bytes)
    assert hashlib.sha256(content).hexdigest() == signature.frozen_sha256
    # 页数 = 模板页数 + 1 页签署取证页
    reader = PdfFileReader(BytesIO(content))
    assert reader.root["/Pages"]["/Count"] == 3


async def test_freeze_appends_chain_event(db_session: AsyncSession, no_safety_permissions):
    signature, _tpl = await _make_captured(
        db_session, operator_id=await _operator(db_session)
    )

    await resp_freeze.freeze_resp_signature(db_session, signature, at=FROZEN_AT)
    event = await resp_freeze.latest_frozen_event(db_session, signature.resp_no)
    assert event is not None
    assert event.event_type == signature_chain.EVENT_RESP_FROZEN
    total = (
        await db_session.execute(
            select(func.count())
            .select_from(SignatureEvent)
            .where(SignatureEvent.event_type == signature_chain.EVENT_RESP_FROZEN)
        )
    ).scalar_one()
    assert total == 1


async def test_freeze_is_idempotent(db_session: AsyncSession, no_safety_permissions):
    signature, _tpl = await _make_captured(
        db_session, operator_id=await _operator(db_session)
    )
    assert await resp_freeze.freeze_resp_signature(db_session, signature, at=FROZEN_AT) is True
    assert await resp_freeze.freeze_resp_signature(db_session, signature, at=FROZEN_AT) is False
    total = (
        await db_session.execute(
            select(func.count())
            .select_from(SignatureEvent)
            .where(SignatureEvent.event_type == signature_chain.EVENT_RESP_FROZEN)
        )
    ).scalar_one()
    assert total == 1


async def test_freeze_failure_records_error_without_status_change(
    db_session: AsyncSession, no_safety_permissions
):
    signature, _tpl = await _make_captured(
        db_session, operator_id=await _operator(db_session), broken_task=True
    )
    ok = await resp_freeze.freeze_resp_signature(db_session, signature, at=FROZEN_AT)
    assert ok is False
    assert signature.status == RESP_STATUS_CAPTURED
    assert signature.freeze_error  # 错误留档，重试轮可再试


async def test_freeze_pending_batch(db_session: AsyncSession, no_safety_permissions):
    operator_id = await _operator(db_session)
    good, _tpl = await _make_captured(db_session, operator_id=operator_id)
    broken, _tpl2 = await _make_captured(db_session, operator_id=operator_id, broken_task=True)
    ok, failed = await resp_freeze.freeze_pending_resp_signatures(db_session, at=FROZEN_AT)
    assert (ok, failed) == (1, 1)
    assert good.status == RESP_STATUS_FROZEN
    assert broken.status == RESP_STATUS_CAPTURED
    assert broken.freeze_error
