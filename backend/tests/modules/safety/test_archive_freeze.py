"""归档固化：归档即观测落链、冻结出带取证页的 PDF（PAdES 自签）、开关与幂等、降级与自查。

签名图用程序合成的透明底 PNG；签名证书在测试的临时存储里现生成，验签以嵌入
证书为信任根。
"""

from __future__ import annotations

import hashlib
import io
from datetime import date, datetime
from typing import Any

import pdfplumber
import pytest
from PIL import Image, ImageDraw
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import file_storage
from app.core.time import APP_TZ
from app.modules.safety import repository
from app.modules.safety.constants import (
    SIGN_CAPTURED,
    SIGN_LEVEL_WORK_CERT,
)
from app.modules.safety.models import SignatureEvent, SignRecord
from app.modules.safety.service.archive_actions import auto_archive_if_ready
from app.modules.safety.service.archive_freeze import (
    freeze_archive,
    verify_archive_freeze,
)
from app.modules.safety.service.signature_chain import (
    EVENT_ARCHIVE_FROZEN,
    EVENT_SIGNATURE_OBSERVED,
)
from app.modules.safety.service.transit_sync import SessionFactory

FREEZE_AT = datetime(2026, 12, 16, 18, 0, tzinfo=APP_TZ)

_SIGN_POINTS = [
    ("company", "educatee", "张三", "u_emp"),
    ("company", "educator", "许垚鹏", "u_trainer"),
    ("department", "educatee", "张三", "u_emp"),
    ("department", "educator", "李安全", "u_trainer"),
    ("team", "educatee", "张三", "u_emp"),
    ("team", "educator", "张班长", "u_zhang"),
    (SIGN_LEVEL_WORK_CERT, "manager", "王经理", "u_manager"),
]


def _signature_png() -> bytes:
    img = Image.new("RGBA", (800, 450), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.line([(80, 220), (700, 220)], fill=(30, 30, 30, 255), width=6)
    draw.line([(200, 80), (200, 360)], fill=(30, 30, 30, 255), width=6)
    draw.line([(520, 80), (520, 360)], fill=(30, 30, 30, 255), width=6)
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


async def _archivable_scene(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
    *,
    tag: str,
    with_captures: bool = True,
) -> Any:
    """三级完成＋七个签字点全部取证（真图＋哈希）的档案。"""
    archive = await archive_factory(
        tag=f"fz-{tag}",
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
    png = _signature_png()
    async with shared_session_factory() as db:
        stored = await repository.get_archive(db, archive.id)
        assert stored is not None
        stored.approved_work_date = date(2026, 12, 15)
        for row in await repository.list_level_progress(db, archive.id):
            row.level_status = "已完成"
            row.level_completed_date = date(2026, 12, 10)
        if with_captures:
            for level_code, sign_role, signee_name, account in _SIGN_POINTS:
                key = f"signatures/{archive.id}/fz-{level_code}-{sign_role}/{sign_role}.png"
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
                        sha256=hashlib.sha256(png).hexdigest(),
                        file_size=len(png),
                        signed_at=FREEZE_AT,
                        captured_at=FREEZE_AT,
                        signer_name=signee_name,
                        signer_user_id=account,
                    )
                )
        await db.commit()
    return archive


async def _events(db: AsyncSession, event_type: str) -> list[SignatureEvent]:
    return list(
        (
            await db.execute(
                select(SignatureEvent)
                .where(SignatureEvent.event_type == event_type)
                .order_by(SignatureEvent.seq)
            )
        )
        .scalars()
        .all()
    )


async def test_auto_archive_freezes_chain_pdf_and_signature(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
) -> None:
    archive = await _archivable_scene(
        db_session, shared_session_factory, archive_factory, tag="full"
    )
    async with shared_session_factory() as db:
        stored = await repository.get_archive(db, archive.id)
        assert stored is not None
        levels = await repository.list_level_progress(db, archive.id)
        assert await auto_archive_if_ready(db, stored, levels, at=FREEZE_AT, client=None)

        observed = await _events(db, EVENT_SIGNATURE_OBSERVED)
        frozen = await _events(db, EVENT_ARCHIVE_FROZEN)
        assert len(observed) == len(_SIGN_POINTS)
        assert len(frozen) == 1
        # 观测内容：签字人（修改人）与签名图哈希进链
        by_payload = {e.payload["sign_record_id"]: e for e in observed}
        records = await repository.list_sign_records(db, archive.id)
        for record in records:
            payload = by_payload[str(record.id)].payload
            assert payload["image_sha256"] == record.sha256
            assert payload["signer_name"] == record.signer_name
            assert record.signed_at is not None
            assert payload["signed_at"] == record.signed_at.isoformat()
        # 冻结事件：哈希、存储键、签名信息
        payload = frozen[0].payload
        assert payload["signed"] is True
        assert payload["signature"] is not None
        assert payload["signature"]["subject"] == "安全培训档案固化证书"
        key = payload["storage_key"]
        assert key.startswith(f"archives/{archive.id}/") and key.endswith(".pdf")
        assert key.split("/")[-1] == f"{payload['pdf_sha256']}.pdf"

        stored_obj = file_storage.read_object("safety", key)
        assert stored_obj is not None
        assert hashlib.sha256(stored_obj[0]).hexdigest() == payload["pdf_sha256"]

        # 取证页进 PDF：固化时间＋签字点标签＋观测哈希（断言前压掉排版空白）
        with pdfplumber.open(io.BytesIO(stored_obj[0])) as pdf_doc:
            text_all = "".join(
                "".join((p.extract_text() or "").split()) for p in pdf_doc.pages
            )
            assert len(pdf_doc.pages) >= 7
        assert "固化取证页" in text_all
        assert "公司级受教育人签字" in text_all
        assert payload["observed_event_hashes"][0][:16] in text_all

        # 自查：链完整、文件哈希一致、嵌入签名可验
        report = await verify_archive_freeze(db, archive.id)
        assert report.frozen_found and report.pdf_stored and report.pdf_hash_match
        assert report.signature_valid is True
        assert report.chain_ok

    # 证书落在测试存储里（conftest 的 storage_root 已指向 tmp_path）
    assert file_storage.read_object("safety", "keys/freeze_signer.pem") is not None


