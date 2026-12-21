"""责任书固化：模板原字节＋追加签署取证页 → PAdES 自签 → 哈希链 → 内容寻址存储。

与培训档案固化（archive_freeze）的差异只在文档装配：档案是从数据渲染整册，
责任书是「已有 PDF 原样不动、末尾追加一页签署取证」——用 pyHanko 的增量
写手在模板字节上追加页，归档件的正文部分与工人签字时看到的附件逐字节一致
（增量更新的前缀就是模板原字节）。签名证书与 PAdES 复用 archive_freeze 的
自管证书；每日 TSA 锚定零改动复用（链头覆盖 resp 事件）。
"""

from __future__ import annotations

import hashlib
import logging
from datetime import datetime
from io import BytesIO
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.file_storage import read_object, store_object
from app.core.time import APP_TZ
from app.modules.safety.constants import (
    RESP_STATUS_CAPTURED,
    RESP_STATUS_FROZEN,
)
from app.modules.safety.models import (
    RespSignature,
    RespTask,
    RespTemplate,
    SignatureEvent,
)
from app.modules.safety.service import signature_chain
from app.modules.safety.service.archive_export import find_font
from app.modules.safety.service.config import SafetySettings

logger = logging.getLogger(__name__)

#: 固化取证页的标题
EVIDENCE_PAGE_TITLE = "安全责任书签署取证页"


# ── 文档装配 ──


def _render_evidence_page(
    *,
    resp_no: str,
    employee_name: str,
    employee_no: str,
    department: str,
    year: int,
    task_title: str,
    template_name: str,
    template_version: int,
    template_sha256: str,
    signer_user_id: str | None,
    signer_name: str | None,
    signed_at: datetime | None,
    captured_at: datetime | None,
    frozen_at: datetime,
    signature_png: bytes | None,
    signature_sha256: str | None,
    observed_row_hash: str | None,
) -> bytes:
    """渲染签署取证页（单页 PDF）：谁、何时、签的哪一版、平台在何时固化。

    中文用仓库自带的 NotoSansSC（与档案导出同源）；产物只进内存。
    """
    from fpdf import FPDF

    pdf = FPDF()
    pdf.add_page()
    font = str(find_font())
    pdf.add_font("NotoSans", "", font)
    pdf.add_font("NotoSans", "B", font)
    pdf.set_font("NotoSans", "B", 16)
    pdf.cell(text=EVIDENCE_PAGE_TITLE, new_x="LMARGIN", new_y="NEXT")
    pdf.ln(4)
    pdf.set_font("NotoSans", "", 11)

    def _line(label: str, value: str) -> None:
        pdf.set_font("NotoSans", "", 11)
        pdf.multi_cell(0, 7, text=f"{label}：{value}", new_x="LMARGIN", new_y="NEXT")

    _line("责任书编号", resp_no)
    _line("签署人", f"{employee_name}（工号 {employee_no}，{department}）")
    _line("年度", str(year))
    _line("所属任务", task_title)
    _line("模板", f"{template_name} v{template_version}")
    _line("模板 SHA-256", template_sha256)
    _line("签字时间（飞书修改人/最后更新时间取证）", signed_at.isoformat() if signed_at else "未知")
    _line("平台取证时间", captured_at.isoformat() if captured_at else "未知")
    _line("固化时间", frozen_at.isoformat())
    _line(
        "签字人账号（飞书 user_id）",
        f"{signer_user_id or '未知'}" + (f"（{signer_name}）" if signer_name else ""),
    )
    _line("签名图 SHA-256", signature_sha256 or "无")
    _line(
        "签署观测事件行哈希（哈希链 resp_signature_observed）",
        observed_row_hash or "未找到",
    )
    if signature_png:
        pdf.ln(4)
        pdf.set_font("NotoSans", "", 10)
        pdf.cell(text="签名图：", new_x="LMARGIN", new_y="NEXT")
        pdf.image(BytesIO(signature_png), w=120)
    return BytesIO(pdf.output()).getvalue()


