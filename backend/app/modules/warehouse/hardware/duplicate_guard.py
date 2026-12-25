"""五金库对话入库重复入库门（机器人 ERP 流水 Excel / 送货单照片两条链共用）。

背景：机器人入库是「解析 → 建入库草稿 → 确认卡 → 确认入账」，此前没有查重
——同一张单再发一次会再建一张草稿，再点确认库存就重复记账。

本模块在「解析匹配完成、**建入库草稿之前**」查重。命中即暂停：不建
hardware_receipts，只落一张 scene=hardware_receipt 的暂停态草稿并发
「疑似重复」卡片，由用户选择：

- ``dup_continue`` 继续入库 → 才建入库草稿 + 重发标准确认卡（入账仍走第二段
  「确认入账」，不自动动账——两段式确认红线不变）；
- ``dup_cancel`` 放弃入库 → 草稿置 cancelled，入库单从未创建，零残留。

查重口径（两类命中：单号命中=确定重复，内容命中=疑似重复）：

- 单号：本次入库单号/送货单号与既有单的 ``delivery_note_no`` / ``erp_doc_no``
  归一（去空白、大小写无关）后相等，不限时间窗；
- 内容：供应商 + 物料行（挂了主数据按物料 id，否则按 名称+规格）+ 数量 的
  多重集与窗口期内既有单完全相同；两边都识别到到货日期且不同则排除
  （周期性同品同量送货不误报）。

比对范围：未删除且 status ∈ {accepted（已入账）, draft（待确认）} 的入库单；
已拒收单不参与——拒收后重新送货是正常业务。内容比对只覆盖识别结果完全
一致的情况（OCR 两次识别行数/数量有出入会漏判，按正常新单处理）。

暂停态草稿 ``aligned`` 形状（``hold_for_duplicate`` 写入）::

    {
      "pending_payload": ReceiptCreate.model_dump(mode="json"),   # 待建单数据
      "duplicate": {doc_no, match_kind, has_accepted, hits: [...], checked_at},
      "rows": [匹配摘要行], "supplier" / "mode" / "target_dept" / "source" ...,
    }

继续入库后 ``pending_payload`` / ``duplicate`` 移除，换成标准草稿字段
（receipt_id / receipt_no / ...）+ ``duplicate_acknowledged``（命中单号，留痕）。
"""

from __future__ import annotations

import logging
import unicodedata
from collections.abc import Iterable, Sequence
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.warehouse.agent import confirm
from app.modules.warehouse.agent import repository as agent_repository
from app.modules.warehouse.agent.pipeline import draft_flow
from app.modules.warehouse.hardware import matcher as hw_matcher
from app.modules.warehouse.hardware import service as hw_service
from app.modules.warehouse.hardware.models import HardwareReceipt, HardwareReceiptItem
from app.modules.warehouse.hardware.schemas import ReceiptCreate
from app.modules.warehouse.models import WarehouseAgentDraft

logger = logging.getLogger(__name__)

# 卡片按钮动作（与 agent/cards.py 重复提醒卡按钮 value.action 同值）
ACTION_CONTINUE = "dup_continue"
ACTION_CANCEL = "dup_cancel"

# 参与查重的入库单状态：accepted=已入账（库存已加，再入即重复记账）；
# draft=待确认草稿（同一张单还没确认就又发了一次）
MATCH_STATUSES: tuple[str, ...] = ("accepted", "draft")

# 内容比对回溯窗口（天）：只对窗口内建的入库单做「供应商+物料+数量」比对
CONTENT_WINDOW_DAYS = 7

# 单号参与比对的最低长度：OCR 把「No.1」之类读成 1~2 位短串时不足以判定同一张单
MIN_DOC_NO_LEN = 3

# 提醒卡最多列出的命中单据数 / 每张命中单据展示的明细行数
MAX_HITS = 5
HIT_ITEM_LIMIT = 5

# 审计 tool_name（继续/放弃两个决定各记一条，draft_id 关联）
AUDIT_TOOL = "hardware_duplicate_guard"

_DATE_FORMATS = ("%Y-%m-%d", "%Y/%m/%d", "%Y.%m.%d", "%Y年%m月%d日", "%Y%m%d")


