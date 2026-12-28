"""五金库领料 / 退料 · 飞书端 + 平台链路单测（真实状态机 + 路由内存库）。

与 test_hardware_scrap_feishu_flow.py 同一套方法：让**真实的** service.py /
return_flow.py / stocktake.py / approval_ingest.py 跑起来，只把 SQL 换成按语句
路由的内存仓库，预扣算术、FIFO 扣批、退料回加原批次、额度底账都是真逻辑。

覆盖的业务场景（每条对应一个真机踩过的坑或 2026-12-28 本轮发现的缺陷）：

领料
1. 飞书「五金库领料」人工明细表填报 → 建单 pending、预扣生效、挂实例号。
2. APPROVED 事件 → 自动 approve+issue（2026-11-19 拍板：办理节点=仓管已发料），
   FIFO 扣最早批次、写 req_issue 流水、三值自洽；重复送达静默幂等。
3. 轮询兜底必须与事件回流**同口径**（R1）：此前轮询到 APPROVED 只 approve 不
   issue——事件一丢，货发出去了单据却停在 approved、预扣挂着、库存不减。
4. 轮询到 CANCELED 释放预扣（R2）；紧急单先发后批的审批闭环也能被轮询补上。
5. 轮询逐单隔离（R3）：一张单扣减失败不拖累同轮其它单。
6. 发料实发量不能超过申请量（R4）：前后端此前都只校验 >0，审批 5 个能实发 50。
7. 缺料拒收：可用量不足 → rejected 留痕 + 撤回实例 + 通知；少发允许。

退料
8. 从已发料领料单发起退料 → pending → APPROVED 自动 approve+accept 回加原批次。
9. 额度：领 5 退 6 拒绝；在退（pending）占用也计入，防拆单超退；须已发料才可退。
10. CANCELED 事件 → cancelled、额度释放、**不再调撤回接口**（T3，此前必失败并留
    「撤回失败」假备注）。
11. 重复送达的 APPROVED 对已验收单静默（T4，此前追加「单据已在平台处理」误导备注）。
12. 轮询：认 CANCELED（T1）、逐单隔离（T2）。
13. 飞书自建退料货对板校验：未挂关联 / 超退 → 拒收留痕 + 撤回实例；通过 → pending。
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import pytest

import app.platform.integrations.feishu.http as feishu_http
from app.modules.warehouse.hardware import approval_channel as ac
from app.modules.warehouse.hardware import approval_ingest as ai
from app.modules.warehouse.hardware import mirror_sync
from app.modules.warehouse.hardware import return_flow as rf
from app.modules.warehouse.hardware import service as hw
from app.modules.warehouse.hardware.models import (
    HardwareMaterial,
    HardwareMovement,
    HardwareReceipt,
    HardwareReceiptItem,
    HardwareRequisition,
    HardwareRequisitionItem,
    HardwareReturn,
)
from app.modules.warehouse.hardware.schemas import (
    RequisitionCreate,
    RequisitionItemIn,
    RequisitionType,
)
from app.modules.warehouse.hardware.service import HardwareError

APPROVAL_CODE = "DEF-CODE-TEST"
T0 = datetime(2026, 12, 1, tzinfo=UTC)


# ═══════════════════════════════════════════════════════════════
# 内存仓库 + 路由会话
# ═══════════════════════════════════════════════════════════════


@dataclass
class _Material:
    id: UUID
    name: str
    spec: str | None
    unit: str = "个"
    managed_class: str = "stocked"
    active: bool = True
    is_deleted: bool = False
    unit_price: Decimal | None = None
    category: str = "ABS管件"
    location_no: str | None = "G-2"
    code: str | None = None
    monthly_demands: dict[str, Any] | None = None


@dataclass
class _Receipt:
    """入库单替身（预置的 accepted 批次载体）。"""

    id: UUID
    status: str = "accepted"
    is_deleted: bool = False


@dataclass
class _Lot:
    """入库批次替身（与 ORM HardwareReceiptItem 同名字段）。"""

    id: UUID
    receipt_id: UUID
    material_id: UUID
    lot_no: str
    remaining_quantity: Decimal
    arrived_at: datetime
    created_at: datetime
    is_deleted: bool = False
    location_id: UUID | None = None


@dataclass
class _Warehouse:
    materials: list[_Material] = field(default_factory=list)
    receipts: list[_Receipt] = field(default_factory=list)
    lots: list[Any] = field(default_factory=list)  # _Lot + ORM HardwareReceiptItem
    carriers: list[HardwareReceipt] = field(default_factory=list)  # 退料回加载体单
    reqs: list[HardwareRequisition] = field(default_factory=list)
    req_items: list[HardwareRequisitionItem] = field(default_factory=list)
    returns: list[HardwareReturn] = field(default_factory=list)
    movements: list[HardwareMovement] = field(default_factory=list)

    # ── 业务口径 ──
    def _accepted_receipt_ids(self) -> set[UUID]:
        ids = {r.id for r in self.receipts if r.status == "accepted" and not r.is_deleted}
        ids |= {r.id for r in self.carriers if r.status == "accepted" and not r.is_deleted}
        return ids

    def live_lots(self, mid: UUID) -> list[Any]:
        acc = self._accepted_receipt_ids()
        return [lot for lot in self.lots if lot.material_id == mid and lot.receipt_id in acc and not lot.is_deleted]

    def on_hand(self, mid: UUID) -> Decimal:
        return sum((lot.remaining_quantity or Decimal("0") for lot in self.live_lots(mid)), Decimal("0"))

    def req_reserved(self, mid: UUID) -> Decimal:
        """领料预扣：pending/approved 单的 need_qty 合计（service.RESERVING_STATUSES）。"""
        live = {r.id for r in self.reqs if r.status in hw.RESERVING_STATUSES and not r.is_deleted}
        return sum(
            (i.need_qty for i in self.req_items if i.requisition_id in live and i.material_id == mid and not i.is_deleted),
            Decimal("0"),
        )

    def reserved(self, mid: UUID) -> Decimal:
        return self.req_reserved(mid)

    def available(self, mid: UUID) -> Decimal:
        return self.on_hand(mid) - self.reserved(mid)

    # ── 查询应答 ──
    def match(self, name: str, spec: str | None) -> list[_Material]:
        return [
            m for m in self.materials
            if m.name == name and (spec is None or m.spec == spec) and not m.is_deleted and m.active
        ][:1]

    def fifo_lots(self, mid: UUID) -> list[Any]:
        rows = [lot for lot in self.live_lots(mid) if (lot.remaining_quantity or Decimal("0")) > Decimal("0")]
        return sorted(rows, key=lambda lot: (lot.arrived_at, lot.created_at or lot.arrived_at))

    def items_of(self, req_id: UUID) -> list[HardwareRequisitionItem]:
        return [i for i in self.req_items if i.requisition_id == req_id and not i.is_deleted]

    def req_by_instance(self, code: str) -> list[HardwareRequisition]:
        return [r for r in self.reqs if r.approval_instance_code == code and not r.is_deleted]

    def ret_by_instance(self, code: str) -> list[HardwareReturn]:
        return [r for r in self.returns if r.approval_instance_code == code and not r.is_deleted]

    def poll_reqs(self, *, include_urgent_issued: bool) -> list[HardwareRequisition]:
        """轮询范围按语句实际参数应答：只有带 or_ 分支（req_type_1）的新查询才含紧急先发后批。"""
        rows = [
            r for r in self.reqs
            if r.approval_channel == "feishu" and not r.is_deleted and r.status == "pending"
        ]
        if include_urgent_issued:
            rows += [
                r for r in self.reqs
                if r.approval_channel == "feishu" and not r.is_deleted
                and r.status == "issued" and r.req_type == "urgent" and r.approval_status == "pending"
            ]
        return rows

    def poll_returns(self) -> list[HardwareReturn]:
        return [r for r in self.returns if r.approval_channel == "feishu" and r.status == "pending" and not r.is_deleted]

    def reserving_returns(self) -> list[HardwareReturn]:
        return [r for r in self.returns if r.status in rf._RESERVING_STATUSES and not r.is_deleted]

    def mvs(self, business_type: str) -> list[HardwareMovement]:
        return [m for m in self.movements if m.business_type == business_type]

    def issued_of(self, req: HardwareRequisition) -> dict[UUID, Decimal]:
        return {i.material_id: (i.issued_qty if i.issued_qty is not None else i.need_qty) for i in self.items_of(req.id)}

    # ── 登记 ──
    def register(self, obj: Any) -> None:
        if getattr(obj, "id", None) is None:
            obj.id = uuid4()
        if getattr(obj, "is_deleted", False) is None:
            obj.is_deleted = False
        if isinstance(obj, HardwareRequisition):
            self.reqs.append(obj)
        elif isinstance(obj, HardwareRequisitionItem):
            self.req_items.append(obj)
        elif isinstance(obj, HardwareReturn):
            self.returns.append(obj)
        elif isinstance(obj, HardwareMovement):
            self.movements.append(obj)
        elif isinstance(obj, HardwareReceipt):
            if getattr(obj, "created_at", None) is None:
                obj.created_at = T0
            self.carriers.append(obj)
        elif isinstance(obj, HardwareReceiptItem):
            if getattr(obj, "created_at", None) is None:
                obj.created_at = obj.arrived_at or T0
            self.lots.append(obj)

    def get(self, model: Any, obj_id: Any) -> Any:
        table: dict[type, list[Any]] = {
            HardwareRequisition: self.reqs, HardwareRequisitionItem: self.req_items,
            HardwareReturn: self.returns, HardwareMaterial: self.materials,
            HardwareReceiptItem: self.lots,
        }
        if model is HardwareReceipt:
            pool: list[Any] = [*self.receipts, *self.carriers]
            return next((o for o in pool if o.id == obj_id), None)
        return next((o for o in table.get(model, []) if o.id == obj_id), None)

    def max_doc(self, column_expr: str, prefix: str) -> str | None:
        src = {
            "hardware_requisitions.req_no": (r.req_no for r in self.reqs),
            "hardware_returns.return_no": (r.return_no for r in self.returns),
            "hardware_receipts.receipt_no": (r.receipt_no for r in self.carriers),
            "hardware_movements.movement_no": (m.movement_no for m in self.movements),
        }[column_expr]
        nos = [n for n in src if n and n.startswith(prefix)]
        return max(nos) if nos else None

    # ── SAVEPOINT 快照/回滚 ──
    def snapshot(self) -> dict[str, Any]:
        return {
            "lots": {lot.id: lot.remaining_quantity for lot in self.lots},
            "reqs": {r.id: (r.status, r.approval_status, r.approved_by, r.approved_at, r.issued_by, r.issued_at, r.approval_note) for r in self.reqs},
            "items": {i.id: (i.issued_qty, i.fifo_lot_allocations) for i in self.req_items},
            "rets": {r.id: (r.status, r.approval_status, r.leader_signed, r.leader_signed_by, r.remark, r.accepted_by, r.accepted_at, r.lot_adjustments) for r in self.returns},
            "n": (len(self.movements), len(self.lots), len(self.carriers), len(self.req_items)),
        }

    def restore(self, snap: dict[str, Any]) -> None:
        for lot in self.lots:
            lot.remaining_quantity = snap["lots"][lot.id]
        for req in self.reqs:
            if req.id in snap["reqs"]:
                (req.status, req.approval_status, req.approved_by, req.approved_at,
                 req.issued_by, req.issued_at, req.approval_note) = snap["reqs"][req.id]
        for i in self.req_items:
            if i.id in snap["items"]:
                (i.issued_qty, i.fifo_lot_allocations) = snap["items"][i.id]
        for ret in self.returns:
            if ret.id in snap["rets"]:
                (ret.status, ret.approval_status, ret.leader_signed, ret.leader_signed_by,
                 ret.remark, ret.accepted_by, ret.accepted_at, ret.lot_adjustments) = snap["rets"][ret.id]
        n_mv, n_lot, n_car, n_item = snap["n"]
        del self.movements[n_mv:]
        del self.lots[n_lot:]
        del self.carriers[n_car:]
        del self.req_items[n_item:]


class _Rows:
    def __init__(self, rows: list[Any]) -> None:
        self._rows = rows

    def scalars(self) -> _Rows:
        return self

    def all(self) -> list[Any]:
        return list(self._rows)

    def first(self) -> Any:
        return self._rows[0] if self._rows else None

    def scalar(self) -> Any:
        row = self.first()
        return row[0] if isinstance(row, tuple) else row


class _RoutingDB:
    """按语句路由的假会话（首列 entity + 绑定参数名 + SQL 文本特征）。"""

    def __init__(self, wh: _Warehouse) -> None:
        self.wh = wh
        self.savepoint_rollbacks = 0

    def _lot_id_by_lot_no(self, p: dict[str, Any]) -> Any:
        lot = next((lot for lot in self.wh.lots if lot.lot_no == p["lot_no_1"] and lot.material_id == p["material_id_1"] and not lot.is_deleted), None)
        return lot.id if lot else None

    def _last_issue_lot_no(self, p: dict[str, Any]) -> Any:
        hits = [
            m for m in self.wh.movements
            if m.ref_table == p["ref_table_1"] and m.ref_id == p["ref_id_1"]
            and m.material_id == p["material_id_1"] and m.direction == p["direction_1"] and m.lot_no
        ]
        return hits[-1].lot_no if hits else None

    async def execute(self, stmt: Any, params: Any = None) -> _Rows:
        if isinstance(params, dict) and "no" in params:
            return _Rows([("chenjiao", "陈娇")])
        cds = getattr(stmt, "column_descriptions", None)
        entity = cds[0].get("entity") if cds else None
        p = stmt.compile().params
        sql = " ".join(str(stmt).split())  # 原始渲染在 FROM 前有换行，归一化后再做前缀匹配
        # 列查询经 execute().scalar() 取值（_default_return_lot_id）
        if sql.startswith("SELECT warehouse.hardware_receipt_items.id FROM"):
            return _Rows([(self._lot_id_by_lot_no(p),)])
        if sql.startswith("SELECT warehouse.hardware_movements.lot_no"):
            return _Rows([(self._last_issue_lot_no(p),)])
        if entity is HardwareRequisitionItem:
            if sql.startswith("SELECT warehouse.hardware_requisition_items.material_id FROM"):
                return _Rows([i.material_id for i in self.wh.items_of(p["requisition_id_1"])])
            return _Rows(self.wh.items_of(p["requisition_id_1"]))
        if entity is HardwareRequisition:
            if "approval_instance_code_1" in p:
                return _Rows(self.wh.req_by_instance(p["approval_instance_code_1"]))
            if "approval_channel_1" in p:
                return _Rows(self.wh.poll_reqs(include_urgent_issued="req_type_1" in p))
        if entity is HardwareMaterial:
            return _Rows(self.wh.match(p["name_1"], p.get("spec_1")))
        if entity is HardwareReceiptItem:
            return _Rows(self.wh.fifo_lots(p["material_id_1"]))
        if entity is HardwareReturn:
            if "approval_instance_code_1" in p:
                return _Rows(self.wh.ret_by_instance(p["approval_instance_code_1"]))
            if "approval_channel_1" in p:
                return _Rows(self.wh.poll_returns())
            return _Rows(self.wh.reserving_returns())
        return _Rows([])

    async def scalar(self, stmt: Any) -> Any:
        sql = " ".join(str(stmt).split())
        p = stmt.compile().params
        if sql.startswith("SELECT warehouse.hardware_receipt_items.id FROM"):
            return self._lot_id_by_lot_no(p)
        if "hardware_requisition_items" in sql:
            return self.wh.reserved(p["material_id_1"])
        if "hardware_receipt_items" in sql:
            return self.wh.on_hand(p["material_id_1"])
        if sql.startswith("SELECT warehouse.hardware_movements.lot_no"):
            return self._last_issue_lot_no(p)
        if "sum(warehouse.hardware_movements.quantity)" in sql:
            return sum(
                (m.quantity for m in self.wh.movements
                 if m.material_id == p["material_id_1"] and m.direction == p["direction_1"]
                 and m.business_type in p["business_type_1"] and m.dept_name == p["dept_name_1"]
                 and m.occurred_at and m.occurred_at >= p["occurred_at_1"]),
                Decimal("0"),
            )
        if "max(warehouse." in sql:
            column_expr = sql.split("max(warehouse.", 1)[1].split(")", 1)[0]
            (pattern,) = p.values()
            return self.wh.max_doc(column_expr, str(pattern).rstrip("%"))
        return None

    async def get(self, model: Any, obj_id: Any) -> Any:
        return self.wh.get(model, obj_id)

    def add(self, obj: Any) -> None:
        self.wh.register(obj)

    async def flush(self) -> None:
        return None

    @asynccontextmanager
    async def begin_nested(self) -> AsyncIterator[None]:
        snap = self.wh.snapshot()
        try:
            yield
        except Exception:
            self.wh.restore(snap)
            self.savepoint_rollbacks += 1
            raise


# ═══════════════════════════════════════════════════════════════
# 夹具 / 构造器
# ═══════════════════════════════════════════════════════════════


def _add_material(wh: _Warehouse, name: str, spec: str, lots: list[tuple[str, Decimal, int]]) -> _Material:
    mat = _Material(id=uuid4(), name=name, spec=spec)
    wh.materials.append(mat)
    for lot_no, qty, day in lots:
        rc = _Receipt(id=uuid4())
        wh.receipts.append(rc)
        wh.lots.append(
            _Lot(id=uuid4(), receipt_id=rc.id, material_id=mat.id, lot_no=lot_no,
                 remaining_quantity=qty, arrived_at=T0 + timedelta(days=day), created_at=T0 + timedelta(days=day))
        )
    return mat


def _returns(value: Any) -> Any:
    """构造「返回固定值的 async 函数」替身。"""
    async def _fn(*_: Any, **__: Any) -> Any:
        return value
    return _fn


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch) -> Any:
    """离线环境 + 网络护栏：未显式替身的飞书请求一律报错。"""
    async def _no_network(method: str, url: str, **_: Any) -> dict[str, Any]:
        raise AssertionError(f"单测禁止触网: {method} {url}")

    monkeypatch.setattr(feishu_http, "feishu_request", _no_network)
    monkeypatch.setattr(
        ai, "_fetch_instance",
        lambda code: _async({"approval_code": APPROVAL_CODE, "status": "PENDING",
                             "form": [], "open_id": "ou_s", "user_id": "u_s"}),
    )
    monkeypatch.setattr(ai, "get_approval_code", lambda: APPROVAL_CODE)
    monkeypatch.setattr(ai, "_scrap_fill_kind_value", lambda: "")
    monkeypatch.setattr(
        ai, "_starter",
        lambda _db, _inst: _async({"name": "叶海斌", "dept": "AI创新部",
                                   "open_id": "ou_s", "identity_id": "", "user_id": "u_s"}),
    )
    monkeypatch.setattr(mirror_sync, "_schedule_immediate_flush", lambda: None)
    # 退料通道缺省 manual（submit_return 不建实例）；各路飞书通知全部替身
    monkeypatch.setattr(ac, "get_return_approval_channel", lambda: None)
    from app.modules.warehouse.hardware import urgent_flow
    monkeypatch.setattr(urgent_flow, "send_urgent_notice", _returns(None))
    monkeypatch.setattr(ai, "_notify_urgent_closed", _returns(None))
    monkeypatch.setattr(ai, "_notify_rejected", _returns(None))
    monkeypatch.setattr(ai, "_notify_return_rejected", _returns(None))
    mirror_sync._pending_stock_ids.clear()
    return monkeypatch


async def _async(value: Any) -> Any:
    return value


def _req_form(rows: list[tuple[_Material, int]], *, urgent: bool = False) -> list[dict[str, Any]]:
    """飞书「五金库领料」人工明细表单。"""
    widgets: list[dict[str, Any]] = [
        {"id": ai.KIND_WIDGET_ID, "name": "领/退料", "type": "radioV2", "value": "五金库领料",
         "option": {"key": ai.KIND_VALUE_REQUISITION, "text": "五金库领料"}},
        {"id": ai.URGENT_WIDGET_ID, "name": "是否紧急", "type": "radioV2", "value": "是" if urgent else "否"},
        {"id": ai.DETAIL_WIDGET_ID, "name": "五金库领料明细", "type": "fieldList", "value": [
            [{"name": "物资名称", "value": m.name}, {"name": "规格型号", "value": m.spec},
             {"name": "计量单位", "value": m.unit}, {"name": "领料量", "value": q}] for m, q in rows
        ]},
    ]
    if urgent:
        widgets.append({"id": ai.URGENT_REASON_WIDGET_ID, "name": "紧急原因", "value": "产线抢修"})
    return widgets


def _instance(form: list[dict[str, Any]], status: str = "PENDING") -> dict[str, Any]:
    return {"approval_code": APPROVAL_CODE, "status": status, "form": form, "open_id": "ou_s", "user_id": "u_s"}


async def _ingest(wh: _Warehouse, form: list[dict[str, Any]], code: str, status: str = "PENDING") -> dict[str, Any]:
    return await ai.ingest_instance(_RoutingDB(wh), code, instance=_instance(form, status))  # type: ignore[arg-type]


async def _sync(wh: _Warehouse, code: str, status: str) -> dict[str, Any]:
    return await ai.sync_status(_RoutingDB(wh), code, status=status)  # type: ignore[arg-type]


async def _new_req(
    wh: _Warehouse, rows: list[tuple[_Material, int]], *, req_type: RequisitionType = "normal",
    channel: str | None = "manual", submit: bool = True,
) -> HardwareRequisition:
    """平台建领料单（可提交预扣）；channel='feishu' 时打上飞书通道与实例号。"""
    db = _RoutingDB(wh)
    req = await hw.create_requisition(db, RequisitionCreate(  # type: ignore[arg-type]
        dept_name="AI创新部", applicant="叶海斌", req_type=req_type,
        urgent_reason="产线抢修" if req_type == "urgent" else None,
        items=[RequisitionItemIn(material_id=str(m.id), need_qty=str(q)) for m, q in rows],
    ))
    if submit:
        req.approval_channel, req.approval_status = channel, "pending"
        await hw.submit_requisition(db, req.id)  # type: ignore[arg-type]
    return req


async def _issued_req(wh: _Warehouse, rows: list[tuple[_Material, int]]) -> HardwareRequisition:
    """已发料的领料单（退料额度底账的锚点）。"""
    req = await _new_req(wh, rows, channel=None, submit=False)
    req.status = "approved"
    await hw.issue_requisition(_RoutingDB(wh), req.id, issued_by="仓管", received_by="叶海斌")  # type: ignore[arg-type]
    return req


class _FakeReqChannel(ac.FeishuApprovalChannel):
    """继承真通道类以通过轮询入口的 isinstance 门；不跑父类 __init__（读配置）。"""

    def __init__(self, results: dict[str, str | None]) -> None:  # noqa: D107 — 跳过父类 __init__
        self.results = results

    async def poll_result(self, _db: Any, req: HardwareRequisition) -> str | None:
        return self.results.get(req.approval_instance_code or "")


class _FakeRetChannel:
    def __init__(self, results: dict[str, str | None]) -> None:
        self.results = results

    async def poll_return_result(self, _db: Any, ret: HardwareReturn) -> str | None:
        return self.results.get(ret.approval_instance_code or "")


# ═══════════════════════════════════════════════════════════════
# 领料：飞书填单摄取 → 审批 → 自动发料
# ═══════════════════════════════════════════════════════════════


class TestRequisitionIngestAndIssue:
    @pytest.mark.asyncio
    async def test_fill_form_creates_pending_requisition_and_reserves(self, env: Any) -> None:
        """飞书「五金库领料」人工填单 → 建单 pending、预扣生效、挂实例号、审批未过零流水。"""
        wh = _Warehouse()
        m = _add_material(wh, "ABS三通", "DN20", [("L1", Decimal("10"), 0)])
        result = await _ingest(wh, _req_form([(m, 3)]), "INST-REQ-001")
        assert result["action"] == "ingested" and result["status"] == "pending"
        req = wh.req_by_instance("INST-REQ-001")[0]
        assert req.approval_channel == "feishu" and req.approval_status == "pending"
        assert req.applicant == "叶海斌" and req.dept_name == "AI创新部"
        assert wh.on_hand(m.id) == Decimal("10") and wh.available(m.id) == Decimal("7")
        assert wh.mvs("req_issue") == []

    @pytest.mark.asyncio
    async def test_approved_event_auto_issues_fifo_and_keeps_available(self, env: Any) -> None:
        """APPROVED 事件 → 自动 approve+issue：扣最早批次、写 req_issue 流水、三值自洽。"""
        wh = _Warehouse()
        m = _add_material(wh, "ABS三通", "DN20", [("L-OLD", Decimal("2"), 0), ("L-NEW", Decimal("8"), 5)])
        await _ingest(wh, _req_form([(m, 3)]), "INST-REQ-AP")
        await _sync(wh, "INST-REQ-AP", "APPROVED")
        req = wh.req_by_instance("INST-REQ-AP")[0]
        assert req.status == "issued" and req.approval_status == "approved"
        assert {lot.lot_no: lot.remaining_quantity for lot in wh.lots} == {"L-OLD": Decimal("0"), "L-NEW": Decimal("7")}
        mvs = wh.mvs("req_issue")
        assert [(mv.lot_no, mv.quantity, mv.direction) for mv in mvs] == [("L-OLD", Decimal("2"), "outbound"), ("L-NEW", Decimal("1"), "outbound")]
        assert all(mv.ref_table == "hardware_requisitions" and mv.ref_id == req.id for mv in mvs)
        # 在手 −3、预扣清零、可领量回到领用前 −3
        assert wh.on_hand(m.id) == Decimal("7") and wh.reserved(m.id) == Decimal("0")
        assert wh.available(m.id) == Decimal("7")

    @pytest.mark.asyncio
    async def test_duplicate_approved_delivery_does_not_issue_twice(self, env: Any) -> None:
        """同一实例 APPROVED 被事件/轮询/对账重复送达 → 不重复发料。"""
        wh = _Warehouse()
        m = _add_material(wh, "ABS三通", "DN20", [("L1", Decimal("10"), 0)])
        await _ingest(wh, _req_form([(m, 3)]), "INST-REQ-IDEM")
        await _sync(wh, "INST-REQ-IDEM", "APPROVED")
        await _sync(wh, "INST-REQ-IDEM", "APPROVED")
        await _sync(wh, "INST-REQ-IDEM", "APPROVED")
        assert wh.on_hand(m.id) == Decimal("7") and len(wh.mvs("req_issue")) == 1

    @pytest.mark.asyncio
    async def test_late_approved_found_by_reconcile_issues_immediately(self, env: Any) -> None:
        """started 事件丢失，对账拉到时实例已 APPROVED → 建单即发料（迟到状态补偿）。"""
        wh = _Warehouse()
        m = _add_material(wh, "ABS三通", "DN20", [("L1", Decimal("10"), 0)])
        result = await _ingest(wh, _req_form([(m, 4)]), "INST-REQ-LATE", status="APPROVED")
        assert result["status"] == "issued" and wh.on_hand(m.id) == Decimal("6")

    @pytest.mark.asyncio
    async def test_rejected_and_canceled_events_release_reservation(self, env: Any) -> None:
        """REJECTED / CANCELED 事件 → 释放预扣，零流水。"""
        wh = _Warehouse()
        m = _add_material(wh, "ABS三通", "DN20", [("L1", Decimal("10"), 0)])
        await _ingest(wh, _req_form([(m, 3)]), "INST-REQ-RJ")
        await _sync(wh, "INST-REQ-RJ", "REJECTED")
        await _ingest(wh, _req_form([(m, 3)]), "INST-REQ-CX")
        await _sync(wh, "INST-REQ-CX", "CANCELED")
        assert wh.req_by_instance("INST-REQ-RJ")[0].status == "rejected"
        assert wh.req_by_instance("INST-REQ-CX")[0].status == "cancelled"
        assert wh.available(m.id) == Decimal("10") and wh.mvs("req_issue") == []

    @pytest.mark.asyncio
    async def test_shortage_is_rejected_and_instance_withdrawn(
        self, env: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """申请量 > 可用量 → 单据 rejected 留痕、撤回飞书实例、挂提交后通知发起人。"""
        calls: list[dict[str, Any]] = []

        async def _fake_request(method: str, url: str, **kw: Any) -> dict[str, Any]:
            calls.append({"url": url, **kw})
            return {}

        monkeypatch.setattr(feishu_http, "get_tenant_token", _returns("tok"))
        monkeypatch.setattr(feishu_http, "feishu_request", _fake_request)
        monkeypatch.setattr(ai, "_credentials", lambda: ("aid", "asec"))
        wh = _Warehouse()
        m = _add_material(wh, "ABS三通", "DN20", [("L1", Decimal("2"), 0)])
        result = await _ingest(wh, _req_form([(m, 5)]), "INST-REQ-SHORT")
        assert result["action"] == "rejected_shortage"
        req = wh.req_by_instance("INST-REQ-SHORT")[0]
        assert req.status == "rejected" and "缺料拒收" in (req.remark or "")
        assert wh.reserved(m.id) == Decimal("0") and len(calls) == 1
        assert calls[0]["json_body"]["instance_code"] == "INST-REQ-SHORT"


class TestRequisitionPollingParity:
    """轮询兜底与事件回流必须同口径（2026-12-28 前：轮询只 approve 不 issue）。"""

    @pytest.mark.asyncio
    async def test_poll_approved_issues_stock_like_event_path(self, env: Any, monkeypatch: pytest.MonkeyPatch) -> None:
        """事件丢失，轮询到 APPROVED → 必须 approve+issue 实扣，而不是停在 approved 挂预扣。

        回归 R1：仓管已在飞书办理发料，轮询若只 approve，货发出去了系统库存不减、
        预扣永远占着。
        """
        wh = _Warehouse()
        m = _add_material(wh, "ABS三通", "DN20", [("L1", Decimal("10"), 0)])
        await _ingest(wh, _req_form([(m, 3)]), "INST-POLL-OK")
        monkeypatch.setattr(ac, "get_approval_channel", lambda: _FakeReqChannel({"INST-POLL-OK": "approved"}))
        stats = await ac.poll_pending_approvals(_RoutingDB(wh))  # type: ignore[arg-type]
        req = wh.req_by_instance("INST-POLL-OK")[0]
        assert stats == {"checked": 1, "approved": 1, "rejected": 0, "cancelled": 0}
        assert req.status == "issued" and "轮询同步" in (req.approval_note or "")
        assert wh.on_hand(m.id) == Decimal("7") and wh.reserved(m.id) == Decimal("0")
        assert len(wh.mvs("req_issue")) == 1

    @pytest.mark.asyncio
    async def test_poll_canceled_releases_reservation(self, env: Any, monkeypatch: pytest.MonkeyPatch) -> None:
        """发起人在飞书撤回、事件丢失 → 轮询到 CANCELED → cancelled、释放预扣（回归 R2）。"""
        wh = _Warehouse()
        m = _add_material(wh, "ABS三通", "DN20", [("L1", Decimal("10"), 0)])
        await _ingest(wh, _req_form([(m, 3)]), "INST-POLL-CX")
        monkeypatch.setattr(ac, "get_approval_channel", lambda: _FakeReqChannel({"INST-POLL-CX": "canceled"}))
        stats = await ac.poll_pending_approvals(_RoutingDB(wh))  # type: ignore[arg-type]
        assert stats["cancelled"] == 1
        assert wh.req_by_instance("INST-POLL-CX")[0].status == "cancelled"
        assert wh.available(m.id) == Decimal("10") and wh.mvs("req_issue") == []

    @pytest.mark.asyncio
    async def test_poll_closes_urgent_issued_requisition(self, env: Any, monkeypatch: pytest.MonkeyPatch) -> None:
        """紧急单先发后批：已发料、审批未闭环 → 轮询到 APPROVED 补上审批闭环，不二次发料。

        回归：轮询此前只查 pending，这类单的闭环只能靠事件，事件一丢就永远
        挂「待审批」。
        """
        wh = _Warehouse()
        m = _add_material(wh, "ABS三通", "DN20", [("L1", Decimal("10"), 0)])
        req = await _new_req(wh, [(m, 3)], req_type="urgent", channel="feishu")
        req.approval_instance_code = "INST-URGENT"
        await hw.issue_requisition(_RoutingDB(wh), req.id, issued_by="仓管", received_by="叶海斌")  # type: ignore[arg-type]
        assert req.status == "issued" and req.approval_status == "pending"

        monkeypatch.setattr(ac, "get_approval_channel", lambda: _FakeReqChannel({"INST-URGENT": "approved"}))
        stats = await ac.poll_pending_approvals(_RoutingDB(wh))  # type: ignore[arg-type]

        assert stats["approved"] == 1 and stats["checked"] == 1
        assert req.status == "issued" and req.approval_status == "approved"
        assert wh.on_hand(m.id) == Decimal("7") and len(wh.mvs("urgent_issue")) == 1

    @pytest.mark.asyncio
    async def test_poll_rejected_on_urgent_issued_leaves_trace_not_rollback(self, env: Any, monkeypatch: pytest.MonkeyPatch) -> None:
        """紧急单已发料后审批被驳回 → 物料已发出不回退，只留痕提示走退料流程。"""
        wh = _Warehouse()
        m = _add_material(wh, "ABS三通", "DN20", [("L1", Decimal("10"), 0)])
        req = await _new_req(wh, [(m, 3)], req_type="urgent", channel="feishu")
        req.approval_instance_code = "INST-URGENT-RJ"
        await hw.issue_requisition(_RoutingDB(wh), req.id, issued_by="仓管", received_by="叶海斌")  # type: ignore[arg-type]
        monkeypatch.setattr(ac, "get_approval_channel", lambda: _FakeReqChannel({"INST-URGENT-RJ": "rejected"}))
        await ac.poll_pending_approvals(_RoutingDB(wh))  # type: ignore[arg-type]
        assert req.status == "issued" and req.approval_status == "rejected"
        assert "退料" in (req.remark or "") and wh.on_hand(m.id) == Decimal("7")

    @pytest.mark.asyncio
    async def test_poll_isolates_failing_requisition(
        self, env: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """两张待审，第一张扣减失败 → 只回滚它自己（保持 pending 下轮重试），第二张照常出库。

        回归 R3：此前异常直接冲出循环，同轮其它单跟着回滚，一张坏单冻结整条轮询。
        """
        wh = _Warehouse()
        good = _add_material(wh, "ABS三通", "DN20", [("G1", Decimal("10"), 0)])
        bad = _add_material(wh, "ABS弯头", "DN65", [("B1", Decimal("10"), 0)])
        await _ingest(wh, _req_form([(bad, 3)]), "INST-BAD")
        await _ingest(wh, _req_form([(good, 3)]), "INST-GOOD")
        for lot in wh.lots:
            if lot.material_id == bad.id:
                lot.remaining_quantity = Decimal("0")  # 审批期间被盘点清掉
        logged: list[tuple[Any, ...]] = []
        monkeypatch.setattr(ac.logger, "exception", lambda *a, **k: logged.append(a))

        monkeypatch.setattr(ac, "get_approval_channel", lambda: _FakeReqChannel({"INST-BAD": "approved", "INST-GOOD": "approved"}))
        db = _RoutingDB(wh)
        stats = await ac.poll_pending_approvals(db)  # type: ignore[arg-type]

        assert stats == {"checked": 2, "approved": 1, "rejected": 0, "cancelled": 0}
        assert wh.req_by_instance("INST-GOOD")[0].status == "issued" and wh.on_hand(good.id) == Decimal("7")
        bad_req = wh.req_by_instance("INST-BAD")[0]
        assert bad_req.status == "pending" and bad_req.approval_status == "pending"
        assert all(i.issued_qty is None for i in wh.items_of(bad_req.id))
        assert db.savepoint_rollbacks == 1 and logged


class TestRequisitionPlatformIssue:
    """平台发料（Web）：实发量上限 / 审批前置 / 预扣校验。"""

    @pytest.mark.asyncio
    async def test_issue_more_than_requested_is_rejected(self, env: Any) -> None:
        """实发量不能超过申请量（回归 R4：审批和预扣只覆盖 need_qty）。

        前后端此前都只校验 >0，审批 5 个能实发 50 个——多出的 45 个从未预扣，
        会把别的部门的额度悄悄吃成负数。
        """
        wh = _Warehouse()
        m = _add_material(wh, "ABS三通", "DN20", [("L1", Decimal("100"), 0)])
        req = await _new_req(wh, [(m, 5)], channel=None, submit=False)
        req.status = "approved"
        item = wh.items_of(req.id)[0]
        with pytest.raises(HardwareError, match="超过申请量"):
            await hw.issue_requisition(_RoutingDB(wh), req.id, issued_by="仓管", received_by="叶海斌",  # type: ignore[arg-type]
                                       items=[{"item_id": str(item.id), "issued_qty": "50"}])
        assert wh.on_hand(m.id) == Decimal("100") and wh.mvs("req_issue") == []
        assert req.status == "approved"

    @pytest.mark.asyncio
    async def test_issue_less_than_requested_is_allowed(self, env: Any) -> None:
        """实发量「可改」的本意是让仓管少发：实发 2 ≤ 申请 5 允许，按 2 扣减。"""
        wh = _Warehouse()
        m = _add_material(wh, "ABS三通", "DN20", [("L1", Decimal("10"), 0)])
        req = await _new_req(wh, [(m, 5)], channel=None, submit=False)
        req.status = "approved"
        item = wh.items_of(req.id)[0]
        await hw.issue_requisition(_RoutingDB(wh), req.id, issued_by="仓管", received_by="叶海斌",  # type: ignore[arg-type]
                                   items=[{"item_id": str(item.id), "issued_qty": "2"}])
        assert wh.on_hand(m.id) == Decimal("8") and item.issued_qty == Decimal("2")

    @pytest.mark.asyncio
    async def test_normal_requisition_cannot_issue_before_approval_but_urgent_can(self, env: Any) -> None:
        """常规单须审批通过才能发料；紧急单可先发后批。"""
        wh = _Warehouse()
        m = _add_material(wh, "ABS三通", "DN20", [("L1", Decimal("10"), 0)])
        normal = await _new_req(wh, [(m, 2)], channel=None)
        with pytest.raises(HardwareError, match="须审批通过"):
            await hw.issue_requisition(_RoutingDB(wh), normal.id, issued_by="仓管", received_by="叶海斌")  # type: ignore[arg-type]
        urgent = await _new_req(wh, [(m, 2)], req_type="urgent", channel=None)
        await hw.issue_requisition(_RoutingDB(wh), urgent.id, issued_by="仓管", received_by="叶海斌")  # type: ignore[arg-type]
        assert urgent.status == "issued" and wh.mvs("urgent_issue")

    @pytest.mark.asyncio
    async def test_submit_rejects_when_available_insufficient(self, env: Any) -> None:
        """提交即预扣：可用量不足不进 pending，留在 draft。"""
        wh = _Warehouse()
        m = _add_material(wh, "ABS三通", "DN20", [("L1", Decimal("2"), 0)])
        req = await _new_req(wh, [(m, 5)], channel=None, submit=False)
        with pytest.raises(HardwareError, match="可用量不足"):
            await hw.submit_requisition(_RoutingDB(wh), req.id)  # type: ignore[arg-type]
        assert req.status == "draft"

    @pytest.mark.asyncio
    async def test_cancel_pending_releases_reservation(self, env: Any) -> None:
        """取消待审批领料单 → 释放预扣。"""
        wh = _Warehouse()
        m = _add_material(wh, "ABS三通", "DN20", [("L1", Decimal("10"), 0)])
        req = await _new_req(wh, [(m, 3)], channel=None)
        assert wh.available(m.id) == Decimal("7")
        await hw.cancel_requisition(_RoutingDB(wh), req.id)  # type: ignore[arg-type]
        assert req.status == "cancelled" and wh.available(m.id) == Decimal("10")


# ═══════════════════════════════════════════════════════════════
# 退料
# ═══════════════════════════════════════════════════════════════


async def _pending_return(
    wh: _Warehouse, req: HardwareRequisition, rows: list[tuple[_Material, int]], *, code: str,
) -> HardwareReturn:
    """从已发料领料单发起退料并提交（manual 通道提交不建实例，再标成飞书待审）。"""
    ret = await rf.create_return_from_requisition(
        _RoutingDB(wh), req.id, returned_by="叶海斌",  # type: ignore[arg-type]
        items=[{"material_id": str(m.id), "quantity": str(q)} for m, q in rows],
    )
    await rf.submit_return(_RoutingDB(wh), ret.id)  # type: ignore[arg-type]
    ret.approval_channel, ret.approval_status = "feishu", "pending"
    ret.approval_instance_code, ret.approver_name = code, "陈娇"
    return ret


class TestReturnFlow:
    @pytest.mark.asyncio
    async def test_approved_auto_accepts_and_readds_to_original_lot(self, env: Any) -> None:
        """退料 APPROVED（仓管已在飞书办理收料）→ approve+accept，回加到原发料批次。"""
        wh = _Warehouse()
        m = _add_material(wh, "ABS三通", "DN20", [("L1", Decimal("10"), 0)])
        req = await _issued_req(wh, [(m, 4)])  # L1: 10 → 6
        ret = await _pending_return(wh, req, [(m, 1)], code="INST-RET-001")
        assert ret.status == "pending"
        l1 = next(lot for lot in wh.lots if lot.lot_no == "L1")
        assert ret.items[0]["preferred_lot_id"] == str(l1.id)  # 预填原发料批次
        assert wh.on_hand(m.id) == Decimal("6")

        r = await _sync(wh, "INST-RET-001", "APPROVED")

        assert r["status"] == "accepted"
        lot = next(lot for lot in wh.lots if lot.lot_no == "L1")
        assert lot.remaining_quantity == Decimal("7")  # 回原批次
        mv = wh.mvs("return_in")[0]
        assert mv.direction == "inbound" and mv.quantity == Decimal("1") and mv.lot_no == "L1"
        assert wh.on_hand(m.id) == Decimal("7")

    @pytest.mark.asyncio
    async def test_quota_cannot_exceed_issued_and_counts_pending(self, env: Any) -> None:
        """领 5 退 6 拒绝；在退（pending）占用也计入——防拆单超退。"""
        wh = _Warehouse()
        m = _add_material(wh, "ABS三通", "DN20", [("L1", Decimal("10"), 0)])
        req = await _issued_req(wh, [(m, 5)])
        with pytest.raises(HardwareError, match="超可退"):
            await _pending_return(wh, req, [(m, 6)], code="X")
        ret = await _pending_return(wh, req, [(m, 3)], code="INST-RET-A")
        assert ret.status == "pending"
        with pytest.raises(HardwareError, match="超可退"):
            await _pending_return(wh, req, [(m, 3)], code="INST-RET-B")  # 只剩 2 可退
        ok = await _pending_return(wh, req, [(m, 2)], code="INST-RET-C")
        assert ok.status == "pending"

    @pytest.mark.asyncio
    async def test_return_requires_requisition_issued(self, env: Any) -> None:
        """未发料的领料单不可退料。"""
        wh = _Warehouse()
        m = _add_material(wh, "ABS三通", "DN20", [("L1", Decimal("10"), 0)])
        req = await _new_req(wh, [(m, 5)], channel=None)  # pending
        with pytest.raises(HardwareError, match="须已发料"):
            await _pending_return(wh, req, [(m, 1)], code="X")

    @pytest.mark.asyncio
    async def test_canceled_event_releases_quota_without_calling_cancel_api(
        self, env: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """发起人撤回退料审批 → cancelled、可退额度释放、不调撤回接口、无假备注（回归 T3）。"""
        calls: list[dict[str, Any]] = []

        async def _fake_request(method: str, url: str, **kw: Any) -> dict[str, Any]:
            calls.append({"url": url, **kw})
            return {}

        monkeypatch.setattr(feishu_http, "get_tenant_token", _returns("tok"))
        monkeypatch.setattr(feishu_http, "feishu_request", _fake_request)
        wh = _Warehouse()
        m = _add_material(wh, "ABS三通", "DN20", [("L1", Decimal("10"), 0)])
        req = await _issued_req(wh, [(m, 5)])
        ret = await _pending_return(wh, req, [(m, 3)], code="INST-RET-CX")
        await _sync(wh, "INST-RET-CX", "CANCELED")
        assert ret.status == "cancelled" and ret.approval_status == "cancelled"
        assert "撤回失败" not in (ret.remark or "") and calls == []
        # 额度释放：又能退 5
        again = await _pending_return(wh, req, [(m, 5)], code="INST-RET-CX2")
        assert again.status == "pending"

    @pytest.mark.asyncio
    async def test_duplicate_approved_on_accepted_return_is_silent(self, env: Any) -> None:
        """已验收的退料单重复收到 APPROVED → 不重复回加、不加「单据已在平台处理」备注（回归 T4）。"""
        wh = _Warehouse()
        m = _add_material(wh, "ABS三通", "DN20", [("L1", Decimal("10"), 0)])
        req = await _issued_req(wh, [(m, 4)])
        ret = await _pending_return(wh, req, [(m, 1)], code="INST-RET-IDEM")
        await _sync(wh, "INST-RET-IDEM", "APPROVED")
        remark_after_first = ret.remark
        await _sync(wh, "INST-RET-IDEM", "APPROVED")
        await _sync(wh, "INST-RET-IDEM", "APPROVED")
        assert ret.status == "accepted" and ret.remark == remark_after_first
        assert "不重复生效" not in (ret.remark or "")
        assert wh.on_hand(m.id) == Decimal("7") and len(wh.mvs("return_in")) == 1

    @pytest.mark.asyncio
    async def test_feishu_result_contradicting_platform_is_noted(self, env: Any) -> None:
        """平台已拒退、飞书后来通过 → 只留痕不改状态、不回加。"""
        wh = _Warehouse()
        m = _add_material(wh, "ABS三通", "DN20", [("L1", Decimal("10"), 0)])
        req = await _issued_req(wh, [(m, 4)])
        ret = await _pending_return(wh, req, [(m, 1)], code="INST-RET-LATE")
        await rf.reject_return(_RoutingDB(wh), ret.id, rejected_by="陈娇", reason="实物不符")  # type: ignore[arg-type]
        await _sync(wh, "INST-RET-LATE", "APPROVED")
        assert ret.status == "rejected"
        assert "飞书审批单后续APPROVED" in (ret.remark or "") and "不重复生效" in (ret.remark or "")
        assert wh.on_hand(m.id) == Decimal("6")

    @pytest.mark.asyncio
    async def test_poll_return_canceled_and_isolation(self, env: Any, monkeypatch: pytest.MonkeyPatch) -> None:
        """退料轮询：认 CANCELED 并释放额度（回归 T1）；一张失败不拖累其它（回归 T2）。"""
        wh = _Warehouse()
        m = _add_material(wh, "ABS三通", "DN20", [("L1", Decimal("10"), 0)])
        req = await _issued_req(wh, [(m, 4)])
        good = await _pending_return(wh, req, [(m, 1)], code="INST-RET-PG")
        bad = await _pending_return(wh, req, [(m, 2)], code="INST-RET-PB")
        monkeypatch.setattr(ac, "get_return_approval_channel", lambda: _FakeRetChannel({"INST-RET-PG": "canceled", "INST-RET-PB": "approved"}))
        # 坏单在验收回加时失败（模拟批次写入异常）；好单走真实 accept_return
        from app.modules.warehouse.hardware import stocktake
        real_accept = stocktake.accept_return

        async def _accept_or_boom(db: Any, return_id: UUID, *, accepted_by: str) -> Any:
            if return_id == bad.id:
                raise HardwareError("模拟验收失败")
            return await real_accept(db, return_id, accepted_by=accepted_by)

        monkeypatch.setattr(stocktake, "accept_return", _accept_or_boom)
        db = _RoutingDB(wh)
        logged: list[tuple[Any, ...]] = []
        monkeypatch.setattr(ac.logger, "exception", lambda *a, **k: logged.append(a))
        stats = await ac.poll_pending_returns(db)  # type: ignore[arg-type]

        assert stats == {"checked": 2, "approved": 0, "rejected": 0, "cancelled": 1}
        assert good.status == "cancelled"
        assert bad.status == "pending" and bad.approval_status == "pending"  # 验收失败回滚到待审批
        assert db.savepoint_rollbacks == 1 and logged

    @pytest.mark.asyncio
    async def test_feishu_self_service_return_is_validated_against_linked_requisition(
        self, env: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """飞书自建退料（货对板）：未挂关联领料审批 → 拒收留痕 + 撤回实例；挂对且额度内 → pending。"""
        calls: list[dict[str, Any]] = []

        async def _fake_request(method: str, url: str, **kw: Any) -> dict[str, Any]:
            calls.append({"url": url, **kw})
            return {}

        monkeypatch.setattr(feishu_http, "get_tenant_token", _returns("tok"))
        monkeypatch.setattr(feishu_http, "feishu_request", _fake_request)
        monkeypatch.setattr(ai, "_credentials", lambda: ("aid", "asec"))
        wh = _Warehouse()
        m = _add_material(wh, "ABS三通", "DN20", [("L1", Decimal("10"), 0)])
        req = await _issued_req(wh, [(m, 5)])
        req.approval_instance_code = "INST-REQ-ORIG"

        def _form(linked: str | None, qty: int) -> list[dict[str, Any]]:
            row = [{"name": "物资名称", "value": m.name}, {"name": "规格型号", "value": m.spec},
                   {"name": "计量单位", "value": m.unit}, {"name": "退料量", "value": qty}]
            if linked:
                row.append({"name": "关联审批", "value": {"instance_code": linked}})
            return [
                {"id": ai.KIND_WIDGET_ID, "name": "领/退料", "type": "radioV2", "value": "五金库退料",
                 "option": {"key": ai.KIND_VALUE_RETURN, "text": "五金库退料"}},
                {"id": "w-det", "name": "五金库退料明细", "type": "fieldList", "value": [row]},
            ]

        r1 = await _ingest(wh, _form(None, 1), "INST-RET-NOLINK")
        assert r1["action"] == "rejected_mismatch"
        no_link = wh.ret_by_instance("INST-RET-NOLINK")[0]
        assert no_link.status == "rejected" and "未选择关联领料审批" in (no_link.rejected_reason or "")
        r2 = await _ingest(wh, _form("INST-REQ-ORIG", 6), "INST-RET-OVER")
        assert r2["action"] == "rejected_mismatch"
        assert "超 关联可退" in (wh.ret_by_instance("INST-RET-OVER")[0].rejected_reason or "")
        r3 = await _ingest(wh, _form("INST-REQ-ORIG", 2), "INST-RET-OK")
        assert r3["action"] == "ingested" and r3["status"] == "pending"
        assert len(calls) == 2 and all(c["url"].endswith("/instances/cancel") for c in calls)