def _append_evidence_page(template_pdf: bytes, evidence_pdf: bytes) -> bytes:
    """在模板 PDF 末尾追加取证页：增量写手，模板原字节是输出的逐字节前缀。"""
    from pyhanko.pdf_utils.incremental_writer import IncrementalPdfFileWriter
    from pyhanko.pdf_utils.reader import PdfFileReader

    writer = IncrementalPdfFileWriter(BytesIO(template_pdf))
    evidence = PdfFileReader(BytesIO(evidence_pdf))
    ev_kids = evidence.root["/Pages"].raw_get("/Kids")
    imported = writer.import_object(ev_kids.raw_get(len(ev_kids) - 1))
    # pyHanko 0.38 未标注类型，get_object 调用按未类型化处理
    page = imported.get_object()  # type: ignore[no-untyped-call]
    del page["/Parent"]  # insert_page 会自己挂树，带着旧 /Parent 会拒
    writer.insert_page(page)  # type: ignore[no-untyped-call]
    out = BytesIO()
    writer.write(out)  # type: ignore[no-untyped-call]
    return out.getvalue()


async def _observed_row_hash(db: AsyncSession, resp_no: str) -> str | None:
    """该责任书最近一条签署观测事件的行哈希（取证页要展示）。"""
    stmt = text(
        "SELECT row_hash FROM safety.signature_events "
        "WHERE event_type = :etype AND payload->>'resp_no' = :resp_no "
        "ORDER BY seq DESC LIMIT 1"
    )
    row = (await db.execute(stmt, {"etype": signature_chain.EVENT_RESP_SIGNATURE_OBSERVED, "resp_no": resp_no})).first()
    return row[0] if row else None


# ── 固化主流程 ──


async def freeze_resp_signature(
    db: AsyncSession,
    signature: RespSignature,
    *,
    at: datetime,
    settings: SafetySettings | None = None,
    client: Any = None,
) -> bool:
    """固化一条已取证的签署记录。成功 True；失败 False（错误落 freeze_error）。

    幂等：已固化的记录直接返回 False 不重复冻结。失败不抛——调用方
    （重试轮）靠 freeze_error 判断要不要再试。settings＋client 齐备时，
    固化完成后把签字版 PDF 上传到行内「签署责任书」列（此时取证早已完成、
    修改人证据已上链，行内修改人此后显示为机器人不影响取证有效性）。
    """
    if signature.status == RESP_STATUS_FROZEN or signature.frozen_sha256:
        return False
    try:
        task = await db.get(RespTask, signature.task_id)
        if task is None:
            raise ValueError(f"任务不存在：{signature.task_id}")
        template = await db.get(RespTemplate, task.template_id)
        if template is None:
            raise ValueError(f"模板不存在：{task.template_id}")

        template_stored = read_object("safety", template.storage_key)
        if template_stored is None:
            raise ValueError("模板 PDF 在文件存储中缺失")
        template_bytes = template_stored[0]

        signature_png: bytes | None = None
        if signature.signature_storage_key:
            stored = read_object("safety", signature.signature_storage_key)
            if stored is not None:
                signature_png = stored[0]

        observed_hash = await _observed_row_hash(db, signature.resp_no)
        date_text = (
            f"{signature.signed_at.astimezone(APP_TZ).year} 年 "
            f"{signature.signed_at.astimezone(APP_TZ).month} 月 "
            f"{signature.signed_at.astimezone(APP_TZ).day} 日"
            if signature.signed_at
            else ""
        )
        # 签署版：签名贴签署栏、填部门与日期（回传行内「签署责任书」列的就是它）
        signed_version = _build_signed_version(
            template_bytes,
            signature_png,
            department=signature.department,
            date_text=date_text,
            layout=template.stamp_layout,
        )
        evidence = await _render_evidence(
            signature=signature,
            task=task,
            template=template,
            frozen_at=at,
            signature_png=signature_png,
            observed_row_hash=observed_hash,
        )
        # 后台取证版＝签署版＋取证页（取证页不回传，只留在平台归档件里）
        merged = _append_evidence_page(signed_version, evidence)

        # PAdES 自签（复用档案固化的自管证书；签名不可用时降级为不签名）
        from app.modules.safety.service.archive_freeze import _sign_pdf

        signed, _sig_info = await _sign_pdf(merged)
        digest = hashlib.sha256(signed).hexdigest()
        storage_key = f"resp_archives/{signature.id}/{digest}.pdf"
        store_object("safety", storage_key, signed, content_type="application/pdf")
        signed_sha = hashlib.sha256(signed_version).hexdigest()
        signed_key = f"resp_signed/{signature.id}/{signed_sha}.pdf"
        store_object("safety", signed_key, signed_version, content_type="application/pdf")

        await signature_chain.append_event(
            db,
            event_type=signature_chain.EVENT_RESP_FROZEN,
            payload={
                "resp_no": signature.resp_no,
                "frozen_sha256": digest,
                "signed_sha256": signed_sha,
                "storage_key": storage_key,
                "template_sha256": template.sha256,
                "signature_sha256": signature.signature_sha256,
                "signer_user_id": signature.signer_user_id,
                "signed_at": signature.signed_at.isoformat() if signature.signed_at else None,
                "frozen_at": at.isoformat(),
            },
            archive_id=None,
        )
        signature.status = RESP_STATUS_FROZEN
        signature.frozen_at = at
        signature.frozen_pdf_key = storage_key
        signature.frozen_sha256 = digest
        signature.freeze_error = None
        task.frozen_count = (task.frozen_count or 0) + 1
        await db.flush()
        if settings is not None and client is not None:
            await _upload_signed_pdf(client, settings, signature, signed_version)
        return True
    except Exception as exc:  # noqa: BLE001 — 固化失败留错误，重试轮再试
        logger.warning("safety 责任书固化失败（%s）：%s", signature.resp_no, exc)
        signature.freeze_error = str(exc)
        await db.flush()
        return False


