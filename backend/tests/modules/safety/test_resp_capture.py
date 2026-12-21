"""责任书取证轮（service/resp_capture.py）：下载存图、三道校验、退回、放行与固化衔接。

一人一行一个签字点：修改人≠应签人标「不一致」；判为输入签字先清远端签字字段
（平台对行的唯一写入例外）再落退回留痕与退回卡；行内附件被换兜底标「不一致」；
重签是新 token，重新取证。飞书用内存假件（FakeBitable）站在 HTTP 边界上模拟——
签字模拟复用既有 fake.sign_record（写签字字段值＋修改人＋最后更新时间，支持指定
签名人；读行按接口形状返回签字与附件字段），签名图用程序合成的粗/细笔画 PNG
（同 test_sign_capture 的 signature_png 思路：粗笔画过阈值判定为输入签字）。
"""

from __future__ import annotations

import hashlib
import io
import json
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fpdf import FPDF
from PIL import Image, ImageDraw
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import file_storage
from app.core.exceptions import AppException
from app.core.time import APP_TZ
from app.modules.safety.constants import (
    CARD_RESP_RETURNED,
    RESP_FIELD_ATTACHMENT,
    RESP_FIELD_SIGNATURE,
    RESP_STATUS_CAPTURED,
    RESP_STATUS_FROZEN,
    RESP_STATUS_INCONSISTENT,
    RESP_STATUS_PENDING_SIGN,
)
from app.modules.safety.feishu.bitable_client import BitableClient
from app.modules.safety.models import (
    CardDelivery,
    RespReturn,
    RespSignature,
    RespTask,
    RespTemplate,
    SignatureEvent,
)
from app.modules.safety.repository import (
    find_card_delivery_by_dedupe_key,
    upsert_raw_settings,
)
from app.modules.safety.service import resp_capture, resp_flow, resp_templates
from app.modules.safety.service.card_sender import CardSender
from app.modules.safety.service.config import SafetySettings, load_settings
from app.modules.safety.service.dispatcher import Dispatcher
from app.modules.safety.service.outbox import resp_returned_card_key
from tests.modules.safety.conftest import SessionFactory, unique_tag
from tests.modules.safety.fake_bitable import FakeBitable
from tests.modules.safety.fake_feishu import FakeFeishu
from tests.modules.safety.test_card_events import RecordingProcessor
from tests.modules.safety.test_dispatcher import DUE_AT, StubSender, idle_transit
from tests.modules.safety.test_resp_access import scheme_ready
from tests.modules.safety.test_resp_flow import (
    AT,
    make_task_with_signatures,
    make_template,
)

#: fake.sign_record 缺省写入的最后更新时间（毫秒），取证按它落 signed_at
SIGNED_AT_MS = 1796717912000


def signature_png(stroke_width: int) -> bytes:
    """合成一张签名图：一横两竖，透明底（粗笔画可过输入签字阈值判定）。"""
    img = Image.new("LA", (240, 120), (0, 0))
    draw = ImageDraw.Draw(img)
    draw.line([(20, 60), (220, 60)], fill=(255, 255), width=stroke_width)
    draw.line([(60, 20), (60, 100)], fill=(255, 255), width=stroke_width)
    draw.line([(160, 20), (160, 100)], fill=(255, 255), width=stroke_width)
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


async def _no_sleep(_seconds: float) -> None:
    return None


def _template_pdf() -> bytes:
    """一页真 PDF（fpdf2 生成）：固化步要在它上面追加签署取证页。"""
    pdf = FPDF()
    pdf.add_page()
    pdf.set_font("Helvetica", size=12)
    pdf.cell(text="safety responsibility agreement")
    return bytes(pdf.output())


async def _scene(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    operator: Any,
    *,
    enabled: bool = True,
    template_data: bytes | None = None,
) -> tuple[FakeBitable, BitableClient, SafetySettings, RespTemplate, RespTask, list[RespSignature]]:
    """责任书方案就绪＋一条已建行、待签的签署记录（开关默认打开）。

    template_data 给定时用真 PDF 字节传模板（固化步要读模板原字节拼取证页，
    建行用的假字节过不了 pyHanko 的读取）。
    """
    fake = FakeBitable()
    client, settings = await scheme_ready(db_session, fake)
    if enabled:
        await upsert_raw_settings(db_session, {"resp.enabled": "true"})
        settings = await load_settings(db_session)
    if template_data is None:
        template = await make_template(db_session, operator)
    else:
        template = await resp_templates.upload_template(
            db_session,
            name=f"安全生产责任书{unique_tag()}",
            data=template_data,
            operator_id=operator.id,
        )
    _task, signatures = await make_task_with_signatures(
        db_session, template, operator, users=("u_emp",)
    )
    if enabled:
        stats = await resp_flow.build_resp_rows(
            shared_session_factory, client, settings, clock=lambda: AT, sleeper=_no_sleep
        )
        assert (stats.rows_built, stats.cards_queued) == (1, 1)
    return fake, client, settings, template, _task, signatures


