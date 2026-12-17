"""归档固化（后端固化，阶段 B＋C）：签字观测事件落链、归档 PDF 冻结、每日时间戳锚定。

归档时点（auto_archive_if_ready → _archive_now 收尾）：
1. 签字观测：本档案每个已取证签字点记一行 signature_observed（签名图 SHA-256
   在取证时已算好存 SignRecord），同图不重复记；
2. 冻结 PDF：复用 M5 导出管线渲染（归档态无预览页眉），追加「固化取证页」，
   整文件 SHA-256 后按内容寻址键存文件存储（archives/{archive_id}/{sha256}.pdf）；
3. PAdES 自签：pyHanko 用自管证书给 PDF 做数字签名（无内嵌时间戳；可信时间
   由每日锚定任务给链头盖 RFC3161 时间戳）。证书不存在时自动生成；pyHanko 或
   证书不可用则降级为不签名，只留哈希链。

固化失败一律不阻断归档（与 transit_sync 同一取向：平台库是唯一真相）。
每日锚定（scheduled.py 的锚定轮）：链头哈希送 TSA 换 RFC3161 凭证，落
day_anchored 事件；TSA 失败不写已跑标记，当天内自动重试。

验收自查：verify_archive_freeze 走链重算＋核对存储文件哈希＋验签。
"""

from __future__ import annotations

import base64
import datetime as dt
import hashlib
import io
import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from app.core import file_storage
from app.core.time import APP_TZ
from app.modules.safety import repository
from app.modules.safety.constants import (
    PERSON_SIGN_FIELDS,
    SIGN_CAPTURED,
    SIGN_LEVEL_WORK_CERT,
    Level,
)
from app.modules.safety.models import SignatureEvent, SignRecord, TrainingArchive
from app.modules.safety.service import signature_chain
from app.modules.safety.service.archive_export import (
    FreezeEvidence,
    FreezeEvidenceEntry,
    collect_export_input,
    render_archive_pdf,
)
from app.modules.safety.service.config import SafetySettings
from app.modules.safety.service.transit_sync import SessionFactory

if TYPE_CHECKING:
    from asn1crypto.cms import ContentInfo  # type: ignore[import-untyped]

logger = logging.getLogger(__name__)

#: 冻结 PDF 页脚「导出人」落的名字
FREEZE_EXPORTER_NAME = "系统归档固化"
#: 自管签名证书在文件存储里的键（私钥＋证书同一 PEM；单进程单机自管，不加密存放）
SIGNER_OBJECT_KEY = "keys/freeze_signer.pem"
#: 冻结 PDF 的存储键前缀（内容寻址：archives/{archive_id}/{sha256}.pdf）
ARCHIVE_OBJECT_PREFIX = "archives"
PDF_CONTENT_TYPE = "application/pdf"
#: 数字签名的预留空间（含 CMS 属性；不带 TSA 内嵌时间戳，32KB 足够）
_BYTES_RESERVED = 32768
#: 证书有效期（自管自签，十年一换）
_CERT_VALIDITY_DAYS = 3650

#: 时间戳客户端工厂（url → 有 async_timestamp(digest, md) 的对象；测试注入假件）
TimestamperFactory = Callable[[str], Any]


def _default_timestamper(url: str) -> Any:
    from pyhanko.sign.timestamps.requests_client import RequestsHTTPTimeStamper

    return RequestsHTTPTimeStamper(  # type: ignore[no-untyped-call]
        url, https=url.startswith("https"), timeout=15
    )


# ── 归档时点：签字观测＋冻结 ──


@dataclass(slots=True)
class FreezeResult:
    """一次固化的产物摘要（事件链与文件存储都已落）。"""

    pdf_sha256: str
    storage_key: str
    signed: bool
    observed_events: int
    frozen_row_hash: str


def archive_pdf_storage_key(archive_id: Any, pdf_sha256: str) -> str:
    """冻结 PDF 的内容寻址键：同内容重冻结不产生新文件。"""
    return f"{ARCHIVE_OBJECT_PREFIX}/{archive_id}/{pdf_sha256}.pdf"


def _observed_payload(record: SignRecord) -> dict[str, Any]:
    """一个签字点的观测事件内容；字段进出哈希，改了就断链，所以只放事实。"""
    return {
        "sign_record_id": str(record.id),
        "level_code": record.level_code,
        "sign_role": record.sign_role,
        "signee_feishu_user_id": record.signee_feishu_user_id,
        "signer_user_id": record.signer_user_id,
        "signer_name": record.signer_name,
        "signed_at": record.signed_at.isoformat() if record.signed_at else None,
        "captured_at": record.captured_at.isoformat() if record.captured_at else None,
        "image_sha256": record.sha256,
        "image_file_size": record.file_size,
        "uncertain": record.uncertain,
    }