# ── 归一与指纹（纯函数）──


def normalize_doc_no(value: Any) -> str:
    """单号归一：NFKC（全角→半角等）+ 去空白 + 大写；空值返回空串。"""
    if value is None:
        return ""
    return hw_matcher.normalize_text(unicodedata.normalize("NFKC", str(value)))


def _norm_supplier(value: Any) -> str:
    return hw_matcher.normalize_text(None if value is None else str(value))


def _norm_qty(value: Any) -> str:
    """数量归一：10 / 10.0 / 1E+1 统一为 '10'；非法值带 ? 前缀原样保留。"""
    try:
        qty = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return f"?{value}"
    if not qty.is_finite():
        return f"?{value}"
    return format(qty.normalize(), "f")


def _row_key(row: Any) -> str:
    """物料行键：挂了主数据按物料 id，否则按归一后的 名称+规格。"""
    material_id = getattr(row, "material_id", None)
    if material_id:
        return f"m:{material_id}"
    name = hw_matcher.normalize_name(str(getattr(row, "name", None) or ""))
    spec = hw_matcher.normalize_spec(getattr(row, "spec", None))
    return f"t:{name}|{spec}"


def items_fingerprint(rows: Iterable[Any]) -> tuple[tuple[str, str], ...] | None:
    """物料行多重集指纹：按行排序的 (物料键, 数量) 序列；无行返回 None。

    与行顺序无关；同一张单两次解析只要物料和数量一致指纹就相同。
    """
    keys = [(_row_key(row), _norm_qty(getattr(row, "quantity", None))) for row in rows]
    return tuple(sorted(keys)) or None


def _parse_day(value: Any) -> date | None:
    if not value:
        return None
    text = str(value).strip()
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def _arrival_differs(new_date: str | None, receipt: HardwareReceipt) -> bool:
    """两边都识别到到货日期且不相同 → 不是同一张单。

    既有单的原始日期取 OCR 留痕（ocr_result.arrived_date）；任一侧缺日期
    不参与排除（退回只比供应商+物料+数量）。
    """
    ocr_result = receipt.ocr_result
    old_date = ocr_result.get("arrived_date") if isinstance(ocr_result, dict) else None
    new_day, old_day = _parse_day(new_date), _parse_day(old_date)
    return bool(new_day and old_day and new_day != old_day)


# ── 查重 ──


def _sql_doc_key(column: Any) -> Any:
    """单号列的 SQL 侧归一（去空白 + 大写），与 normalize_doc_no 同口径。"""
    return func.upper(func.regexp_replace(column, r"\s+", "", "g"))


async def _find_by_doc_no(db: AsyncSession, key: str) -> list[HardwareReceipt]:
    stmt = (
        select(HardwareReceipt)
        .where(
            HardwareReceipt.is_deleted.is_(False),
            HardwareReceipt.status.in_(MATCH_STATUSES),
            or_(
                _sql_doc_key(HardwareReceipt.delivery_note_no) == key,
                _sql_doc_key(HardwareReceipt.erp_doc_no) == key,
            ),
        )
        .order_by(HardwareReceipt.created_at.desc())
        .limit(MAX_HITS)
    )
    return list((await db.execute(stmt)).scalars().all())


async def _find_recent(db: AsyncSession, *, since: datetime) -> list[HardwareReceipt]:
    stmt = (
        select(HardwareReceipt)
        .where(
            HardwareReceipt.is_deleted.is_(False),
            HardwareReceipt.status.in_(MATCH_STATUSES),
            HardwareReceipt.created_at >= since,
        )
        .order_by(HardwareReceipt.created_at.desc())
    )
    return list((await db.execute(stmt)).scalars().all())