def _sign(
    fake: FakeBitable,
    settings: SafetySettings,
    signature: RespSignature,
    *,
    png: bytes,
    signer_id: str = "u_emp",
    signer_name: str = "张0",
    updated_at_ms: int = SIGNED_AT_MS,
) -> None:
    """当事人在责任书签字表那一行上签了字（写签字字段＋修改人＋最后更新时间）。"""
    fake.sign_record(
        settings.resp_base_app_token,
        settings.resp_table_id,
        signature.bitable_record_id or "",
        png=png,
        signer_id=signer_id,
        signer_name=signer_name,
        updated_at_ms=updated_at_ms,
    )


async def _capture(
    shared_session_factory: SessionFactory,
    client: BitableClient,
    settings: SafetySettings,
) -> resp_capture.RespCaptureStats:
    return await resp_capture.capture_resp_signatures(
        shared_session_factory, client, settings, clock=lambda: AT, sleeper=_no_sleep
    )


async def _row(db_session: AsyncSession, signature: RespSignature) -> RespSignature:
    await db_session.refresh(signature)
    return signature


def _expected_signed_at() -> datetime:
    return datetime.fromtimestamp(SIGNED_AT_MS / 1000, tz=APP_TZ)


# ── 手写样：通过 ──


async def test_handwritten_captures_stores_image_event_and_turns_card_green(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    operator: Any,
    patch_cards: Any,
    storage_root: Path,
) -> None:
    fake, client, settings, template, task, signatures = await _scene(
        db_session, shared_session_factory, operator
    )
    signature = signatures[0]
    # 签署卡先送达本人（原地更新要有这张已发的卡）
    im = FakeFeishu()
    card_client = patch_cards(im)
    await upsert_raw_settings(db_session, {"push.enabled": "true"})
    sent = await CardSender(shared_session_factory, cards=card_client, clock=lambda: AT).run()
    assert sent.sent == 1

    png = signature_png(3)
    _sign(fake, settings, signature, png=png, signer_id="u_emp", signer_name="张0")

    stats = await _capture(shared_session_factory, client, settings)

    assert (stats.captured, stats.returned, stats.mismatched, stats.errors) == (1, 0, 0, 0)
    row = await _row(db_session, signature)
    assert row.status == RESP_STATUS_CAPTURED
    assert row.signature_sha256 == hashlib.sha256(png).hexdigest()
    assert row.signature_size == len(png)
    assert row.signature_storage_key == f"resp_signatures/{row.id}/{row.signature_file_token}.png"
    assert row.signer_user_id == "u_emp"
    assert row.signer_name == "张0"
    assert row.signed_at == _expected_signed_at()
    assert row.captured_at == AT
    # 签名图落存储：字节一致
    stored = file_storage.read_object("safety", row.signature_storage_key or "")
    assert stored is not None and stored[0] == png

    # 观测事件：六个键都进 payload（哈希齐、时间与快照一致）
    events = (
        await db_session.execute(
            select(SignatureEvent).where(SignatureEvent.event_type == "resp_signature_observed")
        )
    ).scalars().all()
    [event] = [e for e in events if e.payload.get("resp_no") == signature.resp_no]
    assert event.payload["signature_sha256"] == hashlib.sha256(png).hexdigest()
    assert event.payload["signer_user_id"] == "u_emp"
    assert event.payload["signed_at"] == _expected_signed_at().isoformat()
    assert event.payload["attachment_sha256"] == template.sha256
    assert event.payload["template_sha256"] == task.template_sha256

    # 绿卡原地更新：按钮消失、变「已签署（时间）」
    message_id = im.message_id_for("u_emp")
    updates = im.messages[message_id]["updates"]
    assert len(updates) == 1
    text = json.dumps(updates[0], ensure_ascii=False)
    assert "已签署" in text
    assert "平台已取证" in text
    assert _expected_signed_at().strftime("%Y-%m-%d %H:%M") in text
    assert "去签署" not in text
    # 同一条签名不重复处理：第二轮没有新取证、也不重复更新卡
    again = await _capture(shared_session_factory, client, settings)
    assert again.captured == 0
    assert im.calls("update_message") == 1


