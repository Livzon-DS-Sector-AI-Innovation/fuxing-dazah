"""每日时间戳锚定：到点判断、day_anchored 事件与已跑标记、TSA 失败重试。

TSA 用 pyHanko 的 DummyTimeStamper（离线签出合法 RFC3161 应答），经工厂注入。
"""

from __future__ import annotations

import base64
import datetime as dt
from typing import Any

from asn1crypto import cms as asn1_cms  # type: ignore[import-untyped]
from asn1crypto import keys as asn1_keys
from asn1crypto import x509 as asn1_x509
from cryptography import x509 as crypto_x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.time import APP_TZ
from app.modules.safety.models import SignatureEvent
from app.modules.safety.scheduled import run_scheduled_freeze_anchor
from app.modules.safety.service.archive_freeze import run_daily_anchor
from app.modules.safety.service.signature_chain import (
    EVENT_DAY_ANCHORED,
    append_event,
    chain_head,
    verify_chain,
)
from app.modules.safety.service.transit_sync import SessionFactory

TSA_URL = "https://tsa.example/tsr"
ANCHOR_AT = dt.datetime(2026, 12, 16, 23, 50, tzinfo=APP_TZ)
UTC_ANCHOR_AT = ANCHOR_AT.astimezone(dt.UTC)


def _dummy_tsa_factory(fixed_dt: dt.datetime) -> Any:
    """造一个离线 TSA 工厂：DummyTimeStamper 用自签证书按固定时刻签 token。"""
    from pyhanko.sign.timestamps.dummy_client import DummyTimeStamper

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = crypto_x509.Name([crypto_x509.NameAttribute(NameOID.COMMON_NAME, "锚定测试TSA")])
    now = dt.datetime.now(dt.UTC)
    cert = (
        crypto_x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(20261216)
        .not_valid_before(now - dt.timedelta(days=1))
        .not_valid_after(now + dt.timedelta(days=365))
        .sign(key, hashes.SHA256())
    )
    tsa_cert = asn1_x509.Certificate.load(cert.public_bytes(serialization.Encoding.DER))
    key_der = key.private_bytes(
        serialization.Encoding.DER,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    tsa_key = asn1_keys.PrivateKeyInfo.load(key_der)

    def factory(url: str) -> Any:
        assert url == TSA_URL
        return DummyTimeStamper(tsa_cert=tsa_cert, tsa_key=tsa_key, fixed_dt=fixed_dt)

    return factory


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


async def test_anchor_skipped_when_disabled_or_before_due(
    db_session: AsyncSession, shared_session_factory: SessionFactory
) -> None:
    from app.modules.safety import repository

    # 默认：固化开着但 TSA 地址没配 → 不出网、不落事件
    early_clock = dt.datetime(2026, 12, 16, 8, 0, tzinfo=APP_TZ)
    await run_scheduled_freeze_anchor(sessions=shared_session_factory, clock=lambda: early_clock)
    assert await _events(db_session, EVENT_DAY_ANCHORED) == []

    # 配了地址但没到点
    await repository.upsert_raw_settings(db_session, {"sign.freeze_tsa_url": TSA_URL})
    await db_session.flush()
    await run_scheduled_freeze_anchor(
        sessions=shared_session_factory,
        clock=lambda: early_clock,
        stamper_factory=_dummy_tsa_factory(UTC_ANCHOR_AT),
    )
    assert await _events(db_session, EVENT_DAY_ANCHORED) == []


async def test_anchor_appends_event_and_marks_run(
    db_session: AsyncSession, shared_session_factory: SessionFactory
) -> None:
    from app.modules.safety import repository
    from app.modules.safety.service.config import load_settings

    await repository.upsert_raw_settings(db_session, {"sign.freeze_tsa_url": TSA_URL})
    await db_session.flush()
    seeded = await append_event(
        db_session, event_type="signature_observed", payload={"n": 0}
    )
    await db_session.flush()

    await run_scheduled_freeze_anchor(
        sessions=shared_session_factory,
        clock=lambda: ANCHOR_AT,
        stamper_factory=_dummy_tsa_factory(UTC_ANCHOR_AT),
    )
    anchored = await _events(db_session, EVENT_DAY_ANCHORED)
    assert len(anchored) == 1
    payload = anchored[0].payload
    assert payload["anchored_hash"] == seeded.row_hash
    assert payload["tsa_url"] == TSA_URL
    token = asn1_cms.ContentInfo.load(base64.b64decode(payload["token_b64"]))
    tst = token["content"]["encap_content_info"]["content"].parsed
    gen_time: dt.datetime = tst["gen_time"].native
    assert gen_time.date() == ANCHOR_AT.date()
    imprint = tst["message_imprint"]["hashed_message"].native
    assert imprint == bytes.fromhex(seeded.row_hash)

    settings = await load_settings(db_session)
    assert settings.freeze_last_run_date == ANCHOR_AT.date().isoformat()

    # 同一天再跑：已跑标记拦住，不再追加（到点判断过了也拦）
    await run_scheduled_freeze_anchor(
        sessions=shared_session_factory,
        clock=lambda: ANCHOR_AT,
        stamper_factory=_dummy_tsa_factory(UTC_ANCHOR_AT),
    )
    assert len(await _events(db_session, EVENT_DAY_ANCHORED)) == 1


async def test_anchor_retries_when_tsa_fails(
    db_session: AsyncSession, shared_session_factory: SessionFactory
) -> None:
    from app.modules.safety import repository
    from app.modules.safety.service.config import load_settings

    await repository.upsert_raw_settings(db_session, {"sign.freeze_tsa_url": TSA_URL})
    await db_session.flush()

    def broken_factory(url: str) -> Any:
        raise OSError("TSA 不可达")

    settings = await load_settings(db_session)
    assert not await run_daily_anchor(
        shared_session_factory, settings=settings, stamper_factory=broken_factory
    )
    assert await _events(db_session, EVENT_DAY_ANCHORED) == []
    # 失败不写已跑标记 → 下轮（好工厂）重试成功
    assert settings.freeze_last_run_date == ""
    assert await run_daily_anchor(
        shared_session_factory,
        settings=settings,
        stamper_factory=_dummy_tsa_factory(UTC_ANCHOR_AT),
    )
    assert len(await _events(db_session, EVENT_DAY_ANCHORED)) == 1


async def test_anchor_anchors_current_head(
    db_session: AsyncSession, shared_session_factory: SessionFactory
) -> None:
    """锚定的永远是「当时」的链头；锚定事件自己把链拉长，链验证依旧闭合。"""
    from app.modules.safety import repository
    from app.modules.safety.service.config import load_settings

    await repository.upsert_raw_settings(db_session, {"sign.freeze_tsa_url": TSA_URL})
    await db_session.flush()
    await append_event(db_session, event_type="signature_observed", payload={"n": 1})
    await db_session.flush()
    head = await chain_head(db_session)

    settings = await load_settings(db_session)
    assert await run_daily_anchor(
        shared_session_factory,
        settings=settings,
        stamper_factory=_dummy_tsa_factory(UTC_ANCHOR_AT),
    )
    anchored = await _events(db_session, EVENT_DAY_ANCHORED)
    assert anchored[0].payload["anchored_hash"] == head
    assert (await verify_chain(db_session)).ok


async def test_anchor_settings_defaults(db_session: AsyncSession) -> None:
    """固化默认开、TSA 默认空——不显式配置就不会出网。"""
    from app.modules.safety.service.config import load_settings

    settings = await load_settings(db_session)
    assert settings.freeze_enabled is True
    assert settings.freeze_tsa_url == ""