async def _items_by_receipt(
    db: AsyncSession, receipt_ids: Sequence[UUID]
) -> dict[UUID, list[HardwareReceiptItem]]:
    """批量取入库明细行（按 receipt_id 分组，保持建单顺序）。"""
    if not receipt_ids:
        return {}
    rows = (
        await db.execute(
            select(HardwareReceiptItem)
            .where(
                HardwareReceiptItem.receipt_id.in_(receipt_ids),
                HardwareReceiptItem.is_deleted.is_(False),
            )
            .order_by(HardwareReceiptItem.created_at.asc())
        )
    ).scalars().all()
    grouped: dict[UUID, list[HardwareReceiptItem]] = {}
    for row in rows:
        grouped.setdefault(row.receipt_id, []).append(row)
    return grouped


def _describe(
    receipt: HardwareReceipt, rows: Sequence[HardwareReceiptItem], kind: str
) -> dict[str, Any]:
    """命中单据摘要（卡片渲染 + aligned 留痕的形状）。"""
    total = sum((row.quantity for row in rows), Decimal("0"))
    return {
        "kind": kind,
        "receipt_id": str(receipt.id),
        "receipt_no": receipt.receipt_no,
        "status": receipt.status,
        "source": receipt.source,
        "supplier_name": receipt.supplier_name,
        "delivery_note_no": receipt.delivery_note_no,
        "erp_doc_no": receipt.erp_doc_no,
        "accepted_at": receipt.accepted_at.isoformat() if receipt.accepted_at else None,
        "created_at": receipt.created_at.isoformat() if receipt.created_at else None,
        "item_count": len(rows),
        "total_qty": format(total.normalize(), "f"),
        "items": [
            {
                "name": row.name,
                "spec": row.spec,
                "unit": row.unit,
                "quantity": format(row.quantity.normalize(), "f"),
            }
            for row in rows[:HIT_ITEM_LIMIT]
        ],
    }


def _entry_time(receipt: HardwareReceipt, fallback: datetime) -> datetime:
    return receipt.accepted_at or receipt.created_at or fallback


async def find_duplicate(
    db: AsyncSession,
    *,
    doc_no: str | None,
    items: Sequence[Any],
    supplier: str | None,
    arrived_date: str | None = None,
    trust_doc_no: bool = False,
    now: datetime | None = None,
) -> dict[str, Any] | None:
    """解析结果 → 重复命中摘要；无命中返回 None（调用方照常建草稿）。

    trust_doc_no：单号可信的通道（ERP 流水 Excel 的入库单号）传 True——有
    单号且未命中即判定为新单，不再做内容比对（同品同量的周期性送货不误报）；
    拍照通道单号经 OCR 识别、可能漏读错读，传 False，始终追加内容比对。
    """
    current = now or datetime.now(UTC)
    matched: dict[UUID, tuple[HardwareReceipt, Sequence[HardwareReceiptItem], str]] = {}

    key = normalize_doc_no(doc_no)
    if len(key) >= MIN_DOC_NO_LEN:
        doc_hits = await _find_by_doc_no(db, key)
        items_map = await _items_by_receipt(db, [r.id for r in doc_hits])
        for receipt in doc_hits:
            matched[receipt.id] = (receipt, items_map.get(receipt.id, ()), "doc_no")
    else:
        key = ""

    if not (trust_doc_no and key):
        fingerprint = items_fingerprint(items)
        if fingerprint is not None:
            supplier_key = _norm_supplier(supplier)
            recent = await _find_recent(
                db, since=current - timedelta(days=CONTENT_WINDOW_DAYS)
            )
            candidates = [r for r in recent if r.id not in matched]
            items_map = await _items_by_receipt(db, [r.id for r in candidates])
            for receipt in candidates:
                rows = items_map.get(receipt.id, ())
                old_supplier = _norm_supplier(receipt.supplier_name)
                if supplier_key and old_supplier and supplier_key != old_supplier:
                    continue
                if _arrival_differs(arrived_date, receipt):
                    continue
                if items_fingerprint(rows) != fingerprint:
                    continue
                matched[receipt.id] = (receipt, rows, "content")

    if not matched:
        return None

    ordered = sorted(
        matched.values(),
        key=lambda entry: (
            entry[0].status != "accepted",  # 已入账的排前面
            -_entry_time(entry[0], current).timestamp(),
        ),
    )[:MAX_HITS]
    hits = [_describe(receipt, rows, kind) for receipt, rows, kind in ordered]
    return {
        "doc_no": (doc_no or "").strip() or None,
        "match_kind": "doc_no" if any(h["kind"] == "doc_no" for h in hits) else "content",
        "has_accepted": any(h["status"] == "accepted" for h in hits),
        "hits": hits,
        "checked_at": current.isoformat(),
    }