# ── 输入签字样：判定退回 ──


async def test_typed_signature_is_cleared_returned_and_carded(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    operator: Any,
    patch_cards: Any,
    storage_root: Path,
) -> None:
    fake, client, settings, template, task, signatures = await _scene(
        db_session, shared_session_factory, operator
    )
    signature = signatures[0]
    im = FakeFeishu()
    card_client = patch_cards(im)
    await upsert_raw_settings(db_session, {"push.enabled": "true"})
    await CardSender(shared_session_factory, cards=card_client, clock=lambda: AT).run()

    typed_png = signature_png(14)  # 粗印刷体：阈值 5.8 之上
    _sign(fake, settings, signature, png=typed_png)

    stats = await _capture(shared_session_factory, client, settings)

    assert (stats.returned, stats.captured, stats.mismatched) == (1, 0, 0)
    row = await _row(db_session, signature)
    assert row.status == RESP_STATUS_PENDING_SIGN  # 回待签
    assert row.return_count == 1
    assert row.last_returned_at == AT
    assert row.signature_file_token  # 护栏记下这条被退回的签名
    assert row.signature_storage_key is None  # 正式签名图不算数
    assert row.signature_sha256 is None
    # 飞书侧签字字段已清空（平台对行的唯一写入例外）
    resp_row = await client.get_record(
        settings.resp_base_app_token, settings.resp_table_id, row.bitable_record_id or ""
    )
    assert RESP_FIELD_SIGNATURE not in (resp_row.get("fields") or {})
    # 退回留痕：被清除的图与判定依据都在
    returns = (
        (
            await db_session.execute(
                select(RespReturn).where(RespReturn.signature_id == signature.id)
            )
        )
        .scalars()
        .all()
    )
    assert len(returns) == 1
    kept = file_storage.read_object("safety", returns[0].removed_storage_key or "")
    assert kept is not None and kept[0] == typed_png
    assert returns[0].removed_sha256 == hashlib.sha256(typed_png).hexdigest()
    assert "stroke_width" in (returns[0].features or {})
    # 退回卡已排：第 1 次退回的版次，收件人在入队时就定好
    delivery = await find_card_delivery_by_dedupe_key(
        db_session, resp_returned_card_key(signature.id, 1)
    )
    assert delivery is not None and delivery.card_type == CARD_RESP_RETURNED
    assert (delivery.payload or {}).get("record_id") == row.bitable_record_id
    assert "输入签字" in str((delivery.payload or {}).get("reason"))
    assert delivery.recipient_feishu_user_id == "u_emp"
    # 发卡：退回卡送达本人，文案要求手写重签＋升级提示，深链直达同一行
    send = await CardSender(shared_session_factory, cards=card_client, clock=lambda: AT).run()
    assert send.sent == 1
    text = json.dumps(im.sent_cards("u_emp")[-1], ensure_ascii=False)
    assert "请重签" in text
    assert "本人手写签名" in text
    assert "如页面提示不支持，请先升级飞书" in text
    assert row.bitable_record_id is not None and row.bitable_record_id in text
    # 同一条签名不重复处理
    again = await _capture(shared_session_factory, client, settings)
    assert again.returned == 0


async def test_typed_returns_stop_at_limit(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    operator: Any,
    storage_root: Path,
) -> None:
    fake, client, settings, _template, _task, signatures = await _scene(
        db_session, shared_session_factory, operator
    )
    signature = signatures[0]
    for round_no in range(3):  # 上限 3：每次都签输入签字（每次是新 token）
        _sign(
            fake,
            settings,
            signature,
            png=signature_png(14),
            updated_at_ms=SIGNED_AT_MS + round_no * 60_000,
        )
        stats = await _capture(shared_session_factory, client, settings)
        # 前两轮退回；第 3 轮只标不一致、不再退回
        if round_no < 2:
            assert stats.returned == 1
        else:
            assert (stats.returned, stats.mismatched) == (0, 1)

    row = await _row(db_session, signature)
    assert row.return_count == 3
    assert row.status == RESP_STATUS_INCONSISTENT  # 达上限：不再退回，标不一致
    # 三轮共 2 张退回卡（第 3 次退回不发卡）；各是各的版次
    first = await find_card_delivery_by_dedupe_key(db_session, resp_returned_card_key(signature.id, 1))
    second = await find_card_delivery_by_dedupe_key(db_session, resp_returned_card_key(signature.id, 2))
    third = await find_card_delivery_by_dedupe_key(db_session, resp_returned_card_key(signature.id, 3))
    assert first is not None and second is not None and third is None
    # 每一轮退回留痕都在
    returns = (
        (
            await db_session.execute(
                select(RespReturn).where(RespReturn.signature_id == signature.id)
            )
        )
        .scalars()
        .all()
    )
    assert len(returns) == 3