async def _render_evidence(
    *,
    signature: RespSignature,
    task: RespTask,
    template: RespTemplate,
    frozen_at: datetime,
    signature_png: bytes | None,
    observed_row_hash: str | None,
) -> bytes:
    return _render_evidence_page(
        resp_no=signature.resp_no,
        employee_name=signature.employee_name,
        employee_no=signature.employee_no,
        department=signature.department,
        year=task.year,
        task_title=task.title,
        template_name=template.name,
        template_version=template.version,
        template_sha256=template.sha256,
        signer_user_id=signature.signer_user_id,
        signer_name=signature.signer_name,
        signed_at=signature.signed_at,
        captured_at=signature.captured_at,
        frozen_at=frozen_at,
        signature_png=signature_png,
        signature_sha256=signature.signature_sha256,
        observed_row_hash=observed_row_hash,
    )


#: 默认签署栏版式（fpdf2 顶部起算 pt；对齐标准签署页：签署栏在末页底部）
DEFAULT_STAMP_LAYOUT: dict[str, Any] = {
    "sig": [88, 238, 60],   # 签名图（x, y, 宽）
    "dept": [42, 266],      # 部门填空
    "date": [150, 266],     # 日期填空
}


def _build_signed_version(
    template_pdf: bytes,
    signature_png: bytes | None,
    *,
    department: str,
    date_text: str,
    layout: dict[str, Any] | None,
) -> bytes:
    """签署版：模板末页按签署栏坐标贴签名图、填部门与日期（不加取证页）。

    坐标系与 fpdf2 一致（页面顶部起算 pt）。模板未配置 stamp_layout 时用
    默认版式（末页底部，对齐标准签署页模板）。
    """
    from fpdf import FPDF
    from pyhanko.pdf_utils import generic
    from pyhanko.pdf_utils.incremental_writer import IncrementalPdfFileWriter
    from pyhanko.pdf_utils.reader import PdfFileReader

    cfg = {**DEFAULT_STAMP_LAYOUT, **(layout or {})}
    sig_x, sig_y, sig_w = (cfg.get("sig") or [88, 238, 60])
    dept_x, dept_y = (cfg.get("dept") or [42, 266])
    date_x, date_y = (cfg.get("date") or [150, 266])

    font_path = str(find_font())

    def _overlay(width: float, height: float) -> bytes:
        pdf = FPDF(unit="pt", format=(width, height))
        pdf.add_font("NotoSans", "", font_path)
        pdf.add_page()
        if signature_png:
            pdf.image(BytesIO(signature_png), x=sig_x, y=sig_y, w=sig_w)
        pdf.set_font("NotoSans", "", 11)
        pdf.set_xy(dept_x, dept_y)
        pdf.cell(text=department)
        pdf.set_xy(date_x, date_y)
        pdf.cell(text=date_text)
        return BytesIO(pdf.output()).getvalue()

    # 目标页尺寸（默认末页）：按 MediaBox 缩放覆盖页，1:1 对齐
    template_reader = PdfFileReader(BytesIO(template_pdf))
    page_count = template_reader.root["/Pages"]["/Count"]
    target_ix = (cfg.get("page") or page_count) - 1
    if target_ix < 0:
        target_ix = page_count + target_ix
    page_container, page_ix, _ctx = template_reader.find_page_container(target_ix)
    page_ref = page_container.get_object().raw_get("/Kids")[page_ix]
    media_box = page_ref.get_object().get("/MediaBox")
    if media_box is not None:
        page_w, page_h = float(media_box[2]), float(media_box[3])
    else:
        page_w, page_h = 595.0, 842.0

    overlay_pdf = _overlay(page_w, page_h)

    writer = IncrementalPdfFileWriter(BytesIO(template_pdf))
    overlay_reader = PdfFileReader(BytesIO(overlay_pdf))
    xobj = writer.import_page_as_xobject(overlay_reader, page_ix=0)
    resources = generic_dict({
        "/XObject": generic_dict({"/Fx0": xobj}),
    })
    stream = generic.StreamObject(stream_data=f"q {page_w} 0 0 {page_h} 0 0 cm /Fx0 Do Q".encode())
    stream_ref = writer.add_object(stream)
    writer.add_stream_to_page(target_ix, stream_ref, resources=resources)
    out = BytesIO()
    writer.write(out)
    return out.getvalue()