# ── 暂停 / 继续 / 放弃 ──


async def hold_for_duplicate(
    db: AsyncSession,
    *,
    payload: ReceiptCreate,
    match_rows: Sequence[dict[str, Any]],
    duplicate: dict[str, Any],
    chat_id: str,
    open_id: str,
    extra_fields: dict[str, Any] | None = None,
) -> WarehouseAgentDraft:
    """命中重复：暂停建单——落暂停态草稿 + 发重复提醒卡（会话内自管 commit）。

    本函数**不创建 hardware_receipts**；用户点「继续入库」才由
    continue_after_duplicate 用 pending_payload 建单。
    """
    draft = await draft_flow.create_dialog_draft(
        db,
        scene=draft_flow.HARDWARE_RECEIPT_SCENE,
        fields={
            **(extra_fields or {}),
            "supplier": payload.supplier_name,
            "mode": payload.mode,
            "target_dept": payload.target_dept,
            "rows": list(match_rows),
            "pending_payload": payload.model_dump(mode="json"),
            "duplicate": duplicate,
        },
        open_id=open_id,
        chat_id=chat_id,
    )
    await db.commit()
    # 同一 scene：aligned 带 duplicate 时渲染为重复提醒卡（cards 分发）
    await draft_flow.send_confirm_card(db, draft, chat_id=chat_id, open_id=open_id)
    await db.commit()
    logger.info(
        "五金入库疑似重复已暂停: draft=%s doc_no=%s hits=%d",
        draft.draft_no, duplicate.get("doc_no"), len(duplicate.get("hits") or []),
    )
    return draft