# ── 替签样 ──


async def test_signed_by_someone_else_is_flagged(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    operator: Any,
    storage_root: Path,
) -> None:
    fake, client, settings, _template, _task, signatures = await _scene(
        db_session, shared_session_factory, operator
    )
    signature = signatures[0]
    png = signature_png(3)
    _sign(fake, settings, signature, png=png, signer_id="u_other", signer_name="李四")

    stats = await _capture(shared_session_factory, client, settings)

    assert stats.mismatched == 1
    row = await _row(db_session, signature)
    assert row.status == RESP_STATUS_INCONSISTENT
    assert "替签" in (row.error or "")
    assert row.signer_user_id == "u_other"
    assert row.signature_sha256 == hashlib.sha256(png).hexdigest()  # 现场留证
    # 平台不动这一行：签名还在
    resp_row = await client.get_record(
        settings.resp_base_app_token, settings.resp_table_id, row.bitable_record_id or ""
    )
    assert RESP_FIELD_SIGNATURE in (resp_row.get("fields") or {})
    # 同一条签名不重复标：第二轮不算进展
    again = await _capture(shared_session_factory, client, settings)
    assert again.mismatched == 0


# ── 换附件样 ──


async def test_swapped_attachment_is_flagged(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    operator: Any,
    storage_root: Path,
) -> None:
    fake, client, settings, _template, _task, signatures = await _scene(
        db_session, shared_session_factory, operator
    )
    signature = signatures[0]
    _sign(fake, settings, signature, png=signature_png(3), signer_id="u_emp")
    # 行内责任书文件被换成别的附件（field_perm 已关编辑，正常不可能；兜底要兜得住）
    fake.tables[settings.resp_table_id]["records"][signature.bitable_record_id or ""][
        RESP_FIELD_ATTACHMENT
    ] = [{"file_token": "fil9999999"}]

    stats = await _capture(shared_session_factory, client, settings)

    assert stats.mismatched == 1
    row = await _row(db_session, signature)
    assert row.status == RESP_STATUS_INCONSISTENT
    assert "附件" in (row.error or "")


# ── 重签识别 ──


async def test_resign_with_new_token_is_recaptured(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    operator: Any,
    storage_root: Path,
) -> None:
    fake, client, settings, _template, _task, signatures = await _scene(
        db_session, shared_session_factory, operator
    )
    signature = signatures[0]
    # 第一轮：输入签字被退回
    _sign(fake, settings, signature, png=signature_png(14), updated_at_ms=SIGNED_AT_MS)
    first = await _capture(shared_session_factory, client, settings)
    assert first.returned == 1
    # 第二轮：本人手写重签（新 token）→ 重新取证通过，退回次数保留
    png = signature_png(3)
    _sign(
        fake,
        settings,
        signature,
        png=png,
        updated_at_ms=SIGNED_AT_MS + 60_000,
    )

    stats = await _capture(shared_session_factory, client, settings)

    assert stats.captured == 1
    row = await _row(db_session, signature)
    assert row.status == RESP_STATUS_CAPTURED
    assert row.return_count == 1  # 历史保留
    assert row.signature_sha256 == hashlib.sha256(png).hexdigest()
    assert row.signed_at == datetime.fromtimestamp(
        (SIGNED_AT_MS + 60_000) / 1000, tz=APP_TZ
    )


# ── 传输失败熔断 ──


async def test_transport_failure_trips_the_breaker(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    operator: Any,
    storage_root: Path,
) -> None:
    fake, client, settings, _template, _task, signatures = await _scene(
        db_session, shared_session_factory, operator
    )
    signature = signatures[0]
    _sign(fake, settings, signature, png=signature_png(3), signer_id="u_emp")
    fake.fail_transport("get_record", times=3)  # 客户端试满三次后放弃

    stats = await _capture(shared_session_factory, client, settings)

    assert stats.breaker_tripped is True
    assert stats.captured == 0
    row = await _row(db_session, signature)
    assert row.status == RESP_STATUS_PENDING_SIGN  # 状态不推进，下一轮原样重试

    # 网络恢复后下一轮走完全程
    stats = await _capture(shared_session_factory, client, settings)
    assert stats.captured == 1


