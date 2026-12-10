"""按需导出（M5，11 卡）：页数与字段、签名白底合成、未归档标记、HR 缺字段降级。

产物只断言可解析性（页数、文本、图片数），不比对二进制；签名图用程序合成的
透明底 PNG（带真实墨迹像素，存进平台文件存储的临时目录）。
"""

from __future__ import annotations

import io
from datetime import date, datetime
from pathlib import Path
from typing import Any

import pdfplumber
from PIL import Image, ImageDraw
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import file_storage
from app.core.time import APP_TZ, now
from app.modules.safety import repository
from app.modules.safety.constants import (
    SIGN_CAPTURED,
    SIGN_LEVEL_WORK_CERT,
    STATUS_ARCHIVED,
)
from app.modules.safety.models import SignRecord
from app.modules.safety.service.archive_export import export_archive_pdf
from app.modules.safety.service.transit_sync import SessionFactory

EXPORT_AT = datetime(2026, 12, 20, 15, 0, tzinfo=APP_TZ)
EXPORTED_BY = "M5TEST-安环"


def _signature_png() -> bytes:
    """合成一张透明底签名图：一横两竖（真实墨迹像素，非空透明图）。"""
    img = Image.new("RGBA", (800, 450), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.line([(80, 220), (700, 220)], fill=(30, 30, 30, 255), width=6)
    draw.line([(200, 80), (200, 360)], fill=(30, 30, 30, 255), width=6)
    draw.line([(520, 80), (520, 360)], fill=(30, 30, 30, 255), width=6)
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


async def _export_scene(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
    *,
    tag: str,
    archived: bool,
    with_hr: bool = True,
) -> Any:
    """三级完成＋七个签字点全部取证（真图）＋HR 个人信息的档案。"""
    archive = await archive_factory(
        tag=f"exp-{tag}",
        suffix="01",
        name="张三",
        extra={
            "feishu_user_id": "u_emp",
            "company_trainer_name": "许垚鹏",
            "company_trainer_feishu_user_id": "u_trainer",
            "department_trainer_name": "李安全",
            "department_trainer_feishu_user_id": "u_trainer",
            "team_trainer_name": "张班长",
            "team_trainer_feishu_user_id": "u_zhang",
            "department_manager_name": "王经理",
            "department_manager_feishu_user_id": "u_manager",
        },
    )
    if with_hr:
        from tests.modules.safety.test_repair_and_corrections import person

        await person(db_session, "张三", "u_emp", number=f"M5NO-{tag}")
    png = _signature_png()
    async with shared_session_factory() as db:
        stored = await repository.get_archive(db, archive.id)
        assert stored is not None
        stored.approved_work_date = date(2026, 12, 15)
        if archived:
            stored.overall_status = STATUS_ARCHIVED
            stored.archived_at = now()
            stored.archived_by_name = "安环科张三"
        for row in await repository.list_level_progress(db, archive.id):
            row.level_status = "已完成"
            row.level_completed_date = date(2026, 12, 10)
        points = [
            ("company", "educatee", "张三", "u_emp"),
            ("company", "educator", "许垚鹏", "u_trainer"),
            ("department", "educatee", "张三", "u_emp"),
            ("department", "educator", "李安全", "u_trainer"),
            ("team", "educatee", "张三", "u_emp"),
            ("team", "educator", "张班长", "u_zhang"),
            (SIGN_LEVEL_WORK_CERT, "manager", "王经理", "u_manager"),
        ]
        for level_code, sign_role, signee_name, account in points:
            key = f"signatures/{archive.id}/exp-{level_code}-{sign_role}/{sign_role}.png"
            file_storage.store_object("safety", key, png, "image/png")
            db.add(
                SignRecord(
                    archive_id=archive.id,
                    level_code=level_code,
                    sign_role=sign_role,
                    signee_name=signee_name,
                    signee_feishu_user_id=account,
                    status=SIGN_CAPTURED,
                    storage_key=key,
                    signed_at=now(),
                    captured_at=now(),
                    signer_name=signee_name,
                    signer_user_id=account,
                )
            )
        await db.commit()
    return archive


async def test_export_archived_archive_produces_six_page_pdf(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
    storage_root: Path,
) -> None:
    archive = await _export_scene(
        db_session, shared_session_factory, archive_factory, tag="full", archived=True
    )
    async with shared_session_factory() as db:
        pdf = await export_archive_pdf(
            db, archive.id, exported_by=EXPORTED_BY, exported_at=EXPORT_AT
        )
    assert pdf is not None and pdf[:5] == b"%PDF-"

    with pdfplumber.open(io.BytesIO(pdf)) as document:
        pages = document.pages
    assert len(pages) == 6  # 教育卡＋三张签到表＋上岗证＋记录卡
    first = pages[0].extract_text() or ""
    assert "三级安全教育卡" in first
    assert "张三" in first and archive.employee_number in first
    assert "性别" in first and "学历" in first  # HR 实时读到的格子
    assert "8 学时" in first  # 公司级实际/应修学时
    assert "签字时间" in first
    cert = pages[4].extract_text() or ""
    assert "上岗证" in cert and "2026-12-15" in cert  # 批准上岗日期
    assert "未归档·预览" not in cert  # 正式件没有预览标记
    assert sum(len(page.images) for page in pages) >= 7  # 七个签字点都嵌了图
    record_card = pages[5].extract_text() or ""
    assert "记录卡" in record_card and "许垚鹏" in record_card
    assert archive.archive_no in record_card and EXPORTED_BY in record_card  # 页脚


async def test_export_unarchived_archive_carries_preview_banner(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
    storage_root: Path,
) -> None:
    archive = await _export_scene(
        db_session, shared_session_factory, archive_factory, tag="preview", archived=False
    )
    async with shared_session_factory() as db:
        pdf = await export_archive_pdf(
            db, archive.id, exported_by=EXPORTED_BY, exported_at=EXPORT_AT
        )
    assert pdf is not None
    with pdfplumber.open(io.BytesIO(pdf)) as document:
        texts = [page.extract_text() or "" for page in document.pages]
    assert all("未归档·预览" in text for text in texts)  # 每页页眉
    assert "归档时间" not in texts[0]  # 没归档：没有归档行


async def test_export_degrades_when_hr_fields_missing(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
    storage_root: Path,
) -> None:
    """HR 缺个人信息（没有这个人）：格子留空、不报错。"""
    archive = await _export_scene(
        db_session, shared_session_factory, archive_factory, tag="nohr", archived=True, with_hr=False
    )
    async with shared_session_factory() as db:
        pdf = await export_archive_pdf(
            db, archive.id, exported_by=EXPORTED_BY, exported_at=EXPORT_AT
        )
    assert pdf is not None
    with pdfplumber.open(io.BytesIO(pdf)) as document:
        first = document.pages[0].extract_text() or ""
    assert "性别：" in first.replace(" ", "")  # 格子在，值为空


async def test_export_returns_none_for_missing_archive(
    db_session: AsyncSession,
) -> None:
    import uuid

    result = await export_archive_pdf(
        db_session, uuid.uuid4(), exported_by=EXPORTED_BY, exported_at=EXPORT_AT
    )
    assert result is None


async def test_export_endpoint_streams_pdf_and_writes_audit(
    db_client: Any,
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
    storage_root: Path,
) -> None:
    """导出接口：PDF 流＋附件文件名＋平台审计（档案、导出人、时间、SHA-256）。"""
    from sqlalchemy import select

    from app.platform.audit.models import AuditLog

    archive = await _export_scene(
        db_session, shared_session_factory, archive_factory, tag="api", archived=True
    )

    res = await db_client.get(f"/api/v1/safety/archives/{archive.id}/export")

    assert res.status_code == 200, res.text
    assert res.headers["content-type"].startswith("application/pdf")
    assert "attachment" in res.headers.get("content-disposition", "")
    assert res.content[:5] == b"%PDF-"

    async with shared_session_factory() as db:
        rows = (
            (await db.execute(select(AuditLog).where(AuditLog.action == "archive_export")))
            .scalars()
            .all()
        )
    assert len(rows) == 1  # 一次导出一条审计
    assert str(rows[0].resource_id) == str(archive.id)
    extra = rows[0].extra or {}
    assert extra.get("archive_no") == archive.archive_no
    assert len(str(extra.get("sha256"))) == 64


async def test_export_endpoint_404_for_missing_archive(db_client: Any) -> None:
    import uuid

    res = await db_client.get(f"/api/v1/safety/archives/{uuid.uuid4()}/export")
    assert res.status_code == 404


async def test_export_endpoint_requires_archive_manage_permission(
    db_client: Any,
    no_safety_permissions: Any,
) -> None:
    """没有 archive:manage 权限导出返回 403（M5 顺手修 8）。"""
    import uuid

    res = await db_client.get(f"/api/v1/safety/archives/{uuid.uuid4()}/export")
    assert res.status_code == 403