async def _observed_event_map(
    db: AsyncSession, archive_id: Any
) -> dict[tuple[str, str], SignatureEvent]:
    """本档案已有的签字观测事件，按（签字记录 id, 签名图哈希）索引。"""
    rows = (
        (
            await db.execute(
                select(SignatureEvent).where(
                    SignatureEvent.event_type == signature_chain.EVENT_SIGNATURE_OBSERVED,
                    SignatureEvent.archive_id == archive_id,
                )
            )
        )
        .scalars()
        .all()
    )
    return {
        (str(e.payload.get("sign_record_id")), str(e.payload.get("image_sha256"))): e
        for e in rows
        if e.payload.get("sign_record_id") and e.payload.get("image_sha256")
    }


def _sort_records(records: list[SignRecord]) -> list[SignRecord]:
    """按签字点固定顺序排（公司→部门→班组→上岗证；同点受教育人在前）。"""
    order = {level.value: i for i, level in enumerate(Level)}
    order[SIGN_LEVEL_WORK_CERT] = len(order)
    role_order = {"educatee": 0, "educator": 1, "manager": 2}
    return sorted(
        records,
        key=lambda r: (
            order.get(r.level_code, 99),
            role_order.get(r.sign_role, 9),
        ),
    )


async def freeze_archive(
    db: AsyncSession,
    archive: TrainingArchive,
    *,
    at: dt.datetime,
    settings: SafetySettings,
) -> FreezeResult | None:
    """固化一份刚归档的档案；已固化过（链上有归档冻结事件）直接跳过。

    任何异常由调用方吞掉记警告——固化失败不影响归档本身。
    """
    if not settings.freeze_enabled:
        return None
    frozen_already = (
        await db.execute(
            select(SignatureEvent.id)
            .where(
                SignatureEvent.event_type == signature_chain.EVENT_ARCHIVE_FROZEN,
                SignatureEvent.archive_id == archive.id,
            )
            .limit(1)
        )
    ).scalar_one_or_none()
    if frozen_already is not None:
        logger.info("safety 归档固化：档案已有冻结记录，跳过（%s）", archive.archive_no)
        return None

    records = await repository.list_sign_records(db, archive.id)
    captured = [
        r for r in records if r.status == SIGN_CAPTURED and r.sha256 and r.storage_key
    ]
    # 签字观测：新点落链，老点（如更正后重新归档的场景）复用既有事件哈希
    observed = await _observed_event_map(db, archive.id)
    new_events = 0
    event_by_record: list[tuple[SignRecord, str]] = []
    for record in _sort_records(captured):
        key = (str(record.id), str(record.sha256))
        known = observed.get(key)
        if known is None:
            event = await signature_chain.append_event(
                db,
                event_type=signature_chain.EVENT_SIGNATURE_OBSERVED,
                payload=_observed_payload(record),
                archive_id=archive.id,
            )
            event_hash = event.row_hash
            new_events += 1
        else:
            event_hash = known.row_hash
        event_by_record.append((record, event_hash))

    # 冻结 PDF：复用导出管线（归档态无预览页眉），追加取证页
    data = await collect_export_input(
        db, archive.id, exported_by=FREEZE_EXPORTER_NAME, exported_at=at
    )
    if data is None:
        logger.warning("safety 归档固化：档案装配不出导出素材（%s）", archive.archive_no)
        return None
    entries = [
        FreezeEvidenceEntry(
            point_label=PERSON_SIGN_FIELDS.get(
                (r.level_code, r.sign_role), f"{r.level_code}·{r.sign_role}"
            ),
            signer=r.signer_name or "",
            signed_at_text=(
                r.signed_at.astimezone(APP_TZ).strftime("%Y-%m-%d %H:%M")
                if r.signed_at
                else ""
            ),
            image_sha256=str(r.sha256),
            event_hash=event_hash,
        )
        for r, event_hash in event_by_record
    ]
    evidence = FreezeEvidence(
        frozen_at_text=at.astimezone(APP_TZ).strftime("%Y-%m-%d %H:%M"),
        entries=entries,
        chain_note=(
            "说明：本文件由三级安全培训档案系统在归档时点合成并固化。各签字点在平台文件"
            "存储中的签名图 SHA-256 与对应观测事件行哈希见上表；本文件的整体 SHA-256 与"
            "上述事件已记入平台固化事件链（只追加、逐行哈希相扣）。链头哈希由时间戳服务"
            "按日锚定（RFC3161），本文件的数字签名保证自签名时起内容未变。"
        ),
    )
    pdf = await run_in_threadpool(render_archive_pdf, data, evidence)
    signed_pdf, signature_info = await _sign_pdf(pdf)
    # 链里记的是最终落库文件（签名后）的哈希；降级不签时两者相同
    pdf_sha256 = hashlib.sha256(signed_pdf).hexdigest()
    storage_key = archive_pdf_storage_key(archive.id, pdf_sha256)
    if file_storage.read_object("safety", storage_key) is None:
        file_storage.store_object("safety", storage_key, signed_pdf, PDF_CONTENT_TYPE)

    frozen = await signature_chain.append_event(
        db,
        event_type=signature_chain.EVENT_ARCHIVE_FROZEN,
        payload={
            "archive_no": archive.archive_no,
            "pdf_sha256": pdf_sha256,
            "storage_key": storage_key,
            "pdf_bytes": len(signed_pdf),
            "signed": signature_info is not None,
            "signature": signature_info,
            "observed_event_hashes": [h for _, h in event_by_record],
            "frozen_at": at.isoformat(),
        },
        archive_id=archive.id,
    )
    logger.info(
        "safety 归档固化完成：%s（签名图 %d 点、新观测 %d 行、pdf %s、签名 %s）",
        archive.archive_no,
        len(entries),
        new_events,
        pdf_sha256[:16],
        "有" if signature_info is not None else "无（降级）",
    )
    return FreezeResult(
        pdf_sha256=pdf_sha256,
        storage_key=storage_key,
        signed=signature_info is not None,
        observed_events=new_events,
        frozen_row_hash=frozen.row_hash,
    )