async def _lock_draft(
    db: AsyncSession, draft: WarehouseAgentDraft
) -> WarehouseAgentDraft:
    """草稿行锁 + 重读：并发的「继续/放弃」双击串行化，后到者读到先到者的结果。

    populate_existing 让已加载的 draft 实例刷新为最新行（不用 db.refresh，
    遵守 async 铁律）；行锁随事务结束释放。
    """
    stmt = (
        select(WarehouseAgentDraft)
        .where(WarehouseAgentDraft.id == draft.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    locked = (await db.execute(stmt)).scalar_one_or_none()
    return locked if locked is not None else draft


def _hit_receipt_nos(aligned: dict[str, Any]) -> list[str]:
    """命中单据的单号列表（去空），用于留痕与提示文案。"""
    duplicate = aligned.get("duplicate")
    hits = duplicate.get("hits") if isinstance(duplicate, dict) else None
    return [
        str(h.get("receipt_no") or "")
        for h in (hits or [])
        if isinstance(h, dict) and h.get("receipt_no")
    ]


async def continue_after_duplicate(
    db: AsyncSession, draft: WarehouseAgentDraft, *, operator_open_id: str
) -> confirm.ConfirmOutcome:
    """「继续入库」：用暂存 payload 建入库草稿 + 重发标准确认卡（幂等、防双击）。

    草稿保持 pending_confirm（等待新确认卡上的「确认入账」）；入账不在此发生。
    """
    draft = await _lock_draft(db, draft)
    aligned = dict(draft.aligned or {})
    if draft.status != "pending_confirm":
        return confirm.ConfirmOutcome(
            ok=False, status="invalid", message="该确认已被处理，请勿重复操作"
        )
    raw_payload = aligned.get("pending_payload")
    if not isinstance(raw_payload, dict):
        if aligned.get("receipt_id"):
            # 重复点击「继续入库」：已建过草稿，不再重复建单
            return confirm.ConfirmOutcome(
                ok=True, status="confirmed",
                message="已继续入库，请在确认卡片上核对明细后点「确认入账」",
            )
        await agent_repository.set_agent_draft_status(db, draft, "failed")
        return confirm.ConfirmOutcome(
            ok=False, status="error", message="待入库数据缺失，请重新发送文件/照片"
        )

    acknowledged = _hit_receipt_nos(aligned)
    try:
        payload = ReceiptCreate.model_validate(raw_payload)
        receipt = await hw_service.create_receipt(db, payload)
    except (ValidationError, hw_service.HardwareError) as exc:
        return confirm.ConfirmOutcome(
            ok=False, status="error",
            message=(
                f"继续入库未完成：{exc}\n请重新发送文件/照片，"
                "或到 Web 端「五金出入库」手动登记。"
            ),
        )

    # 留痕：备注追加重复提示（Web 入库台确认入账时可见）
    note = (
        f"疑似与入库单 {'、'.join(acknowledged)} 重复，发起人已确认继续入库"
        if acknowledged
        else ""
    )
    receipt.remark = "；".join(part for part in (payload.remark, note) if part)
    await db.flush()

    new_aligned = {
        k: v for k, v in aligned.items() if k not in ("pending_payload", "duplicate")
    }
    new_aligned.update(
        {
            "receipt_id": str(receipt.id),
            "receipt_no": receipt.receipt_no,
            "supplier": receipt.supplier_name,
            "mode": receipt.mode,
            "target_dept": receipt.target_dept,
        }
    )
    if acknowledged:
        new_aligned["duplicate_acknowledged"] = acknowledged
    draft.aligned = new_aligned  # 重新赋值才触发 JSONB UPDATE
    await db.flush()
    await agent_repository.insert_agent_audit(
        db,
        tool_name=AUDIT_TOOL,
        args_summary={
            "decision": "continue",
            "draft_no": draft.draft_no,
            "receipt_no": receipt.receipt_no,
            "duplicate_of": acknowledged,
            "operator": operator_open_id[:30],
        },
        result_status="ok",
        draft_id=draft.id,
    )
    # pending_confirm → pending_confirm 重发：此时 aligned 已是标准草稿形态，
    # 渲染为标准确认卡（入账仍需用户再点「确认入账」）
    await draft_flow.send_confirm_card(
        db, draft, chat_id=draft.chat_id or None, open_id=draft.created_by_open_id
    )
    return confirm.ConfirmOutcome(
        ok=True, status="confirmed",
        message=(
            f"已继续入库：入库单 {receipt.receipt_no} 草稿已生成，"
            "请在下方新收到的确认卡片核对明细后点「确认入账」"
        ),
    )


async def abandon_duplicate(
    db: AsyncSession, draft: WarehouseAgentDraft, *, operator_open_id: str
) -> confirm.ConfirmOutcome:
    """「放弃入库」：暂停态草稿置 cancelled；入库单从未创建，零残留。"""
    draft = await _lock_draft(db, draft)
    aligned = dict(draft.aligned or {})
    if draft.status != "pending_confirm":
        return confirm.ConfirmOutcome(
            ok=False, status="invalid", message="该确认已被处理，请勿重复操作"
        )
    if aligned.get("receipt_id") and not isinstance(aligned.get("pending_payload"), dict):
        # 与「继续入库」并发：对方已先建单，本卡不再可放弃（到新确认卡上取消）
        return confirm.ConfirmOutcome(
            ok=False, status="denied",
            message=(
                f"本次入库已继续（入库单 {aligned.get('receipt_no') or ''} 已生成），"
                "如需取消请在新的确认卡片上点「取消」"
            ),
        )
    await agent_repository.set_agent_draft_status(db, draft, "cancelled")
    await agent_repository.insert_agent_audit(
        db,
        tool_name=AUDIT_TOOL,
        args_summary={
            "decision": "abandon",
            "draft_no": draft.draft_no,
            "doc_no": (aligned.get("duplicate") or {}).get("doc_no")
            if isinstance(aligned.get("duplicate"), dict)
            else None,
            "duplicate_of": _hit_receipt_nos(aligned),
            "operator": operator_open_id[:30],
        },
        result_status="ok",
        draft_id=draft.id,
    )
    return confirm.ConfirmOutcome(
        ok=True, status="cancelled",
        message="已放弃本次入库，未生成入库单；如之后确需入库可重新发送文件/照片",
    )
