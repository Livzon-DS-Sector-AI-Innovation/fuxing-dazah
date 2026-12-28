"""五金库 agent 对话入库链（M2：发照片→草稿回显→两段式确认卡）。

复用 warehouse_agent_drafts + confirm_requests 确认门体系（scene=
hardware_receipt 注册在 draft_flow.SCENE_CONFIG）：图片消息带五金意图
（用户文本含「五金」）时由 gateway 路由到本链——下载图→OCR 识别→四级
匹配→**剔除清单外行**（未匹配行不建单，对话内无人能修正；与 Excel 链
同口径）→**重复入库门**（建单前查重，命中即暂停，见 duplicate_guard）→
hardware_receipts 草稿（不动账）→AgentDraft（aligned 存草稿引用 + 剔除行
清单供确认卡提示）→确认卡。确认后 draft_flow 后台执行
agent_submit.submit_hardware_receipt 真入账。agent 入口保持两段式确认卡
（M9 自动入账仅 Web/ERP 导入）。
"""

from __future__ import annotations

import base64
import logging
import time

from app.modules.warehouse.agent.cards import build_card
from app.modules.warehouse.agent.pipeline import draft_flow
from app.modules.warehouse.feishu import media

logger = logging.getLogger(__name__)

HARDWARE_INTENT_KEYWORDS = ("五金",)
SUPPORTED = ("jpeg", "png")


def has_hardware_intent(user_text: str) -> bool:
    """图片消息附带文本是否表达五金入库意图（「五金入库」/「五金库」+图）。"""
    return any(kw in (user_text or "") for kw in HARDWARE_INTENT_KEYWORDS)


async def process_hardware_image(
    *,
    chat_id: str,
    chat_type: str,
    open_id: str,
    message_id: str,
    image_key: str,
    user_text: str = "",
    msg_type: str = "post",
    started: float | None = None,
) -> None:
    """五金送货单图片处理（gateway 派发，独立 DB 会话自管提交）。"""
    started = started or time.monotonic()
    from app.core.database import async_session_factory

    try:
        async with async_session_factory() as db:
            # ① 下载+格式探测（bytes 契约与原辅料链一致；仅 jpeg/png 可识别）
            image_bytes = await media.download_im_image(message_id, image_key)
            fmt = media.sniff_image_format(image_bytes)
            if fmt not in SUPPORTED:
                raise ValueError(
                    f"图片格式 {fmt} 不支持（仅 JPEG/PNG），请重拍或改用 Web 端手动登记"
                )
            content_type = f"image/{'jpeg' if fmt == 'jpeg' else 'png'}"
            image_b64 = base64.b64encode(image_bytes).decode()

            # ② 识别→四级匹配（红线：只产 draft）。清单外行在解析段统一剔除
            #    （2026-11-13 用户拍板：物资清单=入库范围；Web 拍照/对话拍照/
            #    Excel 三链同口径）：对话里没人能修正行，未匹配行留在草稿里，
            #    确认入账必被「共用类行必须匹配主数据」409 拦下——真机实测
            #    送货单 31 行匹配 16 行，点确认即失败、重发再撞同一护栏。
            from app.modules.warehouse.hardware import duplicate_guard
            from app.modules.warehouse.hardware import service as hw_service
            from app.modules.warehouse.hardware.receipt_pipeline import (
                ScenarioDisabled,
                build_ocr_payload,
                ocr_draft_summary,
                parse_receipt_image,
            )

            parsed = await parse_receipt_image(
                db, image_b64=image_b64, content_type=content_type
            )
            if not parsed.items:
                # 全部清单外：不建空草稿，直接告知原因与去处（Web 端同场景报 422）
                excluded = parsed.excluded_rows
                await _reply_failure(
                    chat_id, open_id,
                    f"送货单识别到 {len(excluded)} 行，均不在五金库物资清单内，"
                    "未建入库单："
                    + "、".join(str(r.get("ocr_name") or "-") for r in excluded[:8])
                    + ("…" if len(excluded) > 8 else "")
                    + "。\n清单外物资请到 Web 端「五金出入库」按车间单独需求登记。",
                )
                return
            payload = build_ocr_payload(parsed)
            excluded_rows = list(parsed.excluded_rows)

            # ③ 重复入库门：建草稿前查重，命中即暂停——不建入库单，改发重复
            # 提醒卡（「继续入库 / 放弃入库」由用户选）。拍照单号经 OCR 识别、
            # 可能漏读错读，故始终追加内容比对（供应商+物料+数量）。
            duplicate = await duplicate_guard.find_duplicate(
                db,
                doc_no=parsed.delivery_note_no,
                items=payload.items,
                supplier=parsed.supplier,
                arrived_date=parsed.arrived_date,
                trust_doc_no=False,
            )
            if duplicate is not None:
                await duplicate_guard.hold_for_duplicate(
                    db,
                    payload=payload,
                    match_rows=parsed.match_summary,
                    duplicate=duplicate,
                    extra_fields={"source": "ocr", "excluded_rows": excluded_rows},
                    chat_id=chat_id,
                    open_id=open_id,
                )
                logger.info(
                    "五金图片入库疑似重复已暂停: chat_id=%s doc_no=%s hits=%d cost=%.1fs",
                    chat_id, parsed.delivery_note_no, len(duplicate["hits"]),
                    time.monotonic() - started,
                )
                return

            # ④ 入库草稿（不动账；ocr_result 随 payload 落库留痕）
            receipt = await hw_service.create_receipt(db, payload)
            await db.flush()
            summary = ocr_draft_summary(receipt, parsed)

            # ③ AgentDraft（scene=hardware_receipt，aligned=入库草稿引用）
            draft = await draft_flow.create_dialog_draft(
                db,
                scene=draft_flow.HARDWARE_RECEIPT_SCENE,
                fields={
                    "receipt_id": str(receipt.id),
                    "receipt_no": receipt.receipt_no,
                    "supplier": receipt.supplier_name,
                    "mode": receipt.mode,
                    "target_dept": receipt.target_dept,
                    "rows": summary["rows"],
                    "excluded_rows": excluded_rows,
                },
                open_id=open_id,
                chat_id=chat_id,
            )
            await db.commit()

            # ④ 确认卡（两段式确认门；TTL/防重复点击/PATCH 机制全继承）
            await draft_flow.send_confirm_card(db, draft, chat_id=chat_id, open_id=open_id)
            await db.commit()
            logger.info(
                "五金图片入库草稿已回显: draft=%s receipt=%s rows=%d unmatched=%d cost=%.1fs",
                draft.draft_no, receipt.receipt_no, len(summary["rows"]),
                summary["unmatched"], time.monotonic() - started,
            )
    except ScenarioDisabled as exc:
        await _reply_failure(chat_id, open_id, f"五金送货单识别已停用：{exc}")
    except Exception as exc:  # noqa: BLE001
        logger.exception("五金图片入库处理失败")
        await _reply_failure(
            chat_id, open_id,
            f"识别失败（{exc}）。请重拍清晰照片重试，或到 Web 端「五金出入库」手动登记。",
        )


async def _reply_failure(chat_id: str, open_id: str, reason: str) -> None:
    from app.modules.warehouse.feishu import notification

    card = build_card(
        title="⚠️ 五金入库未完成",
        template="red",
        elements=[{"tag": "markdown", "content": reason}],
    )
    try:
        if chat_id:
            await notification.send_card(chat_id, card)
        else:
            await notification.send_card_to_user(open_id, card)
    except Exception:  # noqa: BLE001
        logger.exception("五金入库失败回执发送异常")