# ── PAdES 自签（无 TSA 内嵌；证书自管自签） ──


def _generate_cert_sync() -> tuple[bytes, bytes]:
    """生成自管签名证书（RSA-2048、十年），返回（私钥 PEM, 证书 PEM）。"""
    import datetime as dt_inner

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    now = dt_inner.datetime.now(dt_inner.UTC)
    subject = x509.Name(
        [
            x509.NameAttribute(NameOID.COMMON_NAME, "安全培训档案固化证书"),
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, "三级安全培训档案"),
        ]
    )
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt_inner.timedelta(minutes=5))
        .not_valid_after(now + dt_inner.timedelta(days=_CERT_VALIDITY_DAYS))
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=True,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=False,
                crl_sign=False,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .sign(key, hashes.SHA256())
    )
    key_pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    return key_pem, cert.public_bytes(serialization.Encoding.PEM)


def _signer_from_pem(pem: bytes) -> tuple[Any, dict[str, Any]]:
    """拼着私钥＋证书的 PEM →（SimpleSigner, 事件里的签名信息）。"""
    from asn1crypto import keys as asn1_keys  # type: ignore[import-untyped]
    from asn1crypto import pem as asn1_pem
    from asn1crypto import x509 as asn1_x509
    from pyhanko.sign.signers import SimpleSigner
    from pyhanko_certvalidator.registry import SimpleCertificateStore

    key_der = cert_der = b""
    for type_name, _, der in asn1_pem.unarmor(pem, multiple=True):
        if type_name == "PRIVATE KEY":
            key_der = der
        elif type_name == "CERTIFICATE":
            cert_der = der
    if not key_der or not cert_der:
        raise ValueError("签名证书文件缺私钥或证书段")
    signing_key = asn1_keys.PrivateKeyInfo.load(key_der)
    signing_cert = asn1_x509.Certificate.load(cert_der)
    registry = SimpleCertificateStore()  # type: ignore[no-untyped-call]
    registry.register(signing_cert)
    validity = signing_cert["tbs_certificate"]["validity"]
    info = {
        "subject": signing_cert.subject.native.get("common_name", ""),
        "not_before": validity["not_before"].native.isoformat(),
        "not_after": validity["not_after"].native.isoformat(),
        "self_signed": True,
    }
    return (
        SimpleSigner(
            signing_cert=signing_cert, signing_key=signing_key, cert_registry=registry
        ),
        info,
    )