async def test_freeze_disabled_skips_chain(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
) -> None:
    from app.modules.safety import repository as repo

    await repo.upsert_raw_settings(db_session, {"sign.freeze_enabled": "false"})
    await db_session.flush()

    archive = await _archivable_scene(
        db_session, shared_session_factory, archive_factory, tag="off"
    )
    async with shared_session_factory() as db:
        stored = await repo.get_archive(db, archive.id)
        assert stored is not None
        levels = await repo.list_level_progress(db, archive.id)
        assert await auto_archive_if_ready(db, stored, levels, at=FREEZE_AT, client=None)

        assert await _events(db, EVENT_SIGNATURE_OBSERVED) == []
        assert await _events(db, EVENT_ARCHIVE_FROZEN) == []


async def test_freeze_is_idempotent(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
) -> None:
    from app.modules.safety.service.config import load_settings

    archive = await _archivable_scene(
        db_session, shared_session_factory, archive_factory, tag="idem"
    )
    async with shared_session_factory() as db:
        stored = await repository.get_archive(db, archive.id)
        assert stored is not None
        settings = await load_settings(db)
        first = await freeze_archive(db, stored, at=FREEZE_AT, settings=settings)
        assert first is not None
        second = await freeze_archive(db, stored, at=FREEZE_AT, settings=settings)
        assert second is None  # 已有冻结事件，跳过
        frozen = await _events(db, EVENT_ARCHIVE_FROZEN)
        assert len(frozen) == 1


async def test_freeze_degrades_when_signing_fails(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """签名引擎坏掉 → 降级为不签名，链与 PDF 照常落，自查能看出「未签名」。"""

    def broken_sign(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("签名引擎不可用")

    monkeypatch.setattr("pyhanko.sign.signers.sign_pdf", broken_sign)
    archive = await _archivable_scene(
        db_session, shared_session_factory, archive_factory, tag="nosign"
    )
    async with shared_session_factory() as db:
        stored = await repository.get_archive(db, archive.id)
        assert stored is not None
        from app.modules.safety.service.config import load_settings

        settings = await load_settings(db)
        result = await freeze_archive(db, stored, at=FREEZE_AT, settings=settings)
        assert result is not None and result.signed is False
        frozen = (await _events(db, EVENT_ARCHIVE_FROZEN))[0]
        assert frozen.payload["signed"] is False and frozen.payload["signature"] is None
        report = await verify_archive_freeze(db, archive.id)
        assert report.pdf_hash_match and report.signature_valid is None


async def test_freeze_writes_evidence_page_only_when_archived(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
) -> None:
    """普通按需导出（预览态）不带取证页——取证页只在固化路径出现。"""
    from app.modules.safety.service.archive_export import export_archive_pdf

    archive = await _archivable_scene(
        db_session, shared_session_factory, archive_factory, tag="export"
    )
    async with shared_session_factory() as db:
        stored = await repository.get_archive(db, archive.id)
        assert stored is not None
        levels = await repository.list_level_progress(db, archive.id)
        assert await auto_archive_if_ready(db, stored, levels, at=FREEZE_AT, client=None)

        plain = await export_archive_pdf(
            db, archive.id, exported_by="M5TEST-安环", exported_at=FREEZE_AT
        )
        assert plain is not None
        with pdfplumber.open(io.BytesIO(plain)) as pdf_doc:
            text_all = "\n".join(p.extract_text() or "" for p in pdf_doc.pages)
        assert "固化取证页" not in text_all


@pytest.mark.parametrize(
    "broken", ["private-key-half", "cert-half", "garbage"], ids=str
)
async def test_freeze_self_heals_when_cert_file_corrupt(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
    broken: str,
) -> None:
    """证书文件损坏 → 当次自动重生成（自愈）签上名，链不受影响。"""
    from app.modules.safety.service.config import load_settings

    async def _freeze_once(tag: str) -> Any:
        archive = await _archivable_scene(
            db_session, shared_session_factory, archive_factory, tag=tag
        )
        async with shared_session_factory() as db:
            stored = await repository.get_archive(db, archive.id)
            assert stored is not None
            settings = await load_settings(db)
            return await freeze_archive(db, stored, at=FREEZE_AT, settings=settings)

    if broken != "garbage":
        # 先正常固化一次生成证书文件，再截掉一段
        first = await _freeze_once(f"half-{broken}")
        assert first is not None and first.signed is True
        full = file_storage.read_object("safety", "keys/freeze_signer.pem")
        assert full is not None
        head, sep, tail = full[0].partition(b"-----BEGIN CERTIFICATE-----")
        damaged = {
            "private-key-half": head,
            "cert-half": sep + tail,
        }[broken]
        file_storage.store_object(
            "safety", "keys/freeze_signer.pem", damaged, "application/x-pem-file"
        )
    else:
        file_storage.store_object(
            "safety", "keys/freeze_signer.pem", b"\x00\x01garbage", "application/x-pem-file"
        )

    healed = await _freeze_once(f"heal-{broken}")
    assert healed is not None and healed.signed is True
    restored = file_storage.read_object("safety", "keys/freeze_signer.pem")
    assert restored is not None and restored[0].startswith(b"-----BEGIN PRIVATE KEY-----")
