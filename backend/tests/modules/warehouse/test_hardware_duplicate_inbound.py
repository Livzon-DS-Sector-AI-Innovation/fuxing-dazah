"""五金库机器人入库重复入库门 + 入库/出库详情数据契约单测。

覆盖业务回归场景（全离线替身，不触网、不依赖真实数据库）：
1. 查重口径：单号归一后命中已入账/待确认单（已拒收单不参与）；拍照通道无
   单号时按「供应商+物料+数量」内容命中；到货日期不同不误报；ERP 通道有
   单号未命中即新单（周期性同品同量送货不误报）。
2. ERP Excel 链与拍照链：命中即暂停——不建入库单，落暂停态草稿并发重复
   提醒卡；未命中照常建草稿发确认卡（拍照链 OCR 留痕不丢）。
3. 用户选择：继续入库才建草稿并重发标准确认卡（幂等，双击不重复建单）；
   放弃入库零残留；两者并发时先到者生效。
4. 确认门扩展动作分发：仅发起人可操作、过期拒绝、未注册动作照旧拒绝、
   处理器异常不改草稿状态；五金重复动作经 draft_flow 注册后端到端可达。
5. 卡片渲染：重复提醒卡列出命中单据并带「继续入库 / 放弃入库」按钮；
   已知晓重复的标准确认卡带提示行。
6. 详情数据契约：入库单/领料单响应自带逐行明细（「详情」按钮的数据源）。
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi import HTTPException

import app.core.database as core_database
from app.modules.warehouse.agent import cards, confirm
from app.modules.warehouse.agent import repository as agent_repository
from app.modules.warehouse.agent.pipeline import draft_flow
from app.modules.warehouse.ai_config.scenario_store import scenario_store
from app.modules.warehouse.feishu import media, notification
from app.modules.warehouse.hardware import api as hw_api
from app.modules.warehouse.hardware import duplicate_guard as dg
from app.modules.warehouse.hardware import (
    excel_io,
    gateway_excel,
    gateway_inbound,
    receipt_pipeline,
)
from app.modules.warehouse.hardware import matcher as hw_matcher
from app.modules.warehouse.hardware import service as hw_service
from app.modules.warehouse.hardware.api import (
    _receipt_with_items,
    _requisition_response,
)
from app.modules.warehouse.hardware.models import (
    HardwareMaterial,
    HardwareReceipt,
    HardwareReceiptItem,
    HardwareRequisition,
    HardwareRequisitionItem,
)
from app.modules.warehouse.hardware.schemas import ReceiptCreate, ReceiptItemIn
from app.modules.warehouse.models import WarehouseAgentAudit

OWNER = "ou_sender"
CHAT = "oc_chat"
MATERIAL_ID = uuid4()
SUPPLIER = "河北管件有限公司"


class _Result:
    """查询结果替身：同时支持 scalars().all() 与 scalar_one_or_none()。"""

    def __init__(self, rows: list[Any]) -> None:
        self._rows = list(rows)

    def scalars(self) -> _Result:
        return self

    def all(self) -> list[Any]:
        return list(self._rows)

    def scalar_one_or_none(self) -> Any:
        return self._rows[0] if self._rows else None


@dataclass
class _Receipt:
    """入库单替身（查重与两条链只读这些列）。"""

    id: UUID
    receipt_no: str
    status: str = "accepted"
    source: str = "excel"
    supplier_name: str | None = SUPPLIER
    delivery_note_no: str | None = None
    erp_doc_no: str | None = None
    mode: str = "stocked"
    target_dept: str | None = None
    ocr_result: dict[str, Any] | None = None
    remark: str | None = None
    accepted_at: datetime | None = None
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))


@dataclass
class _Item:
    receipt_id: UUID
    name: str
    quantity: Decimal
    material_id: UUID | None = MATERIAL_ID
    spec: str | None = None
    unit: str | None = "个"
    is_deleted: bool = False


@dataclass
class _Draft:
    """确认草稿替身（scene=hardware_receipt）。"""

    aligned: dict[str, Any] = field(default_factory=dict)
    id: UUID = field(default_factory=uuid4)
    draft_no: str = "WR20261225-001"
    scene: str = "hardware_receipt"
    status: str = "pending_confirm"
    created_by_open_id: str = OWNER
    chat_id: str | None = CHAT
    expires_at: datetime = field(
        default_factory=lambda: datetime.now(UTC) + timedelta(minutes=10)
    )
    is_deleted: bool = False


@dataclass
class _Material:
    id: UUID = MATERIAL_ID
    name: str = "不锈钢球阀"
    spec: str | None = "DN25"
    unit: str = "个"
    managed_class: str = "stocked"


@dataclass
class _Match:
    material: _Material | None
    method: str = "erp_code"
    score: Decimal = Decimal("100")
    low_confidence: bool = False


class _QueueDB:
    """按调用顺序回放预设查询结果的假会话，并记录 add/flush/commit。"""

    def __init__(self, results: list[list[Any]] | None = None) -> None:
        self._results = [list(r) for r in (results or [])]
        self.added: list[Any] = []
        self.flushed = 0
        self.commits = 0

    async def execute(self, stmt: Any, params: Any = None) -> _Result:
        rows = self._results.pop(0) if self._results else []
        return _Result(rows)

    def add(self, obj: Any) -> None:
        self.added.append(obj)

    async def flush(self) -> None:
        self.flushed += 1

    async def commit(self) -> None:
        self.commits += 1


class _RoutingDB(_QueueDB):
    """按语句形状路由的假会话：单号查询（带 LIMIT）/ 近期查询 / 明细查询。"""

    def __init__(
        self,
        *,
        doc_hits: list[Any] | None = None,
        recent: list[Any] | None = None,
        items: list[Any] | None = None,
    ) -> None:
        super().__init__()
        self.doc_hits = list(doc_hits or [])
        self.recent = list(recent or [])
        self.items = list(items or [])
        self.calls: list[str] = []
        self.params: list[dict[str, Any]] = []
        self.sqls: list[str] = []

    async def execute(self, stmt: Any, params: Any = None) -> _Result:
        sql = str(stmt).upper()
        if "HARDWARE_RECEIPT_ITEMS" in sql:
            name, rows = "items", self.items
        elif "LIMIT" in sql:
            name, rows = "doc_no", self.doc_hits
        else:
            name, rows = "recent", self.recent
        self.calls.append(name)
        self.params.append(dict(stmt.compile().params))
        self.sqls.append(sql)
        return _Result(rows)


def _lines(*rows: tuple[str, str, str]) -> list[ReceiptItemIn]:
    """按 (品名, 规格, 数量) 造本次识别的物料行（都挂同一主数据，指纹只看数量）。"""
    return [
        ReceiptItemIn(
            material_id=str(MATERIAL_ID), name=name, spec=spec, quantity=Decimal(qty)
        )
        for name, spec, qty in rows
    ]


def _stored(receipt_id: UUID, *rows: tuple[str, str, str]) -> list[_Item]:
    return [
        _Item(
            receipt_id=receipt_id, name=name, spec=spec,
            quantity=Decimal(qty), material_id=MATERIAL_ID,
        )
        for name, spec, qty in rows
    ]


def _card_text(card: dict[str, Any]) -> str:
    return json.dumps(card, ensure_ascii=False)


def _buttons(card: dict[str, Any]) -> list[tuple[str, str]]:
    """卡片上所有按钮的 (文案, value.action)——按钮行是 column_set，按钮在列内。"""
    found: list[tuple[str, str]] = []
    for element in card["body"]["elements"]:
        if element.get("tag") == "column_set":
            for column in element["columns"]:
                for button in column["elements"]:
                    found.append(
                        (str(button["text"]["content"]), str(button["value"]["action"]))
                    )
    return found


def _title(card: dict[str, Any]) -> str:
    return str(card["header"]["title"]["content"])


def _hit(receipt_no: str, *, status: str = "accepted", kind: str = "doc_no") -> dict[str, Any]:
    """一条命中摘要（duplicate_guard._describe 的形状）。"""
    return {
        "kind": kind,
        "receipt_no": receipt_no,
        "status": status,
        "source": "ocr",
        "accepted_at": "2026-12-25T06:30:00+00:00",
        "item_count": 1,
        "items": [
            {"name": "不锈钢球阀", "spec": "DN25", "unit": "个", "quantity": "10"}
        ],
    }


def _duplicate(*hits: dict[str, Any], kind: str = "doc_no") -> dict[str, Any]:
    """一份查重命中摘要（find_duplicate 的返回形状）。"""
    return {
        "doc_no": "RK-001" if kind == "doc_no" else None,
        "match_kind": kind,
        "has_accepted": any(h["status"] == "accepted" for h in hits),
        "hits": list(hits),
        "checked_at": "2026-12-25T06:31:00+00:00",
    }


def _pending_payload(**overrides: Any) -> dict[str, Any]:
    """暂停态草稿暂存的建单数据（ReceiptCreate 的 JSON 形态）。"""
    values: dict[str, Any] = {
        "source": "excel",
        "mode": "stocked",
        "supplier_name": SUPPLIER,
        "delivery_note_no": "RK-001",
        "items": [
            {
                "material_id": str(MATERIAL_ID), "name": "不锈钢球阀",
                "spec": "DN25", "unit": "个", "quantity": "10",
            }
        ],
    }
    values.update(overrides)
    return values


def _held_draft(**payload_overrides: Any) -> _Draft:
    """一张停在重复门上的草稿：暂存待建单数据 + 命中已入账单。"""
    return _Draft(
        aligned={
            "source": "excel",
            "supplier": SUPPLIER,
            "mode": "stocked",
            "rows": [{"ocr_name": "不锈钢球阀", "ocr_spec": "DN25", "quantity": "10"}],
            "pending_payload": _pending_payload(**payload_overrides),
            "duplicate": _duplicate(_hit("WJK-RK-261220-001")),
        }
    )


def _no_row_lock(monkeypatch: pytest.MonkeyPatch) -> None:
    """测试里不做行锁：加锁重读直接返回同一张草稿。"""

    async def _same(db: Any, draft: Any) -> Any:
        return draft

    monkeypatch.setattr(dg, "_lock_draft", _same)


def _as_session(db: Any) -> Any:
    """类型桥：假会话按真实会话传入（测试替身，运行时不做任何事）。"""
    return db


def _as_agent_draft(draft: Any) -> Any:
    """类型桥：草稿替身按 WarehouseAgentDraft 传入。"""
    return draft


def _patch_draft_lookup(
    monkeypatch: pytest.MonkeyPatch, *drafts: _Draft
) -> None:
    """确认门按 draft_id 取草稿：只认这几张（其余返回 None）。"""
    by_id = {d.id: d for d in drafts}

    async def _get(db: Any, draft_id: UUID) -> Any:
        return by_id.get(draft_id)

    monkeypatch.setattr(agent_repository, "get_agent_draft", _get)


class TestNormalizeAndFingerprint:
    """单号归一与物料指纹：同一张单的两种写法必须判为相同。"""

    def test_doc_no_ignores_space_case_and_fullwidth(self) -> None:
        """验证单号比对不受空格、大小写、全角字符影响（OCR 与人工录入的常见噪声）。"""
        assert dg.normalize_doc_no(" rk 2025-1201 ") == "RK2025-1201"
        assert dg.normalize_doc_no("ＲＫ２０２５-１２０１") == "RK2025-1201"
        assert dg.normalize_doc_no(None) == ""

    def test_fingerprint_ignores_row_order_and_qty_notation(self) -> None:
        """验证同一张单行序不同、数量 10 与 10.0 写法不同，指纹仍相同；无行不参与比对。"""
        first = _lines(("球阀", "DN25", "10"), ("闸阀", "DN50", "5.0"))
        second = list(reversed(_lines(("球阀", "DN25", "10.0"), ("闸阀", "DN50", "5"))))
        assert dg.items_fingerprint(first) == dg.items_fingerprint(second)
        assert dg.items_fingerprint([]) is None

    def test_fingerprint_changes_with_quantity_or_material(self) -> None:
        """验证数量或物料不同就是不同的单（补货、换料不会被误判成重复）。"""
        base = dg.items_fingerprint(_lines(("球阀", "DN25", "10")))
        assert base != dg.items_fingerprint(_lines(("球阀", "DN25", "12")))
        other_material = ReceiptItemIn(
            material_id=str(uuid4()), name="球阀", spec="DN25", quantity=Decimal("10")
        )
        assert base != dg.items_fingerprint([other_material])


class TestFindDuplicate:
    """查重口径：哪些既有入库单算重复，哪些必须放过。"""

    async def test_doc_no_hits_only_active_statuses_and_lists_accepted_first(self) -> None:
        """验证单号命中的查询只看已入账/待确认单（已拒收被 SQL 排除），且已入账的排前面。"""
        accepted = _Receipt(
            id=uuid4(), receipt_no="WJK-RK-261225-001", delivery_note_no="RK-001"
        )
        draft = _Receipt(
            id=uuid4(), receipt_no="WJK-RK-261225-002", status="draft",
            delivery_note_no="rk 001",
        )
        db = _RoutingDB(doc_hits=[draft, accepted])

        hit = await dg.find_duplicate(
            db,  # type: ignore[arg-type]
            doc_no="RK-001", items=_lines(("球阀", "DN25", "10")), supplier=SUPPLIER,
            trust_doc_no=True,
        )

        assert hit is not None
        assert hit["match_kind"] == "doc_no" and hit["has_accepted"] is True
        assert [h["receipt_no"] for h in hit["hits"]] == [
            "WJK-RK-261225-001", "WJK-RK-261225-002"
        ]
        # 查询条件带状态白名单（已拒收单被排除）与软删除过滤
        bound = [value for group in db.params for value in group.values()]
        assert ["accepted", "draft"] in bound
        assert "IS_DELETED IS FALSE" in db.sqls[0]
        # 单号可信的通道命中后不再扫近期单
        assert "recent" not in db.calls

    async def test_trusted_doc_no_not_found_is_a_new_order(self) -> None:
        """验证 ERP 通道单号没命中时直接当新单，不做内容比对（周期性同品同量送货不误报）。"""
        same_content = _Receipt(id=uuid4(), receipt_no="WJK-RK-261220-009")
        db = _RoutingDB(
            recent=[same_content],
            items=_stored(same_content.id, ("球阀", "DN25", "10")),
        )

        hit = await dg.find_duplicate(
            db,  # type: ignore[arg-type]
            doc_no="RK-NEW-777", items=_lines(("球阀", "DN25", "10")),
            supplier=SUPPLIER, trust_doc_no=True,
        )

        assert hit is None
        assert "recent" not in db.calls

    async def test_photo_without_doc_no_matches_same_supplier_items_and_qty(self) -> None:
        """验证拍照单没识别到单号时，按供应商+物料+数量内容命中近期的已入账单。"""
        old = _Receipt(id=uuid4(), receipt_no="WJK-RK-261224-001", source="ocr")
        db = _RoutingDB(recent=[old], items=_stored(old.id, ("球阀", "DN25", "10")))

        hit = await dg.find_duplicate(
            db,  # type: ignore[arg-type]
            doc_no=None, items=_lines(("球阀", "DN25", "10.0")), supplier=SUPPLIER,
        )

        assert hit is not None
        assert hit["match_kind"] == "content" and hit["doc_no"] is None
        assert [h["receipt_no"] for h in hit["hits"]] == ["WJK-RK-261224-001"]
        assert hit["hits"][0]["items"][0]["quantity"] == "10"

    async def test_content_match_skipped_when_arrival_dates_differ(self) -> None:
        """验证同供应商同品同量但到货日期不同（如每月固定补货）不被判成重复。"""
        old = _Receipt(
            id=uuid4(), receipt_no="WJK-RK-261201-001", source="ocr",
            ocr_result={"arrived_date": "2026-12-01"},
        )
        db = _RoutingDB(recent=[old], items=_stored(old.id, ("手套", "均码", "100")))

        hit = await dg.find_duplicate(
            db,  # type: ignore[arg-type]
            doc_no=None, items=_lines(("手套", "均码", "100")),
            supplier=SUPPLIER, arrived_date="2026-12-24",
        )

        assert hit is None

    async def test_content_match_skipped_when_supplier_or_quantity_differs(self) -> None:
        """验证供应商不同或数量不同就不是同一张单（别家供货、分批到货照常入库）。"""
        old = _Receipt(id=uuid4(), receipt_no="WJK-RK-261224-002")
        db = _RoutingDB(recent=[old], items=_stored(old.id, ("球阀", "DN25", "10")))
        db_after_supplier = _RoutingDB(
            recent=[old], items=_stored(old.id, ("球阀", "DN25", "10"))
        )

        other_supplier = await dg.find_duplicate(
            db,  # type: ignore[arg-type]
            doc_no=None, items=_lines(("球阀", "DN25", "10")), supplier="山东阀门厂",
        )
        other_qty = await dg.find_duplicate(
            db_after_supplier,  # type: ignore[arg-type]
            doc_no=None, items=_lines(("球阀", "DN25", "20")), supplier=SUPPLIER,
        )

        assert other_supplier is None and other_qty is None

    async def test_short_or_misread_doc_no_falls_back_to_content_scan(self) -> None:
        """验证 OCR 把单号读成 1~2 位短串时不按单号判定，仍走内容比对兜底。"""
        old = _Receipt(
            id=uuid4(), receipt_no="WJK-RK-261224-003", delivery_note_no="1"
        )
        db = _RoutingDB(
            doc_hits=[old], recent=[old], items=_stored(old.id, ("球阀", "DN25", "10"))
        )

        hit = await dg.find_duplicate(
            db,  # type: ignore[arg-type]
            doc_no="1", items=_lines(("球阀", "DN25", "10")), supplier=SUPPLIER,
        )

        assert hit is not None and hit["match_kind"] == "content"
        assert "doc_no" not in db.calls and "recent" in db.calls


class _ChainHarness:
    """两条入库链的替身集合：会话、下载、发卡、建单、草稿流转全部离线。"""

    def __init__(self) -> None:
        self.db = _QueueDB()
        self.sent: list[dict[str, Any]] = []
        self.created_payloads: list[ReceiptCreate] = []
        self.draft_fields: list[dict[str, Any]] = []
        self.cards_for: list[_Draft] = []
        self.lookups: list[dict[str, Any]] = []
        self.receipt_seq = 0

    @asynccontextmanager
    async def session(self) -> AsyncIterator[_QueueDB]:
        yield self.db

    async def download(self, message_id: str, file_key: str) -> bytes:
        return b"\xff\xd8\xff-e0-not-a-real-image"

    def sniff(self, data: bytes) -> str:
        return "jpeg"

    async def send_card(
        self, chat_id: str, card: dict[str, Any], dry_run: bool | None = None
    ) -> str:
        self.sent.append(card)
        return "om_fake"

    async def send_card_to_user(
        self, open_id: str, card: dict[str, Any], dry_run: bool | None = None
    ) -> bool:
        self.sent.append(card)
        return True

    def match_one(
        self, *, name: str, spec: str | None, materials: list[Any], **_: Any
    ) -> _Match:
        return _Match(material=_Material(), method="name_spec", score=Decimal("98"))

    async def load_materials(self, db: Any) -> list[Any]:
        return [_Material()]

    async def create_receipt(
        self, db: Any, payload: ReceiptCreate, *, user: Any = None
    ) -> _Receipt:
        self.created_payloads.append(payload)
        self.receipt_seq += 1
        return _Receipt(
            id=uuid4(),
            receipt_no=f"WJK-RK-261225-{self.receipt_seq:03d}",
            status="draft",
            source=payload.source,
            supplier_name=payload.supplier_name,
            delivery_note_no=payload.delivery_note_no,
            mode=payload.mode,
            target_dept=payload.target_dept,
        )

    async def create_dialog_draft(
        self, db: Any, *, scene: str, fields: dict[str, Any], open_id: str,
        chat_id: str | None = None, **_: Any,
    ) -> _Draft:
        assert scene == draft_flow.HARDWARE_RECEIPT_SCENE
        draft = _Draft(aligned=dict(fields))
        self.draft_fields.append(dict(fields))
        return draft

    async def send_confirm_card(
        self, db: Any, draft: _Draft, *, chat_id: str | None = None,
        open_id: str | None = None,
    ) -> None:
        draft.status = "pending_confirm"
        self.cards_for.append(draft)
        self.sent.append(cards.render_receipt_confirm_card(draft))

    def set_duplicate(
        self, monkeypatch: pytest.MonkeyPatch,
        result: dict[str, Any] | None | Callable[[str | None], dict[str, Any] | None],
    ) -> None:
        """替身查重：记录每次查询参数；result 可按单号给不同结果（多单文件）。"""
        harness = self

        async def fake(db: Any, **kwargs: Any) -> dict[str, Any] | None:
            harness.lookups.append(kwargs)
            if isinstance(result, dict) or result is None:
                return result
            assert callable(result)
            return result(kwargs["doc_no"])

        monkeypatch.setattr(dg, "find_duplicate", fake)


@pytest.fixture
def chain(monkeypatch: pytest.MonkeyPatch) -> _ChainHarness:
    """把两条入库链依赖的外部件全部换成离线替身。"""
    harness = _ChainHarness()
    monkeypatch.setattr(core_database, "async_session_factory", harness.session)
    monkeypatch.setattr(media, "download_im_file", harness.download)
    monkeypatch.setattr(media, "download_im_image", harness.download)
    monkeypatch.setattr(media, "sniff_image_format", harness.sniff)
    monkeypatch.setattr(notification, "send_card", harness.send_card)
    monkeypatch.setattr(notification, "send_card_to_user", harness.send_card_to_user)
    monkeypatch.setattr(hw_matcher, "match_one", harness.match_one)
    monkeypatch.setattr(receipt_pipeline, "load_active_materials", harness.load_materials)
    monkeypatch.setattr(hw_service, "create_receipt", harness.create_receipt)
    monkeypatch.setattr(draft_flow, "create_dialog_draft", harness.create_dialog_draft)
    monkeypatch.setattr(draft_flow, "send_confirm_card", harness.send_confirm_card)
    return harness


def _excel_row(doc_no: str, name: str) -> dict[str, Any]:
    return {
        "name": name, "spec": "DN25", "unit": "个", "quantity": "10",
        "supplier": SUPPLIER, "delivery_note_no": doc_no, "remark": None,
    }


def _parsed_photo(*, delivery_note_no: str | None) -> receipt_pipeline.ParsedReceipt:
    """一次拍照识别 + 四级匹配后的结构化结果（不落库）。"""
    return receipt_pipeline.ParsedReceipt(
        supplier=SUPPLIER,
        delivery_note_no=delivery_note_no,
        arrived_date="2026-12-25",
        remark=None,
        mode="stocked",
        target_dept=None,
        items=_lines(("不锈钢球阀", "DN25", "10")),
        matched_names=["不锈钢球阀"],
        low_confidences=[False],
        match_summary=[
            {
                "ocr_name": "不锈钢球阀", "ocr_spec": "DN25", "quantity": 10.0,
                "matched": "不锈钢球阀", "method": "erp_code", "score": 100.0,
                "low_confidence": False,
            }
        ],
        rows_raw=[],
        matched_stocked=1,
        matched_direct=0,
        unmatched=0,
    )


class TestBotChainsStopOnDuplicate:
    """机器人两条入库链：解析后、建单前过查重门。"""

    async def _send_excel(
        self, chain: _ChainHarness, monkeypatch: pytest.MonkeyPatch, rows: list[dict[str, Any]]
    ) -> None:
        parsed = {
            "header": {"supplier_name": SUPPLIER, "delivery_note_no": None},
            "items": rows,
            "errors": [],
            "skipped_example": 0,
        }
        monkeypatch.setattr(excel_io, "parse_receipt_excel", lambda data, filename: parsed)
        await gateway_excel.process_hardware_excel(
            chat_id=CHAT, chat_type="p2p", open_id=OWNER, message_id="om_1",
            file_key="file_1", file_name="入库流水.xls",
        )

    async def _send_photo(self, chain: _ChainHarness, monkeypatch: pytest.MonkeyPatch, *, doc_no: str | None) -> None:
        parsed = _parsed_photo(delivery_note_no=doc_no)

        async def fake_parse(db: Any, **_: Any) -> receipt_pipeline.ParsedReceipt:
            return parsed

        monkeypatch.setattr(receipt_pipeline, "parse_receipt_image", fake_parse)
        await gateway_inbound.process_hardware_image(
            chat_id=CHAT, chat_type="p2p", open_id=OWNER, message_id="om_2",
            image_key="img_2", user_text="五金入库",
        )

    async def test_excel_duplicate_doc_is_held_before_creating_receipt(
        self, chain: _ChainHarness, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """验证 ERP 单号已入账时再发同一文件：不建入库单，暂停并回重复提醒卡。"""
        chain.set_duplicate(monkeypatch, _duplicate(_hit("WJK-RK-261220-001")))
        await self._send_excel(chain, monkeypatch, [_excel_row("RK-001", "不锈钢球阀")])

        assert chain.created_payloads == []
        assert chain.lookups[0]["doc_no"] == "RK-001"
        assert chain.lookups[0]["trust_doc_no"] is True
        (fields,) = chain.draft_fields
        assert fields["pending_payload"]["source"] == "excel"
        assert fields["duplicate"]["hits"][0]["receipt_no"] == "WJK-RK-261220-001"
        duplicate_cards = [c for c in chain.sent if "疑似重复" in _title(c)]
        assert len(duplicate_cards) == 1
        assert _buttons(duplicate_cards[0]) == [
            ("✅ 继续入库", "dup_continue"), ("❌ 放弃入库", "dup_cancel")
        ]
        assert chain.db.commits >= 2

    async def test_excel_new_doc_creates_draft_and_confirm_card(
        self, chain: _ChainHarness, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """验证单号没入过库时照常建草稿并发标准确认卡（查重门不拦新单）。"""
        chain.set_duplicate(monkeypatch, None)
        await self._send_excel(chain, monkeypatch, [_excel_row("RK-001", "不锈钢球阀")])

        (payload,) = chain.created_payloads
        assert payload.source == "excel" and payload.delivery_note_no == "RK-001"
        (fields,) = chain.draft_fields
        assert "pending_payload" not in fields
        assert fields["receipt_no"] == "WJK-RK-261225-001"
        assert "🔩 五金库入库确认" in _title(chain.sent[-1])
        assert [action for _, action in _buttons(chain.sent[-1])] == ["confirm", "cancel"]

    async def test_excel_mixed_file_holds_only_the_duplicate_doc(
        self, chain: _ChainHarness, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """验证一个文件多张单时逐单过查重门：只暂停重复的那张，其余照常建单。"""
        chain.set_duplicate(
            monkeypatch,
            lambda doc_no: _duplicate(_hit("WJK-RK-261220-001")) if doc_no == "RK-001" else None,
        )
        await self._send_excel(
            chain, monkeypatch,
            [_excel_row("RK-001", "不锈钢球阀"), _excel_row("RK-002", "闸阀")],
        )

        assert [p.delivery_note_no for p in chain.created_payloads] == ["RK-002"]
        held = [f for f in chain.draft_fields if "pending_payload" in f]
        assert len(held) == 1 and held[0]["erp_doc_no"] == "RK-001"
        assert [_title(c) for c in chain.sent if "疑似重复" in _title(c)] == [
            "⚠️ 五金库入库 · 疑似重复，已暂停"
        ]

    async def test_photo_duplicate_is_held_with_content_scan(
        self, chain: _ChainHarness, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """验证送货单照片再拍一次：不建入库单；拍照链始终带供应商/到货日期做内容比对。"""
        chain.set_duplicate(
            monkeypatch, _duplicate(_hit("WJK-RK-261224-001"), kind="content")
        )
        await self._send_photo(chain, monkeypatch, doc_no=None)

        assert chain.created_payloads == []
        lookup = chain.lookups[0]
        assert lookup["doc_no"] is None and lookup["trust_doc_no"] is False
        assert lookup["supplier"] == SUPPLIER and lookup["arrived_date"] == "2026-12-25"
        (fields,) = chain.draft_fields
        assert fields["source"] == "ocr"
        assert fields["pending_payload"]["ocr_result"]["supplier"] == SUPPLIER
        assert any("疑似重复" in _title(c) for c in chain.sent)
        assert not any("五金入库未完成" in _title(c) for c in chain.sent)

    async def test_photo_new_order_creates_draft_with_ocr_trace(
        self, chain: _ChainHarness, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """验证新照片照常建草稿发确认卡，且 OCR 留痕（识别原文+匹配置信度）不丢。"""
        chain.set_duplicate(monkeypatch, None)
        await self._send_photo(chain, monkeypatch, doc_no="RK-NEW-5")

        (payload,) = chain.created_payloads
        assert payload.source == "ocr" and payload.delivery_note_no == "RK-NEW-5"
        assert payload.ocr_result is not None
        assert payload.ocr_result["arrived_date"] == "2026-12-25"
        (fields,) = chain.draft_fields
        assert fields["receipt_no"] == "WJK-RK-261225-001"
        assert fields["rows"][0]["ocr_name"] == "不锈钢球阀"
        assert "🔩 五金库入库确认" in _title(chain.sent[-1])


class TestWebOcrDraftKeepsTrace:
    """Web 拍照入库走同一个 payload 构造：留痕口径不能因为拆分而变。"""

    async def test_build_ocr_draft_writes_ocr_result_on_receipt(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """验证 Web 端 build_ocr_draft 拆分后仍把 OCR 留痕写进入库单，摘要口径不变。"""
        parsed = _parsed_photo(delivery_note_no="RK-9")

        async def fake_parse(db: Any, **_: Any) -> receipt_pipeline.ParsedReceipt:
            return parsed

        captured: dict[str, Any] = {}

        async def fake_create(db: Any, payload: ReceiptCreate, *, user: Any = None) -> Any:
            captured["payload"] = payload
            return _Receipt(
                id=uuid4(), receipt_no="WJK-RK-261225-009", status="draft",
                source="ocr", delivery_note_no=payload.delivery_note_no,
            )

        monkeypatch.setattr(receipt_pipeline, "parse_receipt_image", fake_parse)
        monkeypatch.setattr(hw_service, "create_receipt", fake_create)
        receipt, summary = await receipt_pipeline.build_ocr_draft(
            _QueueDB(), image_b64="x", auto_accept=False  # type: ignore[arg-type]
        )

        payload: ReceiptCreate = captured["payload"]
        assert payload.ocr_result == parsed.ocr_result()
        assert summary["receipt_no"] == receipt.receipt_no
        assert summary["rows"] == parsed.match_summary
        assert summary["matched_stocked"] == 1


class TestUserDecision:
    """用户在重复提醒卡上的两个选择。"""

    @pytest.fixture
    def created(self, monkeypatch: pytest.MonkeyPatch) -> list[_Receipt]:
        """替身建单：返回带新单号的草稿单并记录调用。"""
        made: list[_Receipt] = []

        async def fake_create(db: Any, payload: ReceiptCreate, *, user: Any = None) -> _Receipt:
            receipt = _Receipt(
                id=uuid4(), receipt_no=f"WJK-RK-261225-0{len(made) + 10:02d}",
                status="draft", source=payload.source,
                supplier_name=payload.supplier_name,
                delivery_note_no=payload.delivery_note_no,
            )
            made.append(receipt)
            return receipt

        monkeypatch.setattr(hw_service, "create_receipt", fake_create)
        return made

    async def test_continue_creates_draft_and_resends_standard_card(
        self, monkeypatch: pytest.MonkeyPatch, created: list[_Receipt]
    ) -> None:
        """验证点「继续入库」才建入库草稿、重发标准确认卡，并留痕（备注+草稿+审计）。"""
        _no_row_lock(monkeypatch)
        sent: list[Any] = []

        async def fake_send(db: Any, draft: Any, **_: Any) -> None:
            sent.append(draft)

        monkeypatch.setattr(draft_flow, "send_confirm_card", fake_send)
        draft = _held_draft()
        db = _QueueDB()

        outcome = await dg.continue_after_duplicate(_as_session(db), _as_agent_draft(draft), operator_open_id=OWNER)

        assert outcome.ok and "WJK-RK-261225-010" in outcome.message
        # 仍停在 pending_confirm：入账要等新确认卡上的「确认入账」，这里不动账
        assert draft.status == "pending_confirm"
        assert sent == [draft]
        assert draft.aligned["receipt_id"] == str(created[0].id)
        assert "pending_payload" not in draft.aligned and "duplicate" not in draft.aligned
        assert draft.aligned["duplicate_acknowledged"] == ["WJK-RK-261220-001"]
        assert created[0].remark == "疑似与入库单 WJK-RK-261220-001 重复，发起人已确认继续入库"
        audit = db.added[0]
        assert isinstance(audit, WarehouseAgentAudit)
        assert audit.tool_name == dg.AUDIT_TOOL
        assert audit.args_summary["decision"] == "continue"
        assert audit.args_summary["duplicate_of"] == ["WJK-RK-261220-001"]

    async def test_continue_keeps_original_remark_and_is_idempotent_on_double_click(
        self, monkeypatch: pytest.MonkeyPatch, created: list[_Receipt]
    ) -> None:
        """验证双击「继续入库」只建一张草稿；原备注保留，重复提示追加在后面。"""
        _no_row_lock(monkeypatch)

        async def fake_send(db: Any, draft: Any, **_: Any) -> None:
            return None

        monkeypatch.setattr(draft_flow, "send_confirm_card", fake_send)
        draft = _held_draft(remark="ERP 导入（入库流水.xls）")

        first = await dg.continue_after_duplicate(_as_session(_QueueDB()), _as_agent_draft(draft), operator_open_id=OWNER)
        second = await dg.continue_after_duplicate(_as_session(_QueueDB()), _as_agent_draft(draft), operator_open_id=OWNER)

        assert first.ok and second.ok
        assert len(created) == 1
        assert created[0].remark == (
            "ERP 导入（入库流水.xls）；疑似与入库单 WJK-RK-261220-001 重复，发起人已确认继续入库"
        )

    async def test_continue_failure_keeps_draft_pending_for_retry(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """验证建单被业务护栏拦下时：原因直达用户，草稿保持可重试（仍可放弃）。"""
        _no_row_lock(monkeypatch)
        sent: list[Any] = []

        async def broken_create(db: Any, payload: ReceiptCreate, *, user: Any = None) -> Any:
            raise hw_service.HardwareError("存在未匹配行，不可建单", status_code=422)

        async def fake_send(db: Any, draft: Any, **_: Any) -> None:
            sent.append(draft)

        monkeypatch.setattr(hw_service, "create_receipt", broken_create)
        monkeypatch.setattr(draft_flow, "send_confirm_card", fake_send)
        draft = _held_draft()

        outcome = await dg.continue_after_duplicate(_as_session(_QueueDB()), _as_agent_draft(draft), operator_open_id=OWNER)

        assert not outcome.ok and outcome.status == "error"
        assert "存在未匹配行" in outcome.message
        assert draft.status == "pending_confirm" and sent == []

    async def test_continue_without_stored_payload_fails_the_draft(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """验证草稿丢了暂存数据（无法建单）时置 failed 并提示重发，而不是静默成功。"""
        _no_row_lock(monkeypatch)
        draft = _Draft(aligned={"source": "excel"})

        outcome = await dg.continue_after_duplicate(_as_session(_QueueDB()), _as_agent_draft(draft), operator_open_id=OWNER)

        assert not outcome.ok and draft.status == "failed"
        assert "重新发送" in outcome.message

    async def test_abandon_cancels_draft_and_never_creates_receipt(
        self, monkeypatch: pytest.MonkeyPatch, created: list[_Receipt]
    ) -> None:
        """验证点「放弃入库」：草稿作废、不建入库单（零残留），并记一条放弃审计。"""
        _no_row_lock(monkeypatch)
        draft = _held_draft()
        db = _QueueDB()

        outcome = await dg.abandon_duplicate(_as_session(db), _as_agent_draft(draft), operator_open_id=OWNER)

        assert outcome.ok and outcome.status == "cancelled"
        assert draft.status == "cancelled" and created == []
        audit = db.added[0]
        assert isinstance(audit, WarehouseAgentAudit)
        assert audit.args_summary["decision"] == "abandon"

    async def test_abandon_refused_once_already_continued(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """验证与「继续入库」并发时：对方已先建单，这张卡不能再放弃（引导去新卡取消）。"""
        _no_row_lock(monkeypatch)
        draft = _Draft(aligned={"receipt_id": str(uuid4()), "receipt_no": "WJK-RK-261225-001"})

        outcome = await dg.abandon_duplicate(_as_session(_QueueDB()), _as_agent_draft(draft), operator_open_id=OWNER)

        assert not outcome.ok and draft.status == "pending_confirm"
        assert "已继续" in outcome.message

    async def test_continue_refused_once_abandoned(
        self, monkeypatch: pytest.MonkeyPatch, created: list[_Receipt]
    ) -> None:
        """验证已放弃的草稿不能再被「继续入库」（不会冒出一张入库单）。"""
        _no_row_lock(monkeypatch)
        draft = _held_draft()
        draft.status = "cancelled"

        outcome = await dg.continue_after_duplicate(_as_session(_QueueDB()), _as_agent_draft(draft), operator_open_id=OWNER)

        assert not outcome.ok and created == []


class TestConfirmGateDispatch:
    """确认门的场景扩展动作：校验链在前，处理器在后。"""

    @pytest.fixture
    def draft(self, monkeypatch: pytest.MonkeyPatch) -> _Draft:
        """一张测试场景的待确认草稿，确认门按 id 能取到它。"""
        created = _Draft(scene="test_dup_scene")
        _patch_draft_lookup(monkeypatch, created)
        return created

    def _value(self, draft: _Draft, action: str) -> dict[str, Any]:
        return {"scene": draft.scene, "draft_id": str(draft.id), "action": action}

    async def test_registered_action_dispatched_only_to_requester(
        self, draft: _Draft
    ) -> None:
        """验证扩展动作经确认门分发：非发起人被拒且不触达处理器，发起人点击才执行并留审计。"""
        operators: list[str] = []

        async def handler(db: Any, d: Any, operator_open_id: str) -> confirm.ConfirmOutcome:
            operators.append(operator_open_id)
            return confirm.ConfirmOutcome(ok=True, status="confirmed", message="已处理")

        confirm.register_confirm_action("test_dup_scene", "go", handler)
        try:
            db = _QueueDB()
            denied = await confirm.handle_action(
                _as_session(db), value=self._value(draft, "go"), operator_open_id="ou_someone_else"
            )
            allowed = await confirm.handle_action(
                _as_session(db), value=self._value(draft, "go"), operator_open_id=OWNER
            )
        finally:
            confirm.unregister_confirm_action("test_dup_scene", "go")

        assert denied.status == "denied" and operators == [OWNER]
        assert allowed.ok and allowed.message == "已处理"
        audits = [a for a in db.added if isinstance(a, WarehouseAgentAudit)]
        assert [a.result_status for a in audits] == ["denied", "ok"]

    async def test_expired_draft_rejected_before_handler(self, draft: _Draft) -> None:
        """验证草稿过期时扩展动作不执行（与内置 confirm/cancel 同一条 TTL 校验）。"""
        called: list[str] = []

        async def handler(db: Any, d: Any, operator_open_id: str) -> confirm.ConfirmOutcome:
            called.append("ran")
            return confirm.ConfirmOutcome(ok=True, status="confirmed", message="x")

        confirm.register_confirm_action("test_dup_scene", "go", handler)
        try:
            draft.expires_at = datetime.now(UTC) - timedelta(seconds=1)
            outcome = await confirm.handle_action(
                _as_session(_QueueDB()), value=self._value(draft, "go"), operator_open_id=OWNER
            )
        finally:
            confirm.unregister_confirm_action("test_dup_scene", "go")

        assert outcome.status == "expired" and called == []
        assert draft.status == "expired"

    async def test_unregistered_action_still_rejected_as_unknown(self, draft: _Draft) -> None:
        """验证没注册过的动作名照旧按「未知操作」拒绝（其它场景行为不变）。"""
        outcome = await confirm.handle_action(
            _as_session(_QueueDB()), value=self._value(draft, "nope"), operator_open_id=OWNER
        )

        assert not outcome.ok and outcome.status == "invalid"
        assert "未知操作" in outcome.message

    async def test_builtin_cancel_untouched_by_action_hook(self, draft: _Draft) -> None:
        """验证内置「取消」不受扩展动作影响：照旧作废草稿。"""
        outcome = await confirm.handle_action(
            _as_session(_QueueDB()), value=self._value(draft, "cancel"), operator_open_id=OWNER
        )

        assert outcome.ok and draft.status == "cancelled"

    async def test_handler_exception_returns_error_without_state_change(
        self, draft: _Draft
    ) -> None:
        """验证处理器抛未预期异常：用户拿到失败提示，草稿状态不被确认门擅改。"""
        async def handler(db: Any, d: Any, operator_open_id: str) -> confirm.ConfirmOutcome:
            raise RuntimeError("boom")

        confirm.register_confirm_action("test_dup_scene", "go", handler)
        try:
            db = _QueueDB()
            outcome = await confirm.handle_action(
                _as_session(db), value=self._value(draft, "go"), operator_open_id=OWNER
            )
        finally:
            confirm.unregister_confirm_action("test_dup_scene", "go")

        assert not outcome.ok and outcome.status == "error"
        assert draft.status == "pending_confirm"
        audits = [a for a in db.added if isinstance(a, WarehouseAgentAudit)]
        assert audits[-1].error_code == "action_error"

    async def test_hardware_actions_are_wired_through_the_gate(
        self, chain: _ChainHarness, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """验证 draft_flow 注册的两个五金动作端到端可达：继续→建草稿+重发确认卡；放弃→作废。"""
        _no_row_lock(monkeypatch)
        held = _held_draft()
        other = _held_draft()
        _patch_draft_lookup(monkeypatch, held, other)
        value = {"scene": "hardware_receipt", "draft_id": str(held.id), "action": "dup_continue"}

        continued = await confirm.handle_action(_as_session(_QueueDB()), value=value, operator_open_id=OWNER)
        abandoned = await confirm.handle_action(
            _as_session(_QueueDB()),
            value={**value, "draft_id": str(other.id), "action": "dup_cancel"},
            operator_open_id=OWNER,
        )

        assert continued.ok and len(chain.created_payloads) == 1
        assert chain.cards_for == [held]
        assert abandoned.ok and other.status == "cancelled"
        assert len(chain.created_payloads) == 1

    def test_duplicate_actions_registered_at_import(self) -> None:
        """验证应用启动（draft_flow 导入）即注册好两个动作——按钮点下来有处理器可分发。"""
        keys = set(confirm._confirm_actions)
        assert {("hardware_receipt", "dup_continue"), ("hardware_receipt", "dup_cancel")} <= keys

    async def test_gateway_routes_duplicate_buttons_to_confirm_gate(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """验证飞书卡片回调把重复卡按钮经确认门分发（不误入后台提交路径），并把结果回写到原卡。"""
        import asyncio

        from app.modules.warehouse.agent import gateway

        held = _held_draft()
        _patch_draft_lookup(monkeypatch, held)
        _no_row_lock(monkeypatch)
        db = _QueueDB()

        @asynccontextmanager
        async def session() -> AsyncIterator[_QueueDB]:
            yield db

        patched: list[tuple[str, dict[str, Any]]] = []

        async def fake_patch(message_id: str, ok: bool, message: str) -> None:
            patched.append((message_id, gateway._result_card(ok, message)))

        background_before = len(gateway._background_tasks)
        monkeypatch.setattr(gateway, "_db_session", session)
        monkeypatch.setattr(gateway, "_patch_action_result", fake_patch)
        event = {
            "action": {
                "value": {
                    "scene": "hardware_receipt",
                    "draft_id": str(held.id),
                    "action": "dup_cancel",
                }
            },
            "operator": {"open_id": OWNER},
            "context": {"open_message_id": "om_duplicate_card"},
        }

        reply = await gateway.handle_card_action_trigger(event)
        await asyncio.sleep(0)  # 让「回写原卡」的 task 跑完

        assert reply is None  # 纯 ACK：结果通过 PATCH 原卡呈现
        assert held.status == "cancelled"
        assert len(gateway._background_tasks) == background_before  # 放弃不触发后台提交
        ((message_id, card),) = patched
        assert message_id == "om_duplicate_card"
        assert "已放弃" in _card_text(card) and _buttons(card) == []


class TestCardRendering:
    """重复提醒卡与带重复提示的标准确认卡。"""

    def test_duplicate_card_lists_hits_with_continue_and_abandon(self) -> None:
        """验证重复提醒卡：红色警示、列出已入账命中单及其明细，按钮是继续/放弃而非确认入账。"""
        draft = _Draft(
            aligned={
                "supplier": SUPPLIER,
                "rows": [{"ocr_name": "不锈钢球阀"}],
                "duplicate": _duplicate(_hit("WJK-RK-261220-001")),
            }
        )

        card = cards.render_receipt_confirm_card(draft)

        assert card["header"]["template"] == "red"
        assert "疑似重复" in _title(card)
        text = _card_text(card)
        assert "RK-001" in text and "WJK-RK-261220-001" in text
        assert "已入账" in text and "单号一致" in text and "不锈钢球阀" in text
        assert _buttons(card) == [
            ("✅ 继续入库", "dup_continue"), ("❌ 放弃入库", "dup_cancel")
        ]

    def test_duplicate_card_without_accepted_hit_uses_warning_tone(self) -> None:
        """验证只命中待确认草稿（还没入账）时用橙色提醒，并标明是「待确认草稿」。"""
        draft = _Draft(
            aligned={
                "rows": [],
                "duplicate": _duplicate(
                    _hit("WJK-RK-261224-009", status="draft", kind="content"),
                    kind="content",
                ),
            }
        )

        card = cards.render_receipt_confirm_card(draft)

        assert card["header"]["template"] == "orange"
        text = _card_text(card)
        assert "待确认草稿" in text and "内容一致" in text and "未识别" in text

    def test_standard_card_flags_acknowledged_duplicate(self) -> None:
        """验证用户选了继续之后的标准确认卡：带「疑似重复」提示行，按钮仍是确认入账/取消。"""
        draft = _Draft(
            aligned={
                "receipt_no": "WJK-RK-261225-010",
                "supplier": SUPPLIER,
                "mode": "stocked",
                "rows": [{"ocr_name": "不锈钢球阀", "ocr_spec": "DN25", "quantity": "10", "matched": "不锈钢球阀"}],
                "duplicate_acknowledged": ["WJK-RK-261220-001"],
            }
        )

        card = cards.render_receipt_confirm_card(draft)

        assert "🔩 五金库入库确认" in _title(card)
        assert "疑似重复" in _card_text(card) and "WJK-RK-261220-001" in _card_text(card)
        assert [action for _, action in _buttons(card)] == ["confirm", "cancel"]

    def test_standard_card_without_duplicate_metadata_is_unchanged(self) -> None:
        """验证普通草稿的标准确认卡不带任何重复提示（存量行为不变）。"""
        draft = _Draft(aligned={"receipt_no": "WJK-RK-261225-011", "rows": []})

        card = cards.render_receipt_confirm_card(draft)

        assert "疑似重复" not in _card_text(card)


class TestDetailPayloadContract:
    """「详情」按钮的数据源：入库单/领料单响应自带逐行明细。"""

    async def test_receipt_detail_carries_item_name_spec_unit_and_qty(self) -> None:
        """验证入库详情逐行带品名/规格/单位/数量与物料编码（未挂主数据的直发行也能展示）。"""
        material = HardwareMaterial(
            id=MATERIAL_ID, code="P-001", name="不锈钢球阀", spec="DN25", unit="个",
            category="金属阀门", managed_class="stocked", safety_stock=Decimal("0"),
            active=True,
        )
        now = datetime.now(UTC)
        receipt = HardwareReceipt(
            id=uuid4(), receipt_no="WJK-RK-261225-001", source="ocr", mode="stocked",
            status="accepted", supplier_name=SUPPLIER, created_at=now,
            reconcile_status="none", auto_accepted=False,
        )
        rows = [
            HardwareReceiptItem(
                id=uuid4(), receipt_id=receipt.id, material_id=material.id,
                name="不锈钢球阀", spec="DN25", unit="个", quantity=Decimal("10"),
                created_at=now,
            ),
            HardwareReceiptItem(
                id=uuid4(), receipt_id=receipt.id, material_id=None,
                name="封箱胶带", unit="卷", quantity=Decimal("4"), created_at=now,
            ),
        ]

        payload = await _receipt_with_items(_as_session(_QueueDB([[rows[0], rows[1]], [material]])), receipt)

        data = payload.model_dump(mode="json")
        assert data["receipt_no"] == "WJK-RK-261225-001" and data["status"] == "accepted"
        assert [
            (i["name"], i["spec"], i["unit"], i["quantity"])
            for i in data["items"]
        ] == [("不锈钢球阀", "DN25", "个", "10"), ("封箱胶带", None, "卷", "4")]
        assert data["items"][0]["material_code"] == "P-001"

    async def test_requisition_detail_carries_need_and_issued_qty(self) -> None:
        """验证出库（领料单）详情逐行带物料/规格/单位与需求数、实发数。"""
        material = HardwareMaterial(
            id=MATERIAL_ID, code="P-001", name="不锈钢球阀", spec="DN25", unit="个",
            category="金属阀门", managed_class="stocked", safety_stock=Decimal("0"),
            active=True,
        )
        now = datetime.now(UTC)
        req = HardwareRequisition(
            id=uuid4(), req_no="WJK-LY-261225-001", dept_name="发酵", applicant="张三",
            req_type="normal", status="issued", created_at=now,
        )
        rows = [
            HardwareRequisitionItem(
                id=uuid4(), requisition_id=req.id, material_id=material.id,
                need_qty=Decimal("6"), issued_qty=Decimal("6"), created_at=now,
            )
        ]

        data = await _requisition_response(_as_session(_QueueDB([rows, [material]])), req)

        (item,) = data["items"]
        assert data["req_no"] == "WJK-LY-261225-001"
        assert (item["material_name"], item["spec"], item["unit"]) == ("不锈钢球阀", "DN25", "个")
        assert (item["need_qty"], item["issued_qty"]) == ("6", "6")


def _patch_photo_recognition(
    monkeypatch: pytest.MonkeyPatch,
    rows: list[tuple[str, str, float]],
    *,
    unmatched: set[str],
) -> None:
    """让真实的 parse_receipt_image 跑起来：只替身旋图、识别器与匹配器。

    rows 为 (品名, 规格, 数量)；品名在 unmatched 里的行视为清单外（四级匹配
    都对不上物资清单）。
    """
    from app.modules.warehouse.hardware import recognizer as hw_recognizer
    from app.modules.warehouse.hardware.recognizer import (
        HardwareRecognizedReceipt,
        RecognizedRow,
    )

    recognized = HardwareRecognizedReceipt(
        supplier=SUPPLIER, delivery_note_no="RK-EXCL-1", arrived_date="2026-12-28",
        rows=[RecognizedRow(name=n, spec=s, quantity=q, unit="个") for n, s, q in rows],
    )

    async def _no_rotate(b64: str, ct: str) -> tuple[str, str]:
        return b64, ct

    async def _recognize(b64: str, ct: str) -> HardwareRecognizedReceipt:
        return recognized

    def match_one(*, name: str, spec: str | None, materials: list[Any], **_: Any) -> _Match:
        if name in unmatched:
            return _Match(material=None, method="unmatched", score=Decimal("0"), low_confidence=True)
        return _Match(material=_Material(), method="name_spec", score=Decimal("98"))

    monkeypatch.setattr(hw_recognizer, "rotate_image_if_needed", _no_rotate)
    monkeypatch.setattr(hw_recognizer, "recognize_hardware_receipt", _recognize)
    monkeypatch.setattr(scenario_store, "is_enabled", lambda _: True)
    monkeypatch.setattr(hw_matcher, "match_one", match_one)


class TestPhotoExcludesUnmatchedRows:
    """拍照对话链：清单外行不建单。

    真机（2026-12-28）：送货单 31 行匹配 16 行，确认卡上 15 行「未匹配」一起
    建进了草稿，点「确认入账」即被「共用类行必须匹配主数据：UPVC 焊接板」409
    拦下，重发再撞同一护栏。Excel 链早已剔除清单外行，拍照链的 exclude_unmatched
    参数却没有任何调用方传过 True。本组让真实的 parse_receipt_image 跑起来，
    只替身识别器与匹配器。
    """

    async def _send_photo(
        self,
        chain: _ChainHarness,
        monkeypatch: pytest.MonkeyPatch,
        rows: list[tuple[str, str, float]],
        *,
        unmatched: set[str],
        duplicate: dict[str, Any] | None = None,
    ) -> None:
        _patch_photo_recognition(monkeypatch, rows, unmatched=unmatched)
        chain.set_duplicate(monkeypatch, duplicate)
        await gateway_inbound.process_hardware_image(
            chat_id=CHAT, chat_type="p2p", open_id=OWNER, message_id="om_3",
            image_key="img_3", user_text="五金入库",
        )

    async def test_only_matched_rows_are_drafted_and_excluded_rows_are_reported(
        self, chain: _ChainHarness, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """验证 3 行里 1 行清单外：草稿只含 2 行匹配行（每行都挂主数据，确认入账不再 409），
        确认卡列出被剔除的行并告知去哪登记。"""
        await self._send_photo(
            chain, monkeypatch,
            [("不锈钢球阀", "DN25", 10), ("UPVC 焊接板", "1000*2000*3", 2), ("不锈钢弯头", "DN32", 4)],
            unmatched={"UPVC 焊接板"},
        )

        (payload,) = chain.created_payloads
        # 匹配行的 name 取主数据名；按 OCR 留痕核对哪些行进了单
        assert len(payload.items) == 2
        assert payload.ocr_result is not None
        assert [r["ocr_name"] for r in payload.ocr_result["match_summary"]] == ["不锈钢球阀", "不锈钢弯头"]
        assert all(i.material_id for i in payload.items), "清单外行进草稿就会被 accept 的共用类护栏拦下"
        (fields,) = chain.draft_fields
        assert [r["ocr_name"] for r in fields["rows"]] == ["不锈钢球阀", "不锈钢弯头"]
        assert [r["ocr_name"] for r in fields["excluded_rows"]] == ["UPVC 焊接板"]
        text = _card_text(chain.sent[-1])
        assert "未纳入本次入库" in text and "UPVC 焊接板" in text
        # 清单外行已不在本单内：不再提示「未匹配行可修正后再确认」
        assert "未匹配" not in text and "低置信行可在 Web 入库台修正后再确认" in text
        assert not any("五金入库未完成" in _title(c) for c in chain.sent)

    async def test_all_rows_unmatched_replies_without_creating_draft(
        self, chain: _ChainHarness, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """验证整张单都是清单外物料：不建空草稿，直接回复原因与去处。"""
        await self._send_photo(
            chain, monkeypatch,
            [("ABS 闷盖", "DN80", 10), ("UPVC 板", "1300*2000*3", 1)],
            unmatched={"ABS 闷盖", "UPVC 板"},
        )

        assert chain.created_payloads == [] and chain.draft_fields == []
        assert any("五金入库未完成" in _title(c) for c in chain.sent)
        text = _card_text(chain.sent[-1])
        assert "均不在五金库物资清单内" in text and "ABS 闷盖" in text and "UPVC 板" in text

    async def test_duplicate_hold_carries_excluded_rows_through_real_continue(
        self, chain: _ChainHarness, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """验证疑似重复暂停后点「继续入库」：暂停期间不建单；真跑 continue_after_duplicate，
        建出的单只含匹配行，新发的确认卡仍列出被剔除的行。同一张单重发是常态
        （卡片过期/点错后重拍），这条路上的剔除提示不能丢。"""
        _no_row_lock(monkeypatch)
        await self._send_photo(
            chain, monkeypatch,
            [("不锈钢球阀", "DN25", 10), ("UPVC 焊接板", "1000*2000*3", 2)],
            unmatched={"UPVC 焊接板"},
            duplicate=_duplicate(_hit("WJK-RK-261224-001"), kind="content"),
        )

        assert chain.created_payloads == []  # 暂停：点「继续入库」之前不建单
        held = chain.cards_for[-1]
        outcome = await dg.continue_after_duplicate(
            _as_session(chain.db), _as_agent_draft(held), operator_open_id=OWNER
        )

        assert outcome.ok
        (payload,) = chain.created_payloads
        assert [i.name for i in payload.items] == ["不锈钢球阀"]
        assert "pending_payload" not in held.aligned, "继续入库后应回到标准草稿形态"
        assert [r["ocr_name"] for r in held.aligned["excluded_rows"]] == ["UPVC 焊接板"]
        text = _card_text(chain.sent[-1])
        assert "🔩 五金库入库确认" in _title(chain.sent[-1])
        assert "未纳入本次入库" in text and "UPVC 焊接板" in text and "未匹配" not in text


class TestPhotoModelFailure:
    """拍照对话链的模型故障出口：识别调用超时/报错时，用户必须收到失败卡。"""

    async def test_recognition_failure_replies_failure_card_without_draft(
        self, chain: _ChainHarness, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """验证模型识别调用失败（线上现状：读超时 120 秒、重试 3 次后抛错，约 6 分钟）
        时，机器人回红色失败卡、不建入库单——用户在飞书里看得到失败原因，
        而不是一直停在「正在识别」。反过来说：飞书里连失败卡都没有，就不是
        普通超时（任务在识别期间随进程重启丢失，或失败卡本身发送失败）。"""
        from app.modules.warehouse.agent import llm_client
        from app.modules.warehouse.hardware import recognizer as hw_recognizer

        async def _no_rotate(b64: str, ct: str) -> tuple[str, str]:
            return b64, ct

        async def _model_gave_up(*_: Any, **__: Any) -> Any:
            raise llm_client.WarehouseLLMError(
                "LLM 调用失败（已尝试 3 次）: LLM 网关服务端错误 (status=500)"
            )

        monkeypatch.setattr(hw_recognizer, "rotate_image_if_needed", _no_rotate)
        monkeypatch.setattr(hw_recognizer, "recognize_hardware_receipt", _model_gave_up)
        monkeypatch.setattr(scenario_store, "is_enabled", lambda _: True)

        await gateway_inbound.process_hardware_image(
            chat_id=CHAT, chat_type="p2p", open_id=OWNER, message_id="om_4",
            image_key="img_4", user_text="五金入库",
        )

        assert chain.created_payloads == [] and chain.draft_fields == []
        failure = [c for c in chain.sent if "五金入库未完成" in _title(c)]
        assert len(failure) == 1
        text = _card_text(failure[0])
        assert "识别失败" in text and "已尝试 3 次" in text
        assert "Web 端「五金出入库」手动登记" in text


class _FakeUpload:
    """UploadFile 替身：接口只用到 read() 与 content_type。"""

    content_type = "image/jpeg"

    async def read(self) -> bytes:
        return b"\xff\xd8\xff-e0-not-a-real-image"


class TestWebOcrExcludesUnmatchedRows:
    """Web「拍照 OCR 入库」（POST /receipts/ocr）：清单外行同样不进草稿。

    对话链修完后这条链还在把未匹配行留进草稿：Web 确认弹窗只能从清单里改选
    物料、删不了行，清单里真没有的行（UPVC 焊接板…）让整单永远入不了账。
    本组让 parse_receipt_image → build_ocr_draft → ocr_receipt 接口函数全程
    真跑，只替身识别器、匹配器与建单。
    """

    def _setup(
        self,
        monkeypatch: pytest.MonkeyPatch,
        rows: list[tuple[str, str, float]],
        *,
        unmatched: set[str],
    ) -> list[ReceiptCreate]:
        """替身识别/匹配/建单，返回建单捕获列表（接口真跑，建没建单一目了然）。"""
        _patch_photo_recognition(monkeypatch, rows, unmatched=unmatched)
        created: list[ReceiptCreate] = []

        async def fake_create(
            db: Any, payload: ReceiptCreate, *, user: Any = None
        ) -> HardwareReceipt:
            created.append(payload)
            return HardwareReceipt(
                id=uuid4(), receipt_no="WJK-RK-261228-009", source="ocr", mode=payload.mode,
                status="draft", supplier_name=payload.supplier_name,
                delivery_note_no=payload.delivery_note_no,
                reconcile_status="none", auto_accepted=False,
                created_at=datetime.now(UTC),  # 真实单据由 ORM 默认值补，替身得自己给
            )

        monkeypatch.setattr(hw_service, "create_receipt", fake_create)

        # M9 自动入账评估与清单外行无关，且读运行时开关：替身成「不自动入账」
        # （生产默认开关关即返回 None），本组只验草稿行构成
        async def _no_auto_accept(db: Any, receipt_id: Any, *, operator: str | None = None) -> None:
            return None

        monkeypatch.setattr(hw_service, "try_auto_accept_direct", _no_auto_accept)
        return created

    async def _ocr(self) -> Any:
        """按真实调用形态打接口：会话按序回放「清单 → 明细 → 物料」。"""
        return await hw_api.ocr_receipt(
            _FakeUpload(),  # type: ignore[arg-type]
            _as_session(_QueueDB([[_Material()]])),
            user=None,  # type: ignore[arg-type]
        )

    async def test_only_matched_rows_are_drafted_and_excluded_count_is_returned(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """验证 3 行里 1 行清单外：草稿只含 2 行且每行挂主数据（确认入账不再被
        「共用类行必须匹配主数据」拦下），接口回传剔除行数供前端提示，入库单
        留痕里查得到被剔除的行。"""
        created = self._setup(
            monkeypatch,
            [("不锈钢球阀", "DN25", 10), ("UPVC 焊接板", "1000*2000*3", 2), ("不锈钢弯头", "DN32", 4)],
            unmatched={"UPVC 焊接板"},
        )

        response = await self._ocr()

        data = json.loads(response.body)["data"]
        assert (data["matched_stocked"], data["matched_direct"], data["excluded_count"]) == (2, 0, 1)
        (payload,) = created
        assert len(payload.items) == 2 and all(i.material_id for i in payload.items)
        assert payload.ocr_result is not None
        assert [r["ocr_name"] for r in payload.ocr_result["excluded_rows"]] == ["UPVC 焊接板"]
        assert [r["ocr_name"] for r in payload.ocr_result["match_summary"]] == ["不锈钢球阀", "不锈钢弯头"]

    async def test_all_rows_unmatched_is_rejected_without_creating_draft(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """验证整张单都是清单外物料：接口报 422 并说明原因与去处，不建空草稿
        （空草稿/带清单外行的草稿在 Web 上删不了行也选不到物料，只能一直挂着）。"""
        created = self._setup(
            monkeypatch,
            [("ABS 闷盖", "DN80", 10), ("UPVC 板", "1300*2000*3", 1)],
            unmatched={"ABS 闷盖", "UPVC 板"},
        )

        with pytest.raises(HTTPException) as exc_info:
            await self._ocr()

        assert exc_info.value.status_code == 422
        assert "均不在五金库物资清单内" in str(exc_info.value.detail)
        assert "ABS 闷盖" in str(exc_info.value.detail) and "手动登记" in str(exc_info.value.detail)
        assert created == []