def _sign_pdf_sync(pdf: bytes) -> tuple[bytes, dict[str, Any] | None]:
    """用自管证书给 PDF 签名；证书不存在或损坏时自动生成。失败降级返回原文＋None。"""
    try:
        from pyhanko.pdf_utils.incremental_writer import IncrementalPdfFileWriter
        from pyhanko.sign import signers
        from pyhanko.sign.signers import PdfSignatureMetadata

        stored = file_storage.read_object("safety", SIGNER_OBJECT_KEY)
        signer = signature_info = None
        if stored is not None:
            try:
                signer, signature_info = _signer_from_pem(stored[0])
            except Exception as exc:  # noqa: BLE001 — 坏文件重新生成（自愈）
                logger.warning(
                    "safety 归档固化：签名证书文件损坏，重新生成：%s", exc
                )
        if signer is None:
            key_pem, cert_pem = _generate_cert_sync()
            file_storage.store_object(
                "safety", SIGNER_OBJECT_KEY, key_pem + cert_pem, "application/x-pem-file"
            )
            signer, signature_info = _signer_from_pem(key_pem + cert_pem)
        out = io.BytesIO()
        signers.sign_pdf(
            IncrementalPdfFileWriter(io.BytesIO(pdf)),
            signature_meta=PdfSignatureMetadata(
                field_name="ArchivalFreeze",
                reason="三级安全培训档案归档固化",
                location="三级安全培训档案系统",
            ),
            signer=signer,
            output=out,
            bytes_reserved=_BYTES_RESERVED,
        )
        return out.getvalue(), signature_info
    except Exception as exc:  # noqa: BLE001 — 签名不可用时降级为只留哈希链
        logger.warning("safety 归档固化：PAdES 签名不可用，降级不签名：%s", exc)
        return pdf, None


async def _sign_pdf(pdf: bytes) -> tuple[bytes, dict[str, Any] | None]:
    return await run_in_threadpool(_sign_pdf_sync, pdf)


# ── 每日时间戳锚定（scheduled.py 的锚定轮调这里） ──


def _token_of(content_info: ContentInfo) -> tuple[str, str]:
    """TSA 应答 →（gen_time ISO 文本, token base64）。"""
    # ContentInfo(signed_data) → encap_content_info(content_type=tst_info).content.parsed ＝ TSTInfo
    tst = content_info["content"]["encap_content_info"]["content"].parsed
    gen_time: dt.datetime = tst["gen_time"].native
    token_b64 = base64.b64encode(content_info.dump()).decode("ascii")
    return gen_time.isoformat(), token_b64


async def _request_timestamp(
    url: str, digest: bytes, *, stamper_factory: TimestamperFactory | None = None
) -> tuple[str, str] | None:
    """把摘要送 TSA 换 RFC3161 凭证；网络或应答异常返回 None（由调用方重试）。"""
    factory = stamper_factory or _default_timestamper
    try:
        stamper = factory(url)
        content_info = await stamper.async_timestamp(digest, "sha256")
        return _token_of(content_info)
    except Exception as exc:  # noqa: BLE001 — TSA 不可达当日重试
        logger.warning("safety 每日锚定：TSA 请求失败（%s）：%s", url, exc)
        return None


async def run_daily_anchor(
    sessions: SessionFactory,
    *,
    settings: SafetySettings,
    stamper_factory: TimestamperFactory | None = None,
) -> bool:
    """把当前链头哈希锚定一次：落 day_anchored 事件并提交。

    成功 True；TSA 失败 False——调用方（锚定轮）不写已跑标记，当天下一轮重试。
    锚定的是「当时」的链头：当天之后新增的事件由次日的锚定覆盖。
    """
    async with sessions() as db:
        head = await signature_chain.chain_head(db)
    token = await _request_timestamp(
        settings.freeze_tsa_url, bytes.fromhex(head), stamper_factory=stamper_factory
    )
    if token is None:
        return False
    gen_time, token_b64 = token
    async with sessions() as db:
        await signature_chain.append_event(
            db,
            event_type=signature_chain.EVENT_DAY_ANCHORED,
            payload={
                "anchored_hash": head,
                "tsa_url": settings.freeze_tsa_url,
                "gen_time": gen_time,
                "token_sha256": hashlib.sha256(token_b64.encode("ascii")).hexdigest(),
                "token_b64": token_b64,
            },
        )
        await db.commit()
    logger.info(
        "safety 每日锚定完成：链头 %s…（gen_time=%s）", head[:16], gen_time
    )
    return True