def generic_dict(pairs: dict[str, Any]) -> Any:
    """pyHanko DictionaryObject 快捷构造（pdf_name 键）。"""
    from pyhanko.pdf_utils import generic

    return generic.DictionaryObject(
        {generic.pdf_name(key): value for key, value in pairs.items()}
    )


async def _upload_signed_pdf(client: Any, settings: SafetySettings, signature: RespSignature, pdf: bytes) -> None:
    """把签字版 PDF 传进行内「签署责任书」列（最佳 effort：失败仅告警不回滚固化）。"""
    try:
        from app.modules.safety.constants import RESP_FIELD_SIGNED_PDF as FIELD

        token = await client.upload_media(
            settings.resp_base_app_token,
            file_name=f"{signature.resp_no}.pdf",
            data=pdf,
        )
        await client.update_record_fields(
            settings.resp_base_app_token,
            settings.resp_table_id,
            signature.bitable_record_id or "",
            {FIELD: [{"file_token": token}]},
            action="上传签字版责任书",
        )
    except Exception as exc:  # noqa: BLE001 — 行内附件缺失不影响固化与台账下载
        logger.warning(
            "safety 责任书签字版 PDF 上传行内失败（%s）：%s", signature.resp_no, exc
        )


async def freeze_pending_resp_signatures(
    db: AsyncSession,
    *,
    at: datetime,
    limit: int = 50,
    settings: SafetySettings | None = None,
    client: Any = None,
) -> tuple[int, int]:
    """把「已取证」的记录批量固化，返回（成功数, 失败数）。供调度轮调用。"""
    records = list(
        (
            await db.scalars(
                select(RespSignature)
                .where(
                    RespSignature.status == RESP_STATUS_CAPTURED,
                    RespSignature.is_deleted.is_(False),
                )
                .order_by(RespSignature.captured_at)
                .limit(limit)
            )
        ).all()
    )
    ok = failed = 0
    for record in records:
        if await freeze_resp_signature(db, record, at=at, settings=settings, client=client):
            ok += 1
        else:
            failed += 1
    return ok, failed


async def latest_frozen_event(db: AsyncSession, resp_no: str) -> SignatureEvent | None:
    """某责任书最近一条固化事件（自查/展示用）。"""
    stmt = text(
        "SELECT id FROM safety.signature_events "
        "WHERE event_type = :etype AND payload->>'resp_no' = :resp_no "
        "ORDER BY seq DESC LIMIT 1"
    )
    row = (
        await db.execute(stmt, {"etype": signature_chain.EVENT_RESP_FROZEN, "resp_no": resp_no})
    ).first()
    if row is None:
        return None
    return await db.get(SignatureEvent, row[0])