# ── 调度器两步：取证与固化 ──


async def test_dispatcher_capture_and_freeze_steps(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    operator: Any,
    storage_root: Path,
) -> None:
    """resp_enabled 关着时两步都空转；打开后同一轮取证并固化。"""
    fake, client, settings, _template, _task, signatures = await _scene(
        db_session, shared_session_factory, operator, enabled=False, template_data=_template_pdf()
    )
    signature = signatures[0]
    dispatcher = Dispatcher(
        shared_session_factory,
        processor=RecordingProcessor(),
        sender=StubSender(),
        transit=idle_transit(),
        resp=client,
        clock=lambda: DUE_AT,
    )

    off = await dispatcher.run()

    assert (off.resp_captured, off.resp_frozen, off.resp_freeze_failed) == (0, 0, 0)
    assert fake.calls("get_record") == 0  # 开关关着：取证一步一个请求都不发
    await db_session.refresh(signature)
    assert signature.status == "待建行"  # 建行步也没动

    await upsert_raw_settings(db_session, {"resp.enabled": "true"})
    await dispatcher.run()  # 第一轮：把行建出来（还没签字，取证无事可做）
    await db_session.refresh(signature)
    assert signature.status == RESP_STATUS_PENDING_SIGN

    _sign(fake, settings, signature, png=signature_png(3), signer_id="u_emp")
    on = await dispatcher.run()

    assert (on.resp_captured, on.resp_frozen, on.resp_freeze_failed) == (1, 1, 0)
    await db_session.refresh(signature)
    assert signature.status == RESP_STATUS_FROZEN  # 取证与固化同轮生效
    assert signature.frozen_sha256 is not None
    assert signature.frozen_pdf_key is not None
    stored = file_storage.read_object("safety", signature.frozen_pdf_key)
    assert stored is not None
    assert hashlib.sha256(stored[0]).hexdigest() == signature.frozen_sha256


# ── 人工审核层：台账看签名缩略图后人工退回 ──


async def test_manual_review_return_clears_signature_flips_card_and_requires_resign(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    operator: Any,
    patch_cards: Any,
    storage_root: Path,
) -> None:
    fake, client, settings, template, task, signatures = await _scene(
        db_session, shared_session_factory, operator, template_data=_template_pdf()
    )
    signature = signatures[0]
    im = FakeFeishu()
    card_client = patch_cards(im)
    await upsert_raw_settings(db_session, {"push.enabled": "true"})
    sent = await CardSender(shared_session_factory, cards=card_client, clock=lambda: AT).run()
    assert sent.sent == 1

    png = signature_png(4)
    _sign(fake, settings, signature, png=png, signer_id="u_emp", signer_name="张0")
    stats = await _capture(shared_session_factory, client, settings)
    assert stats.captured == 1
    green_message_id = im.message_id_for("u_emp")

    stored = await resp_capture.manual_return(
        shared_session_factory,
        client,
        settings,
        signature.id,
        reason="签名与本人手写不符",
        at=AT + timedelta(minutes=5),
    )

    assert stored.status == RESP_STATUS_PENDING_SIGN
    # 「清除签字记录」：当前有效签字证据清空，被退回的那张归档进退回留痕
    assert stored.signature_storage_key is None
    assert stored.signature_sha256 is None
    assert stored.signature_size is None
    assert stored.signature_file_token is not None  # 记下被退回的 token，重签新 token 才算新
    assert stored.return_count == 1
    returns = (
        await db_session.execute(select(RespReturn).where(RespReturn.signature_id == signature.id))
    ).scalars().all()
    assert len(returns) == 1
    assert returns[0].reason.startswith("人工审核退回")
    assert returns[0].removed_sha256 == hashlib.sha256(png).hexdigest()
    # 远端签字字段已清（平台对行的唯一写入例外）
    resp_row = fake.tables[settings.resp_table_id]["records"][signature.bitable_record_id]
    assert RESP_FIELD_SIGNATURE not in (resp_row.get("fields") or {})
    # 退回卡入队（本次退回一张，edition=1）
    returned = (
        await db_session.execute(
            select(CardDelivery).where(
                CardDelivery.card_type == CARD_RESP_RETURNED,
                CardDelivery.is_deleted.is_(False),
            )
        )
    ).scalars().all()
    assert len(returned) == 1
    # 已送达的绿卡被原地翻成退回卡
    updates = im.messages[green_message_id]["updates"]
    assert len(updates) == 2  # 第一次：取证绿卡；第二次：翻成退回卡
    latest = json.dumps(updates[-1], ensure_ascii=False)
    assert "请重签" in latest
    assert "人工审核退回" in latest
    # 退回不落哈希链（链上只有观测与固化两类 resp 事件）
    events = (
        await db_session.execute(
            select(SignatureEvent).where(
                SignatureEvent.event_type.in_(("resp_signature_observed", "resp_frozen"))
            )
        )
    ).scalars().all()
    assert all(e.payload.get("resp_no") != signature.resp_no for e in events if e.event_type == "resp_frozen")