# ── 验收自查：走链＋核对存储文件＋验签 ──


@dataclass(slots=True)
class FreezeCheckReport:
    """verify_archive_freeze 的结果。"""

    archive_no: str
    chain_total: int
    chain_ok: bool
    chain_broken_seq: int | None
    frozen_found: bool
    pdf_stored: bool
    pdf_hash_match: bool
    signature_valid: bool | None  # None＝冻结时未签名
    reason: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "archive_no": self.archive_no,
            "chain_total": self.chain_total,
            "chain_ok": self.chain_ok,
            "chain_broken_seq": self.chain_broken_seq,
            "frozen_found": self.frozen_found,
            "pdf_stored": self.pdf_stored,
            "pdf_hash_match": self.pdf_hash_match,
            "signature_valid": self.signature_valid,
            "reason": self.reason,
        }


def _check_signature_sync(pdf_bytes: bytes) -> tuple[bool | None, str]:
    """验冻结 PDF 里嵌入的数字签名（自签证书当信任根）。未嵌入返回 None。"""
    try:
        from pyhanko.pdf_utils.reader import PdfFileReader
        from pyhanko.sign.validation import validate_pdf_signature
        from pyhanko_certvalidator import ValidationContext

        embedded = list(PdfFileReader(io.BytesIO(pdf_bytes)).embedded_signatures)
        if not embedded:
            return None, "PDF 未嵌入数字签名"
        context = ValidationContext(
            trust_roots=[embedded[0].signer_cert], allow_fetching=False
        )
        status = validate_pdf_signature(embedded[0], signer_validation_context=context)
        return bool(status.valid), status.summary() or ""
    except Exception as exc:  # noqa: BLE001 — 验签环境问题按验签失败报
        return False, f"验签失败：{exc}"


async def verify_archive_freeze(
    db: AsyncSession, archive_id: Any
) -> FreezeCheckReport:
    """对一份档案做固化自查：链完整、冻结事件在、存储文件哈希一致、签名可验。"""
    archive = await repository.get_archive(db, archive_id)
    if archive is None:
        return FreezeCheckReport(
            archive_no="",
            chain_total=0,
            chain_ok=False,
            chain_broken_seq=None,
            frozen_found=False,
            pdf_stored=False,
            pdf_hash_match=False,
            signature_valid=None,
            reason="档案不存在",
        )
    chain = await signature_chain.verify_chain(db)
    frozen = (
        (
            await db.execute(
                select(SignatureEvent)
                .where(
                    SignatureEvent.event_type == signature_chain.EVENT_ARCHIVE_FROZEN,
                    SignatureEvent.archive_id == archive_id,
                )
                .order_by(SignatureEvent.seq.desc())
                .limit(1)
            )
        )
        .scalars()
        .first()
    )
    if frozen is None:
        return FreezeCheckReport(
            archive_no=archive.archive_no,
            chain_total=chain.total,
            chain_ok=chain.ok,
            chain_broken_seq=chain.broken_seq,
            frozen_found=False,
            pdf_stored=False,
            pdf_hash_match=False,
            signature_valid=None,
            reason="链上没有本档案的冻结事件",
        )
    payload: Mapping[str, Any] = frozen.payload
    stored = file_storage.read_object("safety", str(payload.get("storage_key")))
    stored_bytes = stored[0] if stored is not None else None
    pdf_stored = stored_bytes is not None
    pdf_hash_match = (
        stored_bytes is not None
        and hashlib.sha256(stored_bytes).hexdigest() == payload.get("pdf_sha256")
    )
    if stored_bytes is not None and not pdf_hash_match:
        reason = "存储文件哈希与冻结事件不一致（文件被改）"
    elif pdf_hash_match and stored_bytes is not None and payload.get("signed"):
        signature_valid, summary = await run_in_threadpool(
            _check_signature_sync, stored_bytes
        )
        reason = summary
    elif pdf_hash_match:
        signature_valid = None
        reason = "冻结时未签名（降级），哈希链一致"
    else:
        signature_valid = None
        reason = "冻结 PDF 读不到" if stored_bytes is None else ""
    return FreezeCheckReport(
        archive_no=archive.archive_no,
        chain_total=chain.total,
        chain_ok=chain.ok,
        chain_broken_seq=chain.broken_seq,
        frozen_found=True,
        pdf_stored=pdf_stored,
        pdf_hash_match=bool(pdf_hash_match),
        signature_valid=signature_valid,
        reason=reason,
    )
