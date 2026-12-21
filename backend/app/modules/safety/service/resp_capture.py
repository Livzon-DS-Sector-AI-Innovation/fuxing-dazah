"""责任书取证轮（safety-resp）：轮询签字表、下载签名图、校验、退回或放行。

照 sign_capture.capture_signatures 的组织方式：批次循环（有进展再取）、先下载
存图再校验（无论过不过，图都在平台手里）、传输类失败熔断停轮、同一条签名
（file_token）只处理一次。差异照设计文档 §5.5：

- 一人一行一个签字点；修改人(1004)≠应签人 → 「不一致」（替签嫌疑，平台不动行）；
- 行内责任书文件 token 与登记值不符 → 「不一致」（换件兜底，正常不可能发生）；
- 判为输入签字：先清远端签字字段（平台对行的唯一写入例外），清成功才落
  RespReturn 留痕、回待签、发退回卡；退回到上限标「不一致」不再退回；
- 取证通过：落 resp_signature_observed 事件（各哈希进 payload）→ 状态「已取证」
  → 手里的签署卡原地更新成绿卡「已签署（时间）」。

固化在下一步（resp_freeze）由调度器衔接：单条取证即固化，不攒批。
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import Select, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import file_storage
from app.core.exceptions import AppException
from app.core.time import APP_TZ, now
from app.modules.safety.constants import (
    AUDIENCE_EMPLOYEE,
    CARD_RESP_RETURNED,
    CARD_RESP_SIGN,
    DELIVERY_SENT,
    RESP_FIELD_ATTACHMENT,
    RESP_FIELD_SIGNATURE,
    RESP_FIELD_UPDATED_AT,
    RESP_STATUS_CAPTURED,
    RESP_STATUS_INCONSISTENT,
    RESP_STATUS_PENDING_SIGN,
    TIME_FLOOR,
)
from app.modules.safety.feishu.bitable_client import BitableClient, open_bitable
from app.modules.safety.feishu.cards import record_deep_link
from app.modules.safety.feishu.client import FeishuError
from app.modules.safety.models import (
    CardDelivery,
    RespReturn,
    RespSignature,
    RespTask,
    RespTemplate,
)
from app.modules.safety.service import signature_chain
from app.modules.safety.service.config import SafetySettings, load_settings
from app.modules.safety.service.outbox import enqueue_card, resp_returned_card_key
from app.modules.safety.service.resp_flow import (
    RESP_MAX_ATTEMPTS,
    RESP_NOT_READY_REASON,
)
from app.modules.safety.service.sign_capture import _modifier_of, _ms_to_datetime
from app.modules.safety.service.sign_detect import judge_signature
from app.modules.safety.service.transit_sync import SessionFactory

logger = logging.getLogger(__name__)

Clock = Callable[[], datetime]
Sleeper = Callable[[float], Awaitable[None]]

#: 下载限速：飞书 5 次/秒，间隔留余量（同取证轮的节奏）
RESP_DOWNLOAD_INTERVAL_SECONDS = 0.21

#: 总开关关着时的跳过原因（口径同建行轮）
RESP_DISABLED_REASON = "责任书签发开关未打开"

#: 判为输入签字的退回原因（退回留痕与退回卡共用）
RESP_RETURN_REASON = "判定为输入签字（印刷体），平台已清除，请本人手写重签"


async def _sleep(seconds: float) -> None:
    await asyncio.sleep(seconds)


@dataclass(slots=True)
class RespCaptureStats:
    """一轮责任书取证的统计。"""

    checked: int = 0
    captured: int = 0
    returned: int = 0
    mismatched: int = 0
    errors: int = 0
    breaker_tripped: bool = False
    skipped_reason: str = ""

    def as_dict(self) -> dict[str, object]:
        return asdict(self)


def _pending_stmt(limit: int) -> Select[tuple[RespSignature]]:
    """取证轮的输入：待签且行已建的签署记录（按创建顺序）。"""
    return (
        select(RespSignature)
        .where(
            RespSignature.is_deleted.is_(False),
            RespSignature.status == RESP_STATUS_PENDING_SIGN,
            RespSignature.bitable_record_id.is_not(None),
        )
        .order_by(RespSignature.created_at)
        .limit(limit)
    )


async def capture_resp_signatures(
    session_factory: SessionFactory,
    client: BitableClient | None = None,
    settings: SafetySettings | None = None,
    *,
    clock: Clock | None = None,
    sleeper: Sleeper | None = None,
    limit: int = 50,
) -> RespCaptureStats:
    """调度步「责任书取证」：逐条读待签记录对应的行，签名非空则下载存图、三道校验。

    resp_enabled 关着、Base 没做 bootstrap 或凭证缺失时整步空转（不外呼），下一轮再看。
    """
    stats = RespCaptureStats()
    now_fn = clock or now
    do_sleep = sleeper or _sleep
    if settings is None:
        async with session_factory() as db:
            settings = await load_settings(db)
    assert settings is not None
    if not settings.resp_enabled:
        stats.skipped_reason = RESP_DISABLED_REASON
        return stats
    if not settings.resp_base_app_token or not settings.resp_table_id:
        stats.skipped_reason = RESP_NOT_READY_REASON
        return stats
    if client is None:
        try:
            client = open_bitable()
        except AppException as exc:
            stats.skipped_reason = exc.message
            return stats
    while True:
        async with session_factory() as db:
            pending = list((await db.execute(_pending_stmt(limit))).scalars())
        if not pending:
            return stats
        progressed = False
        for record in pending:
            outcome = await _capture_one(
                session_factory,
                client,
                settings,
                record,
                now_fn=now_fn,
                sleeper=do_sleep,
            )
            if outcome in ("captured", "returned", "mismatched"):
                progressed = True
                stats.checked += 1
                if outcome == "captured":
                    stats.captured += 1
                elif outcome == "returned":
                    stats.returned += 1
                else:
                    stats.mismatched += 1
            elif outcome == "breaker":
                stats.errors += 1
                stats.breaker_tripped = True
                logger.warning("safety 责任书取证熔断，本轮停止")
                return stats
            elif outcome == "error":
                stats.errors += 1
                stats.checked += 1
            # no_signature / same_signature：记录的状态没变，不算进展（避免空转）
        if not progressed:
            return stats


async def _capture_one(
    session_factory: SessionFactory,
    client: BitableClient,
    settings: SafetySettings,
    record: RespSignature,
    *,
    now_fn: Clock,
    sleeper: Sleeper,
) -> str:
    """一条签署记录的取证。返回 captured/returned/mismatched/same/no_signature/error/breaker。"""
    moment = now_fn()
    assert record.bitable_record_id is not None
    try:
        row = await client.get_record(
            settings.resp_base_app_token, settings.resp_table_id, record.bitable_record_id
        )
    except FeishuError as exc:
        if exc.code is None:
            return "breaker"
        return await _record_error(session_factory, record, exc)
    fields = row.get("fields") or {}
    attachments = fields.get(RESP_FIELD_SIGNATURE)
    if not attachments:
        return "no_signature"
    attachment = attachments[0] if isinstance(attachments[0], dict) else {}
    modifier_id, modifier_name = _modifier_of(fields)
    updated_ms = fields.get(RESP_FIELD_UPDATED_AT)
    file_token = str(attachment.get("file_token") or "")
    if not file_token or file_token == (record.signature_file_token or ""):
        return "same_signature"  # 同一条签名（token 唯一）：处理过，不重复处理

    # 先存图再校验：无论校验过不过，图都在平台手里
    try:
        png = await client.download_media(
            settings.resp_base_app_token,
            file_token,
            record_url=str(attachment.get("url") or "") or None,
        )
    except FeishuError as exc:
        if exc.code is None:
            return "breaker"
        return await _record_error(session_factory, record, exc)
    await sleeper(RESP_DOWNLOAD_INTERVAL_SECONDS)
    sha = hashlib.sha256(png).hexdigest()
    storage_key = f"resp_signatures/{record.id}/{file_token}.png"
    try:
        file_storage.store_object("safety", storage_key, png, "image/png")
    except ValueError as exc:
        logger.error("safety 责任书签名图存储键不安全：%s", exc)
        return "error"

    signed_at = _ms_to_datetime(updated_ms)
    # 校验①替签：修改人不是应签人本人（平台不动这一行，管理端介入）
    if modifier_id and modifier_id != record.feishu_user_id:
        return await _mark_inconsistent(
            session_factory,
            record,
            reason="签字修改人与应签人不一致（替签嫌疑）",
            modifier_id=modifier_id,
            modifier_name=modifier_name,
            file_token=file_token,
            storage_key=storage_key,
            sha=sha,
            size=len(png),
            signed_at=signed_at,
        )
    try:
        verdict = judge_signature(
            png,
            threshold=settings.resp_judge_threshold,
            uncertain_band=settings.typed_uncertain_band,
        )
    except Exception as exc:  # noqa: BLE001 — 图片损坏/超限：按取证失败记账，不拖垮本轮
        return await _record_analysis_failure(
            session_factory,
            record,
            exc,
            file_token=file_token,
            modifier_id=modifier_id,
            modifier_name=modifier_name,
            signed_at=signed_at,
            storage_key=storage_key,
            sha=sha,
            size=len(png),
        )
    if verdict.is_typed:
        return await _reject_typed(
            session_factory,
            client,
            settings,
            record,
            file_token=file_token,
            modifier_id=modifier_id,
            modifier_name=modifier_name,
            signed_at=signed_at,
            storage_key=storage_key,
            sha=sha,
            verdict=verdict,
            at=moment,
        )
    if verdict.uncertain:
        logger.warning(
            "safety 责任书签字判定不确定，按手写放行（%s，stroke_width=%s）",
            record.resp_no,
            verdict.features.get("stroke_width"),
        )

    # 校验③换件兜底：行内责任书文件与建行时登记的 token 不符（field_perm 关了附件
    # 编辑，正常不可能；对上了才放行）
    row_attachment = fields.get(RESP_FIELD_ATTACHMENT)
    row_token = ""
    if isinstance(row_attachment, list) and row_attachment and isinstance(row_attachment[0], dict):
        row_token = str(row_attachment[0].get("file_token") or "")
    if row_token and record.attachment_file_token and row_token != record.attachment_file_token:
        return await _mark_inconsistent(
            session_factory,
            record,
            reason="行内责任书文件与登记的附件不一致（疑似换件）",
            modifier_id=modifier_id,
            modifier_name=modifier_name,
            file_token=file_token,
            storage_key=storage_key,
            sha=sha,
            size=len(png),
            signed_at=signed_at,
        )

    async with session_factory() as db:
        stored = await _live_signature(db, record.id)
        if stored is None:
            return "error"
        task = await db.get(RespTask, stored.task_id)
        template = await db.get(RespTemplate, task.template_id) if task is not None else None
        stored.signature_file_token = file_token
        stored.signature_storage_key = storage_key
        stored.signature_sha256 = sha
        stored.signature_size = len(png)
        stored.signer_user_id = modifier_id or None
        stored.signer_name = modifier_name or None
        stored.signed_at = signed_at
        stored.captured_at = moment
        stored.status = RESP_STATUS_CAPTURED
        stored.error = None
        stored.attempts = 0
        # 观测事件进链：六个键都进 payload（值为 None 也带着，规范化序列化口径一致）
        await signature_chain.append_event(
            db,
            event_type=signature_chain.EVENT_RESP_SIGNATURE_OBSERVED,
            payload={
                "resp_no": stored.resp_no,
                "signature_sha256": sha,
                "signer_user_id": modifier_id or None,
                "signed_at": signed_at.isoformat() if signed_at else None,
                "attachment_sha256": stored.attachment_sha256,
                "template_sha256": template.sha256 if template is not None else None,
            },
            archive_id=None,
        )
        await db.commit()

    # 取证通过：手里最新的已发签署卡原地更新成绿卡「已签署（时间）」，更新不了只记日志
    await _mark_resp_sign_card_captured(session_factory, stored)
    return "captured"


async def _live_signature(db: AsyncSession, signature_id: uuid.UUID) -> RespSignature | None:
    """记录的活行（未软删）；取证途中被作废/删掉的返回 None。"""
    stored = await db.get(RespSignature, signature_id)
    if stored is None or stored.is_deleted:
        return None
    return stored


async def _mark_resp_sign_card_captured(session_factory: SessionFactory, stored: RespSignature) -> None:
    """这条记录手里最新的已发签署卡原地更新成「已签署」绿卡，按钮消失。

    更新不了（没配凭证、卡片过期）只记日志，不影响取证推进。
    """
    from app.modules.safety.service import action_support
    from app.modules.safety.service.card_builder import resp_sign_card_captured_for

    async with session_factory() as db:
        copies = list(
            (
                await db.execute(
                    select(CardDelivery)
                    .where(
                        CardDelivery.is_deleted.is_(False),
                        CardDelivery.card_type == CARD_RESP_SIGN,
                        CardDelivery.status == DELIVERY_SENT,
                        CardDelivery.message_id.is_not(None),
                        # 各版次的签署卡都在这个前缀下（resp_sign:{id}[:版次]）
                        CardDelivery.dedupe_key.startswith(f"resp_sign:{stored.id}"),
                    )
                    .order_by(CardDelivery.created_at)
                )
            ).scalars()
        )
    if not copies:
        return
    latest = max(copies, key=lambda card: (card.sent_at or TIME_FLOOR, card.created_at))
    message_id = latest.message_id
    if not message_id:
        return
    signed_at_text = (
        stored.signed_at.astimezone(APP_TZ).strftime("%Y-%m-%d %H:%M") if stored.signed_at else ""
    )
    view = resp_sign_card_captured_for(latest, signed_at_text=signed_at_text)
    try:
        await action_support.open_card_client().update_card(message_id, view)
    except AppException as exc:
        logger.info("safety 没有卡片凭证，责任书签署卡原地更新不了：%s", exc.message)
    except Exception as exc:  # noqa: BLE001 — 更新不了只记日志，不影响取证推进
        logger.warning("safety 责任书签署卡原地更新失败：%s", exc)


async def _mark_inconsistent(
    session_factory: SessionFactory,
    record: RespSignature,
    *,
    reason: str,
    modifier_id: str,
    modifier_name: str,
    file_token: str,
    storage_key: str,
    sha: str,
    size: int,
    signed_at: datetime | None,
) -> str:
    """替签／换件：平台不动这一行，标「不一致」待管理端处理；现场已存的图挂到记录上。

    同签名护栏照记（token 落库）：下一轮不再重复下载与校验。
    """
    async with session_factory() as db:
        stored = await _live_signature(db, record.id)
        if stored is None:
            return "error"
        changed = stored.status != RESP_STATUS_INCONSISTENT
        stored.status = RESP_STATUS_INCONSISTENT
        stored.error = reason + (f"（修改人 {modifier_name}）" if modifier_name else "")
        stored.signature_file_token = file_token
        stored.signature_storage_key = storage_key
        stored.signature_sha256 = sha
        stored.signature_size = size
        stored.signer_user_id = modifier_id or None
        stored.signer_name = modifier_name or None
        stored.signed_at = signed_at
        await db.commit()
        if not changed:
            return "unchanged_mismatch"  # 还是那个不一致：不重复计数、不算进展
    logger.warning("safety 责任书签字不一致（%s）：%s", record.resp_no, reason)
    return "mismatched"


async def _reject_typed(
    session_factory: SessionFactory,
    client: BitableClient,
    settings: SafetySettings,
    record: RespSignature,
    *,
    file_token: str,
    modifier_id: str,
    modifier_name: str,
    signed_at: datetime | None,
    storage_key: str,
    sha: str,
    verdict: Any,
    at: datetime,
) -> str:
    """判为输入签字：清签字字段 → 留图（退回留痕）→ 记退回 → 回待签 → 发退回卡。

    先清远端、清成功才落库记账（护栏才认这条签名）——清除失败时下一轮原样重试，
    不会因为护栏提前落库而死锁。退回到上限：标「不一致」、不再发退回卡。
    """
    try:
        await client.update_record_fields(
            settings.resp_base_app_token,
            settings.resp_table_id,
            record.bitable_record_id or "",
            {RESP_FIELD_SIGNATURE: None},
            action="清除输入签字",
        )
    except FeishuError as exc:
        if exc.code is None:
            return "breaker"
        return await _record_clear_failure(
            session_factory,
            record,
            exc,
            file_token=file_token,
            modifier_id=modifier_id,
            modifier_name=modifier_name,
            signed_at=signed_at,
        )
    limit_reached = False
    return_count_now = 0
    async with session_factory() as db:
        stored = await _live_signature(db, record.id)
        if stored is None:
            return "error"
        db.add(
            RespReturn(
                signature_id=stored.id,
                returned_at=at,
                reason=RESP_RETURN_REASON,
                removed_storage_key=storage_key,
                removed_sha256=sha,
                features=dict(verdict.features),
            )
        )
        stored.return_count += 1
        return_count_now = stored.return_count
        stored.last_returned_at = at
        stored.signature_file_token = file_token  # 记下这条被退回的签名：下一轮不再处理
        stored.signature_storage_key = None  # 正式签名图才算数；被清除的那张留在退回留痕里
        stored.signature_sha256 = None
        stored.signature_size = None
        stored.error = None
        stored.attempts = 0  # 清成功：失败重试计数清零
        limit_reached = return_count_now >= settings.sign_max_returns
        stored.status = (
            RESP_STATUS_INCONSISTENT if limit_reached else RESP_STATUS_PENDING_SIGN
        )
        await db.commit()
    if not limit_reached:
        await _queue_returned_card(session_factory, record.id, return_count_now)
        return "returned"
    # 退回到上限：标「不一致」不再退回，按不一致记账（本轮算有进展，下一轮不再扫它）
    logger.warning(
        "safety 责任书输入签字退回达到上限（%s，共 %d 次）：%s",
        record.resp_no,
        return_count_now,
        RESP_RETURN_REASON,
    )
    return "mismatched"


async def _queue_returned_card(
    session_factory: SessionFactory,
    signature_id: uuid.UUID,
    edition: int,
    reason: str = RESP_RETURN_REASON,
) -> None:
    """给一次退回排退回卡（收件人与卡片参数在入队时就定好）；同一次退回不重发。"""
    async with session_factory() as db:
        signature = await _live_signature(db, signature_id)
        if signature is None or not signature.bitable_record_id:
            await db.commit()
            return
        payload = await _resp_card_payload(db, signature)
        payload["reason"] = reason
        await enqueue_card(
            db,
            archive_id=None,
            card_type=CARD_RESP_RETURNED,
            audience=AUDIENCE_EMPLOYEE,
            dedupe_key=resp_returned_card_key(signature_id, edition),
            payload=payload,
            recipient_feishu_user_id=signature.feishu_user_id,
        )
        await db.commit()


async def _resp_card_payload(db: AsyncSession, signature: RespSignature) -> dict[str, object]:
    """退回卡的参数快照（任务名、姓名、部门、编号、模板版本）；口径同建行轮的签署卡。"""
    task = await db.get(RespTask, signature.task_id)
    template = await db.get(RespTemplate, task.template_id) if task is not None else None
    if task is not None and template is not None:
        template_label = f"{template.name} v{task.template_version}"
    elif task is not None:
        template_label = f"v{task.template_version}"
    else:
        template_label = ""
    return {
        "signature_id": str(signature.id),
        "record_id": signature.bitable_record_id,
        "task_title": task.title if task is not None else "",
        "employee": signature.employee_name,
        "department": signature.department,
        "resp_no": signature.resp_no,
        "template_label": template_label,
    }


async def _record_clear_failure(
    session_factory: SessionFactory,
    record: RespSignature,
    exc: FeishuError,
    *,
    file_token: str,
    modifier_id: str,
    modifier_name: str,
    signed_at: datetime | None,
) -> str:
    """清除输入签字失败：按失败记账、下一轮原样重试；重试用尽记护栏并标「不一致」。

    不落护栏（同一条签名下一轮还会被判输入签字、再次尝试清除）；用尽时把这条
    签名记进护栏、标不一致——台账里人工处理（本人手写重签是新 token，护栏自然失效）。
    """
    async with session_factory() as db:
        stored = await _live_signature(db, record.id)
        if stored is None:
            return "error"
        stored.error = f"清除输入签字失败：{exc}"
        stored.attempts += 1
        if stored.attempts >= RESP_MAX_ATTEMPTS:
            stored.signature_file_token = file_token
            stored.signer_user_id = modifier_id or None
            stored.signer_name = modifier_name or None
            stored.signed_at = signed_at
            stored.status = RESP_STATUS_INCONSISTENT
            logger.error("safety 责任书清除输入签字失败（已重试用尽）：%s", stored.resp_no)
        await db.commit()
    logger.warning("safety 责任书清除输入签字失败：%s", exc)
    return "error"


async def _record_analysis_failure(
    session_factory: SessionFactory,
    record: RespSignature,
    exc: Exception,
    *,
    file_token: str,
    modifier_id: str,
    modifier_name: str,
    signed_at: datetime | None,
    storage_key: str,
    sha: str,
    size: int,
) -> str:
    """签名图解码/分析失败（损坏、超限）：记账并记住这条签名，本轮其余记录照常。

    护栏（file_token）落库，下一轮不再重复下载；坏图留在平台存储里当证据
    （与不一致同口径）。本人重签是新 token，护栏自然失效、重新取证。
    """
    async with session_factory() as db:
        stored = await _live_signature(db, record.id)
        if stored is None:
            return "error"
        stored.error = f"签名图解码/分析失败：{exc}"
        stored.signature_file_token = file_token
        stored.signature_storage_key = storage_key
        stored.signature_sha256 = sha
        stored.signature_size = size
        stored.signer_user_id = modifier_id or None
        stored.signer_name = modifier_name or None
        stored.signed_at = signed_at
        await db.commit()
    logger.warning("safety 责任书签名图分析失败（%s）：%s", record.resp_no, exc)
    return "error"


async def _record_error(session_factory: SessionFactory, record: RespSignature, exc: FeishuError) -> str:
    """读行/下载失败（业务类）：出错信息留档，留在原状态下一轮重试。"""
    async with session_factory() as db:
        stored = await _live_signature(db, record.id)
        if stored is not None:
            stored.error = str(exc)
            await db.commit()
    logger.warning("safety 责任书取证失败（%s）：%s", record.resp_no, exc)
    return "error"


# ── 人工审核层（安管员在台账看签名缩略图后人工退回；自动判定只能兜住粗印刷体，
#    手写体字型的输入签字要靠人眼——M4 阶段 A 的既知边界）──


async def manual_return(
    session_factory: SessionFactory,
    client: BitableClient,
    settings: SafetySettings,
    signature_id: uuid.UUID,
    *,
    reason: str,
    operator_id: uuid.UUID | None = None,
    at: datetime | None = None,
) -> RespSignature:
    """人工审核退回一条「已取证」的记录：清签字字段 → 留痕 → 清证据字段 → 回待签。

    与自动判定退回（_reject_typed）同一套护栏顺序：先清远端成功才落库；
    签名图归档进退回留痕（RespReturn）不删——清的是「当前有效签字」，历史留档。
    退回到 sign_max_returns 上限时标「不一致」不再退回。已签之后的记录
    （已固化）与未签记录不适用，分别 400／404。
    """
    from app.modules.safety.constants import (
        RESP_STATUS_CAPTURED,
        RESP_STATUS_INCONSISTENT,
        RESP_STATUS_PENDING_SIGN,
    )

    moment = at or now()
    cleaned_reason = reason.strip()
    if not cleaned_reason:
        raise AppException(400, "退回原因不能为空")
    async with session_factory() as db:
        record = await db.get(RespSignature, signature_id)
        if record is None or record.is_deleted:
            raise AppException(404, "签署记录不存在")
        if record.status != RESP_STATUS_CAPTURED:
            raise AppException(400, "只能人工退回「已取证」的记录；未签请用作废，已固化证据不动")
        if not record.bitable_record_id:
            raise AppException(400, "该记录还没有签字表行，无需退回")
        stored_png = (
            file_storage.read_object("safety", record.signature_storage_key)
            if record.signature_storage_key
            else None
        )

    # 先清远端签字字段（平台对行的唯一写入例外）；失败抛错不下账
    await client.update_record_fields(
        settings.resp_base_app_token,
        settings.resp_table_id,
        record.bitable_record_id or "",
        {RESP_FIELD_SIGNATURE: None},
        action="人工审核退回清除签字",
    )

    full_reason = f"人工审核退回：{cleaned_reason}"
    async with session_factory() as db:
        stored = await db.get(RespSignature, signature_id)
        if stored is None:
            raise AppException(404, "签署记录不存在")
        db.add(
            RespReturn(
                signature_id=stored.id,
                returned_at=moment,
                reason=full_reason,
                removed_storage_key=record.signature_storage_key,
                removed_sha256=record.signature_sha256,
                features={"operator_id": str(operator_id) if operator_id else None},
            )
        )
        stored.return_count += 1
        stored.last_returned_at = moment
        stored.signature_file_token = record.signature_file_token  # 记下被退回的签名：重签新 token 才算新
        stored.signature_storage_key = None
        stored.signature_sha256 = None
        stored.signature_size = None
        stored.status = (
            RESP_STATUS_INCONSISTENT if stored.return_count >= settings.sign_max_returns
            else RESP_STATUS_PENDING_SIGN
        )
        stored.updated_by = operator_id
        return_count_now = stored.return_count
        limit_reached = stored.status == RESP_STATUS_INCONSISTENT
        await db.commit()

    if limit_reached:
        # 与自动路径一致：达到上限标「不一致」，不再发退回卡
        logger.warning(
            "safety 责任书人工审核退回达到上限（%s，共 %d 次）：%s",
            stored.resp_no,
            return_count_now,
            cleaned_reason,
        )
        raise AppException(409, f"该记录已退回 {return_count_now} 次，达到上限，已标「不一致」")

    await _queue_returned_card(session_factory, signature_id, return_count_now, reason=full_reason)
    await _flip_delivered_card_to_returned(session_factory, settings, signature_id)
    logger.warning(
        "safety 责任书人工审核退回（%s，第 %d 次）：%s",
        stored.resp_no,
        return_count_now,
        cleaned_reason,
    )
    return stored


async def _flip_delivered_card_to_returned(
    session_factory: SessionFactory,
    settings: SafetySettings,
    signature_id: uuid.UUID,
) -> None:
    """已送达的签署卡若是绿色「已签署」，原地翻成退回卡（找到了才翻，找不到跳过）。"""
    from app.modules.safety.constants import CARD_RESP_SIGN
    from app.modules.safety.feishu.cards import resp_returned_card
    from app.modules.safety.models import CardDelivery

    async with session_factory() as db:
        delivery = (
            await db.scalars(
                select(CardDelivery).where(
                    CardDelivery.card_type == CARD_RESP_SIGN,
                    CardDelivery.is_deleted.is_(False),
                    CardDelivery.message_id.is_not(None),
                )
            )
        ).first()
        if delivery is None or not delivery.message_id:
            return
        payload = delivery.payload or {}
        signature = await db.get(RespSignature, signature_id)
        if signature is None:
            return
        task = await db.get(RespTask, signature.task_id)
        template = await db.get(RespTemplate, task.template_id) if task is not None else None
        template_label = (
            f"{template.name} v{task.template_version}" if task is not None and template is not None else ""
        )
        link = record_deep_link(
            settings.resp_base_app_token,
            settings.resp_table_id,
            signature.bitable_record_id or "",
        )
        message_id = delivery.message_id
        employee_name = signature.employee_name
        department = signature.department
        resp_no = signature.resp_no
    if message_id is None:
        return
    try:
        card = resp_returned_card(
            task_title=str(payload.get("task_title") or ""),
            employee=str(payload.get("employee") or employee_name),
            department=str(payload.get("department") or department),
            resp_no=str(payload.get("resp_no") or resp_no),
            template_label=template_label,
            link=link,
            reason="人工审核退回：签名非本人手写，请重新手写签署",
        )
        from app.modules.safety.service.action_support import open_card_client

        await open_card_client().update_card(message_id, card)
    except Exception as exc:  # noqa: BLE001 — 翻卡失败不影响退回本身
        logger.warning("safety 责任书退回翻卡失败：%s", exc)


async def signature_image(db: AsyncSession, signature_id: uuid.UUID) -> tuple[bytes, str]:
    """当前有效签名图（人工审核看缩略图用）；没有时 404。"""
    record = await db.get(RespSignature, signature_id)
    if record is None or record.is_deleted:
        raise AppException(404, "签署记录不存在")
    if not record.signature_storage_key:
        raise AppException(404, "该记录当前没有有效签名")
    stored = file_storage.read_object("safety", record.signature_storage_key)
    if stored is None:
        raise AppException(404, "签名图文件缺失")
    content, _ct = stored
    return content, f"{record.resp_no}.png"