async def test_manual_return_rejects_records_that_are_not_captured(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    operator: Any,
) -> None:
    fake, client, settings, template, task, signatures = await _scene(
        db_session, shared_session_factory, operator
    )
    pending = signatures[0]
    with pytest.raises(AppException) as exc_info:
        await resp_capture.manual_return(
            shared_session_factory,
            client,
            settings,
            pending.id,
            reason="未签记录走作废",
            at=AT,
        )
    assert exc_info.value.status_code == 400


async def test_manual_return_stops_at_limit(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    operator: Any,
    patch_cards: Any,
) -> None:
    fake, client, settings, template, task, signatures = await _scene(
        db_session, shared_session_factory, operator, template_data=_template_pdf()
    )
    signature = signatures[0]
    im = FakeFeishu()
    patch_cards(im)
    await upsert_raw_settings(db_session, {"push.enabled": "true"})
    cards_client = patch_cards(im)
    await CardSender(shared_session_factory, cards=cards_client, clock=lambda: AT).run()
    png = signature_png(4)
    _sign(fake, settings, signature, png=png)
    await _capture(shared_session_factory, client, settings)
    # 预置：已退回过上限-1 次
    await db_session.execute(
        update(RespSignature)
        .where(RespSignature.id == signature.id)
        .values(return_count=settings.sign_max_returns - 1)
    )
    await db_session.flush()

    with pytest.raises(AppException) as exc_info:
        await resp_capture.manual_return(
            shared_session_factory,
            client,
            settings,
            signature.id,
            reason="再次人工判定非手写",
            at=AT,
        )
    assert exc_info.value.status_code == 409
    row = await _row(db_session, signature)
    assert row.status == RESP_STATUS_INCONSISTENT
    assert row.return_count == settings.sign_max_returns
    # 达到上限不再发退回卡
    returned = (
        await db_session.execute(
            select(CardDelivery).where(
                CardDelivery.card_type == CARD_RESP_RETURNED,
                CardDelivery.is_deleted.is_(False),
            )
        )
    ).scalars().all()
    assert returned == []


async def test_signature_image_endpoint(
    db_client: AsyncClient, db_session: AsyncSession
) -> None:
    """签名图端点：有签名 200，无签名 404（人工审核看缩略图用）。"""
    import uuid as _uuid


    png = bytes([0x89]) + b"PNG fake signature bytes"
    key = f"resp_signatures_test/{unique_tag()}.png"
    file_storage.store_object("safety", key, png, content_type="image/png")
    signature = RespSignature(
        task_id=_uuid.uuid4(),
        employee_no=f"R1C-{unique_tag()}",
        employee_name="R1CTEST-签字人",
        department="R1CTEST-车间",
        feishu_user_id=f"r1c{unique_tag().lower()}",
        resp_no=f"RZS-2027-{int(unique_tag()[:6], 16) % 900000 + 100000}",
        status=RESP_STATUS_CAPTURED,
        signature_storage_key=key,
        signature_sha256=hashlib.sha256(png).hexdigest(),
    )
    db_session.add(signature)
    await db_session.flush()
    res = await db_client.get(f"/api/v1/safety/resp/signatures/{signature.id}/signature.png")
    assert res.status_code == 200
    assert res.headers["content-type"] == "image/png"
    assert res.content == png

    res = await db_client.get(f"/api/v1/safety/resp/signatures/{_uuid.uuid4()}/signature.png")
    assert res.status_code == 404
