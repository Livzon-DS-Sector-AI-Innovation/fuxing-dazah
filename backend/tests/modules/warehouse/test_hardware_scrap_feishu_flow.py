"""五金库报废出库 · 飞书端链路单测（真实 scrap.py 状态机 + 路由内存库）。

业务背景（2026-12-28）：报废出库在飞书端有两条入口——员工自助填
「五金库报废出库-填报」分支（摄取建单），以及平台代发后审批人在飞书里办。
实例 APPROVED = 仓管已在飞书办理节点完成出库 → 系统自动 approve+execute
（预扣转实扣）；REJECTED / CANCELED 释放预扣。事件丢失由 15 分钟轮询兜底。

本文件让**真实的** scrap.py / approval_ingest 状态机跑起来，只把 SQL 换成
按语句路由的内存仓库（按 entity + 绑定参数名精确应答），因此预扣算术、
FIFO 扣批、流水写入都是真逻辑，不是 stub 出来的结论。

覆盖的业务场景（每一条都对应一个真机踩过的坑或本轮发现的缺陷）：
1. 填报摄取：建单 pending、预扣生效、审批人固定、镜像三值登记。
2. APPROVED 自动出库：FIFO 扣最早批次、逐批写 outbound/scrap 流水、
   在手/预扣/可报废量三值算术自洽；多行明细各扣各的。
3. REJECTED / CANCELED 释放预扣、零流水；CANCELED 来自飞书时**不再调撤回
   接口**（此前 cancel_instance 不存在 → ImportError → 单据永远卡 pending、
   额度被白占）。
4. 幂等：同一实例的 APPROVED 被事件/轮询/对账重复送达时静默无操作，不再
   给正常飞书通过的单打上「单据已在平台处理」的自相矛盾备注；只有飞书结论
   与平台决定**矛盾**时才留痕。
5. 可报废量不足：拒收留痕、不预扣、撤回实例、挂提交后通知；与领料共用额度。
6. 轮询兜底：实例被撤回时轮询也要释放预扣；一张单扣减失败只回滚它自己。
7. 撤回接口本地补位：以提交人身份 POST，失败返回 False 不抛；平台「通过」
   飞书通道待审单不再 ImportError。
8. 指定批次出库：preferred_lot 优先于 FIFO，余额不足整单拒绝且零扣减。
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
from app.modules.warehouse.hardware import scrap as scrap_service
from app.modules.warehouse.hardware import service as hw
from app.modules.warehouse.hardware.models import (
    HardwareMaterial,
    HardwareMovement,
    HardwareReceipt,
    HardwareReceiptItem,
    HardwareScrap,
    HardwareScrapItem,
)
from app.modules.warehouse.hardware.service import HardwareError

FILL_KEY = "FILL-KEY-TEST"
APPROVAL_CODE = "DEF-CODE-TEST"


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


@dataclass
class _Receipt:
    id: UUID
    status: str = "accepted"
    is_deleted: bool = False


@dataclass
class _Lot:
    """入库批次（HardwareReceiptItem 替身）。"""

    id: UUID
    receipt_id: UUID
    material_id: UUID
    lot_no: str
    remaining_quantity: Decimal
    arrived_at: datetime
    created_at: datetime
    is_deleted: bool = False


@dataclass
class _ReqReservation:
    """pending/approved 领料单对某物料的占用（报废与领料共用额度）。"""

    material_id: UUID
    need_qty: Decimal


@dataclass
class _Warehouse:
    """内存仓库：按业务口径计算在手/预扣/可领量，并登记真实 ORM 对象。"""

    materials: list[_Material] = field(default_factory=list)
    receipts: list[_Receipt] = field(default_factory=list)
    lots: list[_Lot] = field(default_factory=list)
    req_reservations: list[_ReqReservation] = field(default_factory=list)
    scraps: list[HardwareScrap] = field(default_factory=list)
    scrap_items: list[HardwareScrapItem] = field(default_factory=list)
    movements: list[HardwareMovement] = field(default_factory=list)

    # ── 业务口径 ──
    def on_hand(self, mid: UUID) -> Decimal:
        accepted = {r.id for r in self.receipts if r.status == "accepted" and not r.is_deleted}
        return sum(
            (lot.remaining_quantity for lot in self.lots
             if lot.material_id == mid and lot.receipt_id in accepted and not lot.is_deleted),
            Decimal("0"),
        )

    def scrap_reserved(self, mid: UUID) -> Decimal:
        """报废预扣：pending/approved 单的明细量合计（service.SCRAP_RESERVING_STATUSES）。"""
        live = {s.id for s in self.scraps
                if s.status in hw.SCRAP_RESERVING_STATUSES and not s.is_deleted}
        return sum(
            (i.quantity for i in self.scrap_items
             if i.scrap_id in live and i.material_id == mid and not i.is_deleted),
            Decimal("0"),
        )

    def available(self, mid: UUID) -> Decimal:
        return self.on_hand(mid) - self.reserved(mid)

    def reserved(self, mid: UUID) -> Decimal:
        """领料预扣 + 报废预扣合并（service._reserved_subquery 口径）。"""
        req = sum((r.need_qty for r in self.req_reservations if r.material_id == mid), Decimal("0"))
        return req + self.scrap_reserved(mid)

    # ── 查询应答 ──
    def match(self, name: str, spec: str | None) -> list[_Material]:
        return [
            m for m in self.materials
            if m.name == name and (spec is None or m.spec == spec)
            and not m.is_deleted and m.active
        ][:1]

    def fifo_lots(self, mid: UUID) -> list[_Lot]:
        accepted = {r.id for r in self.receipts if r.status == "accepted" and not r.is_deleted}
        rows = [
            lot for lot in self.lots
            if lot.material_id == mid and lot.receipt_id in accepted
            and not lot.is_deleted and lot.remaining_quantity > Decimal("0")
        ]
        return sorted(rows, key=lambda lot: (lot.arrived_at, lot.created_at))

    def items_of(self, scrap_id: UUID) -> list[HardwareScrapItem]:
        return [i for i in self.scrap_items if i.scrap_id == scrap_id and not i.is_deleted]

    def scrap_by_instance(self, code: str) -> list[HardwareScrap]:
        return [s for s in self.scraps if s.approval_instance_code == code and not s.is_deleted]

    def pending_feishu_scraps(self) -> list[HardwareScrap]:
        return [s for s in self.scraps if s.approval_channel == "feishu" and s.status == "pending"]

    def max_doc(self, prefix: str) -> str | None:
        nos = [s.scrap_no for s in self.scraps if s.scrap_no and s.scrap_no.startswith(prefix)]
        nos += [m.movement_no for m in self.movements if m.movement_no and m.movement_no.startswith(prefix)]
        return max(nos) if nos else None

    def register(self, obj: Any) -> None:
        if getattr(obj, "id", None) is None:
            obj.id = uuid4()
        if getattr(obj, "is_deleted", False) is None:
            obj.is_deleted = False
        if isinstance(obj, HardwareScrap):
            self.scraps.append(obj)
        elif isinstance(obj, HardwareScrapItem):
            self.scrap_items.append(obj)
        elif isinstance(obj, HardwareMovement):
            self.movements.append(obj)

    def get(self, model: Any, obj_id: Any) -> Any:
        table: dict[type, list[Any]] = {
            HardwareScrap: self.scraps,
            HardwareScrapItem: self.scrap_items,
            HardwareMaterial: self.materials,
            HardwareReceiptItem: self.lots,
            HardwareReceipt: self.receipts,
        }
        return next((o for o in table.get(model, []) if o.id == obj_id), None)

    # ── SAVEPOINT 快照/回滚（模拟 begin_nested 的局部回滚）──
    def snapshot(self) -> dict[str, Any]:
        return {
            "lots": {lot.id: lot.remaining_quantity for lot in self.lots},
            "scraps": {
                s.id: (s.status, s.approval_status, s.approved_by, s.executed_by,
                       s.lot_allocations, s.remark, s.rejected_by)
                for s in self.scraps
            },
            "n_items": len(self.scrap_items),
            "n_mv": len(self.movements),
        }

    def restore(self, snap: dict[str, Any]) -> None:
        for lot in self.lots:
            lot.remaining_quantity = snap["lots"][lot.id]
        for s in self.scraps:
            if s.id in snap["scraps"]:
                (s.status, s.approval_status, s.approved_by, s.executed_by,
                 s.lot_allocations, s.remark, s.rejected_by) = snap["scraps"][s.id]
        del self.scrap_items[snap["n_items"]:]
        del self.movements[snap["n_mv"]:]


class _Rows:
    def __init__(self, rows: list[Any]) -> None:
        self._rows = rows

    def scalars(self) -> _Rows:
        return self

    def all(self) -> list[Any]:
        return list(self._rows)

    def first(self) -> Any:
        return self._rows[0] if self._rows else None


class _RoutingDB:
    """按语句路由的假会话：按首列 entity + 绑定参数名应答真实的 service 查询。"""

    def __init__(self, wh: _Warehouse) -> None:
        self.wh = wh
        self.flushed = 0
        self.savepoint_rollbacks = 0

    async def execute(self, stmt: Any, params: Any = None) -> _Rows:
        if isinstance(params, dict) and "no" in params:
            # 固定审批人 identity 查询（按工号换 feishu_user_id）
            return _Rows([("chenjiao", "陈娇")])
        cds = getattr(stmt, "column_descriptions", None)
        entity = cds[0].get("entity") if cds else None
        p = stmt.compile().params
        if entity is HardwareScrapItem:
            return _Rows(self.wh.items_of(p["scrap_id_1"]))
        if entity is HardwareMaterial:
            return _Rows(self.wh.match(p["name_1"], p.get("spec_1")))
        if entity is HardwareReceiptItem:
            return _Rows(self.wh.fifo_lots(p["material_id_1"]))
        if entity is HardwareScrap:
            if "approval_instance_code_1" in p:
                return _Rows(self.wh.scrap_by_instance(p["approval_instance_code_1"]))
            return _Rows(self.wh.pending_feishu_scraps())
        return _Rows([])

    async def scalar(self, stmt: Any) -> Any:
        sql = str(stmt)
        p = stmt.compile().params
        if "hardware_requisition_items" in sql:
            return self.wh.reserved(p["material_id_1"])
        if "hardware_receipt_items" in sql:
            return self.wh.on_hand(p["material_id_1"])
        (pattern,) = p.values()
        return self.wh.max_doc(str(pattern).rstrip("%"))

    async def get(self, model: Any, obj_id: Any) -> Any:
        return self.wh.get(model, obj_id)

    def add(self, obj: Any) -> None:
        self.wh.register(obj)

    async def flush(self) -> None:
        self.flushed += 1

    @asynccontextmanager
    async def begin_nested(self) -> AsyncIterator[None]:
        """模拟 SAVEPOINT：块内异常 → 恢复快照（真库会回滚到保存点）。"""
        snap = self.wh.snapshot()
        try:
            yield
        except Exception:
            self.wh.restore(snap)
            self.savepoint_rollbacks += 1
            raise


# ═══════════════════════════════════════════════════════════════
# 夹具
# ═══════════════════════════════════════════════════════════════

T0 = datetime(2026, 12, 1, tzinfo=UTC)


def _add_material(wh: _Warehouse, name: str, spec: str, lots: list[tuple[str, Decimal, int]]) -> _Material:
    """建物料 + 若干 accepted 批次（lot_no, 余量, 到货天数偏移）。"""
    mat = _Material(id=uuid4(), name=name, spec=spec)
    wh.materials.append(mat)
    for lot_no, qty, day in lots:
        rc = _Receipt(id=uuid4())
        wh.receipts.append(rc)
        wh.lots.append(
            _Lot(
                id=uuid4(), receipt_id=rc.id, material_id=mat.id, lot_no=lot_no,
                remaining_quantity=qty, arrived_at=T0 + timedelta(days=day),
                created_at=T0 + timedelta(days=day),
            )
        )
    return mat


def _fill_form(rows: list[tuple[_Material, int]], reason: str = "法兰接口开裂") -> list[dict[str, Any]]:
    """飞书「五金库报废出库-填报」分支的实例表单。"""
    return [
        {
            "id": ai.KIND_WIDGET_ID, "name": "领/退料", "type": "radioV2",
            "value": "五金库报废出库-填报",
            "option": {"key": FILL_KEY, "text": "五金库报废出库-填报"},
        },
        {"id": "w-reason", "name": "报废原因", "type": "textarea", "value": reason},
        {
            "id": "w-detail", "name": "五金库报废出库明细", "type": "fieldList",
            "value": [
                [
                    {"name": "物资名称", "value": m.name},
                    {"name": "规格型号", "value": m.spec},
                    {"name": "计量单位", "value": m.unit},
                    {"name": "报废量", "value": qty},
                ]
                for m, qty in rows
            ],
        },
    ]


def _instance(form: list[dict[str, Any]], status: str = "PENDING") -> dict[str, Any]:
    return {
        "approval_code": APPROVAL_CODE, "status": status, "form": form,
        "open_id": "ou_starter", "user_id": "u_starter",
    }


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch) -> Any:
    """离线环境：飞书配置项、发起人解析、镜像即时刷新全部替身。

    网络护栏：任何未在本测试里显式替身的飞书请求一律直接报错——单测绝不能
    拿 .env 里的真凭据打真接口。
    """
    async def _no_network(method: str, url: str, **_: Any) -> dict[str, Any]:
        raise AssertionError(f"单测禁止触网: {method} {url}")

    monkeypatch.setattr(feishu_http, "feishu_request", _no_network)
    monkeypatch.setattr(
        ai, "_fetch_instance",
        lambda code: _async({"approval_code": APPROVAL_CODE, "status": "PENDING",
                             "form": [], "open_id": "ou_starter", "user_id": "u_starter"}),
    )
    monkeypatch.setattr(ai, "get_approval_code", lambda: APPROVAL_CODE)
    monkeypatch.setattr(ai, "_scrap_fill_kind_value", lambda: FILL_KEY)
    monkeypatch.setattr(
        ai, "_starter",
        lambda _db, _inst: _async({"name": "叶海斌", "dept": "AI创新部",
                                   "open_id": "ou_starter", "identity_id": "", "user_id": "u_starter"}),
    )
    # 镜像三值即时刷新会起后台任务连库；单测只登记 dirty 集合
    monkeypatch.setattr(mirror_sync, "_schedule_immediate_flush", lambda: None)
    mirror_sync._pending_stock_ids.clear()
    return monkeypatch


async def _async(value: Any) -> Any:
    return value


def _returns(value: Any) -> Any:
    """构造「返回固定值的 async 函数」替身（monkeypatch 用）。"""
    async def _fn(*_: Any, **__: Any) -> Any:
        return value
    return _fn


async def _ingest(wh: _Warehouse, form: list[dict[str, Any]], code: str, status: str = "PENDING") -> dict[str, Any]:
    db = _RoutingDB(wh)
    return await ai.ingest_instance(db, code, instance=_instance(form, status))  # type: ignore[arg-type]


async def _sync(wh: _Warehouse, code: str, status: str) -> dict[str, Any]:
    return await ai.sync_status(_RoutingDB(wh), code, status=status)  # type: ignore[arg-type]


def _scrap_of(wh: _Warehouse, code: str) -> HardwareScrap:
    return wh.scrap_by_instance(code)[0]


def _scrap_movements(wh: _Warehouse) -> list[HardwareMovement]:
    return [m for m in wh.movements if m.business_type == "scrap"]


# ═══════════════════════════════════════════════════════════════
# 1. 填报摄取
# ═══════════════════════════════════════════════════════════════


class TestFillIngest:
    @pytest.mark.asyncio
    async def test_fill_form_creates_pending_scrap_and_reserves_stock(self, env: Any) -> None:
        """员工在飞书填「报废出库-填报」→ 建报废单 pending，预扣立即生效。

        在手不变、可报废量下降等量；审批人固定陈娇；报废原因自由文本进
        reason_note；镜像三值登记了该物料（审批表单「可报废量」列要即时刷新）。
        """
        wh = _Warehouse()
        m = _add_material(wh, "ABS三通", "DN20", [("L1", Decimal("10"), 0)])
        before = wh.available(m.id)

        result = await _ingest(wh, _fill_form([(m, 3)]), "INST-FILL-001")

        assert result["action"] == "ingested" and result["kind"] == "报废"
        scrap = _scrap_of(wh, "INST-FILL-001")
        assert scrap.status == "pending"
        assert scrap.approval_channel == "feishu" and scrap.approval_status == "pending"
        assert scrap.approver_name == "陈娇"
        assert scrap.scrap_reason == "damaged" and scrap.reason_note == "法兰接口开裂"
        assert scrap.requested_by == "叶海斌" and scrap.dept_name == "AI创新部"
        # 预扣算术：在手不变、可报废量恰好少 3
        assert wh.on_hand(m.id) == Decimal("10")
        assert wh.available(m.id) == before - Decimal("3")
        assert str(m.id) in mirror_sync._pending_stock_ids
        # 审批未通过前零流水（审批不动库存）
        assert _scrap_movements(wh) == []

    @pytest.mark.asyncio
    async def test_reingest_same_instance_is_idempotent(self, env: Any) -> None:
        """同一实例被 started 事件和对账各送一次 → 第二次 action=exists，不重复建单。"""
        wh = _Warehouse()
        m = _add_material(wh, "ABS三通", "DN20", [("L1", Decimal("10"), 0)])
        form = _fill_form([(m, 3)])
        await _ingest(wh, form, "INST-FILL-DUP")
        again = await _ingest(wh, form, "INST-FILL-DUP")
        assert again["action"] == "exists"
        assert len(wh.scraps) == 1
        assert wh.available(m.id) == Decimal("7")

    @pytest.mark.asyncio
    async def test_unit_mismatch_is_rejected_before_creating_scrap(self, env: Any) -> None:
        """飞书表单 4 个下拉不联动，员工选了「ABS三通 + 米」→ 计量单位不一致拒收，不建单。"""
        wh = _Warehouse()
        m = _add_material(wh, "ABS三通", "DN20", [("L1", Decimal("10"), 0)])
        form = _fill_form([(m, 3)])
        form[2]["value"][0][2]["value"] = "米"
        with pytest.raises(ai.IngestError, match="计量单位不一致"):
            await _ingest(wh, form, "INST-FILL-UNIT")
        assert wh.scraps == []


# ═══════════════════════════════════════════════════════════════
# 2. APPROVED 自动出库
# ═══════════════════════════════════════════════════════════════


class TestApprovedAutoExecute:
    @pytest.mark.asyncio
    async def test_approved_deducts_fifo_and_keeps_available_consistent(self, env: Any) -> None:
        """实例 APPROVED（仓管已在飞书办理出库）→ 自动 approve+execute。

        扣最早到货批次、逐批写 outbound/scrap 流水（ref 指向报废单）；
        在手 −3、预扣 −3、可报废量回到报废前；lot_allocations 留档。
        """
        wh = _Warehouse()
        m = _add_material(wh, "ABS三通", "DN20", [("L-OLD", Decimal("2"), 0), ("L-NEW", Decimal("8"), 5)])
        before_available = wh.available(m.id)  # 10
        await _ingest(wh, _fill_form([(m, 3)]), "INST-AP-001")
        assert wh.available(m.id) == Decimal("7")  # 预扣生效

        r = await _sync(wh, "INST-AP-001", "APPROVED")

        assert r["status"] == "issued"
        scrap = _scrap_of(wh, "INST-AP-001")
        assert scrap.status == "issued" and scrap.approval_status == "approved"
        assert scrap.approved_by == "陈娇" and "仓管办理" in (scrap.executed_by or "")
        # FIFO：先扣光老批次 2，再从新批次扣 1
        by_lot = {lot.lot_no: lot.remaining_quantity for lot in wh.lots}
        assert by_lot == {"L-OLD": Decimal("0"), "L-NEW": Decimal("7")}
        mvs = _scrap_movements(wh)
        assert [(mv.lot_no, mv.quantity, mv.direction) for mv in mvs] == [
            ("L-OLD", Decimal("2"), "outbound"), ("L-NEW", Decimal("1"), "outbound"),
        ]
        assert all(mv.ref_table == "hardware_scraps" and mv.ref_id == scrap.id for mv in mvs)
        # 三值算术自洽：实扣后预扣同步退出，可报废量回到报废前
        assert wh.on_hand(m.id) == Decimal("7")
        assert wh.scrap_reserved(m.id) == Decimal("0")
        assert wh.available(m.id) == before_available - Decimal("3")
        assert [(a["lot_no"], a["qty"]) for a in (scrap.lot_allocations or [])] == [("L-OLD", 2.0), ("L-NEW", 1.0)]

    @pytest.mark.asyncio
    async def test_multi_row_fill_deducts_each_material(self, env: Any) -> None:
        """一单填报两种物料 → APPROVED 后各自按 FIFO 扣减、各写各的流水。"""
        wh = _Warehouse()
        m1 = _add_material(wh, "ABS三通", "DN20", [("A1", Decimal("5"), 0)])
        m2 = _add_material(wh, "ABS弯头", "DN65", [("B1", Decimal("4"), 0)])
        await _ingest(wh, _fill_form([(m1, 2), (m2, 3)]), "INST-AP-MULTI")
        await _sync(wh, "INST-AP-MULTI", "APPROVED")
        assert wh.on_hand(m1.id) == Decimal("3") and wh.on_hand(m2.id) == Decimal("1")
        assert len(_scrap_movements(wh)) == 2
        assert {mv.material_name for mv in _scrap_movements(wh)} == {"ABS三通", "ABS弯头"}

    @pytest.mark.asyncio
    async def test_late_approved_found_by_reconcile_executes_immediately(self, env: Any) -> None:
        """started 事件丢失，对账拉到实例时已是 APPROVED → 建单即执行（迟到状态补偿）。"""
        wh = _Warehouse()
        m = _add_material(wh, "ABS三通", "DN20", [("L1", Decimal("10"), 0)])
        result = await _ingest(wh, _fill_form([(m, 4)]), "INST-LATE", status="APPROVED")
        assert result["status"] == "issued"
        assert wh.on_hand(m.id) == Decimal("6")
        assert len(_scrap_movements(wh)) == 1

    @pytest.mark.asyncio
    async def test_issued_scrap_cannot_be_executed_twice(self, env: Any) -> None:
        """已出库的报废单再调 execute → 拒绝，库存不会二次扣减。"""
        wh = _Warehouse()
        m = _add_material(wh, "ABS三通", "DN20", [("L1", Decimal("10"), 0)])
        await _ingest(wh, _fill_form([(m, 3)]), "INST-AP-TWICE")
        await _sync(wh, "INST-AP-TWICE", "APPROVED")
        with pytest.raises(HardwareError, match="不可出库"):
            await scrap_service.execute_scrap(_RoutingDB(wh), _scrap_of(wh, "INST-AP-TWICE").id, executed_by="x")  # type: ignore[arg-type]
        assert wh.on_hand(m.id) == Decimal("7")


# ═══════════════════════════════════════════════════════════════
# 3. 驳回 / 撤回释放预扣
# ═══════════════════════════════════════════════════════════════


class TestRejectAndCancelReleaseReservation:
    @pytest.mark.asyncio
    async def test_rejected_releases_reservation_with_zero_movement(self, env: Any) -> None:
        """审批人驳回 → rejected，可报废量恢复，零流水。"""
        wh = _Warehouse()
        m = _add_material(wh, "ABS三通", "DN20", [("L1", Decimal("10"), 0)])
        await _ingest(wh, _fill_form([(m, 3)]), "INST-RJ-001")
        await _sync(wh, "INST-RJ-001", "REJECTED")
        scrap = _scrap_of(wh, "INST-RJ-001")
        assert scrap.status == "rejected" and scrap.approval_status == "rejected"
        assert "飞书审批驳回" in (scrap.rejected_reason or "")
        assert wh.available(m.id) == Decimal("10") and wh.on_hand(m.id) == Decimal("10")
        assert _scrap_movements(wh) == []

    @pytest.mark.asyncio
    async def test_canceled_event_releases_reservation_without_calling_cancel_api(
        self, env: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """发起人在飞书撤回报废申请 → CANCELED 事件 → cancelled，预扣释放。

        回归：cancel_scrap 原无条件调 cancel_scrap_approval，而它第一行 import
        的平台 cancel_instance 根本不存在 → ImportError → 事件事务回滚 → 单据
        永远 pending、额度被白占。实例既然已撤回，就不该再去调撤回接口。
        """
        calls: list[dict[str, Any]] = []

        async def _fake_request(method: str, url: str, **kw: Any) -> dict[str, Any]:
            calls.append({"method": method, "url": url, **kw})
            return {}

        async def _token(**_: Any) -> str:
            return "t"

        monkeypatch.setattr(feishu_http, "feishu_request", _fake_request)
        monkeypatch.setattr(feishu_http, "get_tenant_token", _token)

        wh = _Warehouse()
        m = _add_material(wh, "ABS三通", "DN20", [("L1", Decimal("10"), 0)])
        await _ingest(wh, _fill_form([(m, 3)]), "INST-CX-001")
        r = await _sync(wh, "INST-CX-001", "CANCELED")

        assert r["status"] == "cancelled"
        scrap = _scrap_of(wh, "INST-CX-001")
        assert scrap.approval_status == "cancelled"
        assert "撤回失败" not in (scrap.remark or "")
        assert wh.available(m.id) == Decimal("10") and _scrap_movements(wh) == []
        assert calls == [], "实例已由飞书撤回，不应再调撤回接口"

    @pytest.mark.asyncio
    async def test_platform_cancel_calls_feishu_withdraw_as_starter(
        self, env: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """平台「撤回」飞书通道待审单 → 以提交人身份撤回实例，再释放预扣。"""
        calls: list[dict[str, Any]] = []

        async def _fake_request(method: str, url: str, **kw: Any) -> dict[str, Any]:
            calls.append({"method": method, "url": url, **kw})
            return {}

        async def _token(**_: Any) -> str:
            return "tok"

        monkeypatch.setattr(feishu_http, "feishu_request", _fake_request)
        monkeypatch.setattr(feishu_http, "get_tenant_token", _token)
        monkeypatch.setattr(ac, "get_approval_code", lambda: APPROVAL_CODE)
        monkeypatch.setattr(ac.FeishuApprovalChannel, "_credentials", staticmethod(lambda: ("aid", "asec")))
        monkeypatch.setattr(ac, "_resolve_scrap_starter_user_id", _returns("u_starter"))

        wh = _Warehouse()
        m = _add_material(wh, "ABS三通", "DN20", [("L1", Decimal("10"), 0)])
        await _ingest(wh, _fill_form([(m, 3)]), "INST-PC-001")
        scrap = await scrap_service.cancel_scrap(_RoutingDB(wh), _scrap_of(wh, "INST-PC-001").id)  # type: ignore[arg-type]

        assert scrap.status == "cancelled" and scrap.approval_status == "cancelled"
        assert wh.available(m.id) == Decimal("10")
        assert len(calls) == 1
        assert calls[0]["method"] == "POST" and calls[0]["url"].endswith("/approval/v4/instances/cancel")
        assert calls[0]["json_body"] == {
            "approval_code": APPROVAL_CODE, "instance_code": "INST-PC-001", "user_id": "u_starter",
        }
        assert calls[0]["params"] == {"user_id_type": "user_id"}


# ═══════════════════════════════════════════════════════════════
# 4. 幂等：重复送达 / 迟到结论
# ═══════════════════════════════════════════════════════════════


class TestIdempotencyAndLateResults:
    @pytest.mark.asyncio
    async def test_duplicate_approved_delivery_is_silent(self, env: Any) -> None:
        """同一实例的 APPROVED 被事件/轮询/对账重复送达 → 状态不变、不重复扣减、不加备注。

        回归：2026-12-28 前对已 issued 的单也追加「飞书审批单后续通过（单据
        已在平台处理，不重复生效）」——正常飞书通过的单被对账打上自相矛盾留痕。
        """
        wh = _Warehouse()
        m = _add_material(wh, "ABS三通", "DN20", [("L1", Decimal("10"), 0)])
        await _ingest(wh, _fill_form([(m, 3)]), "INST-IDEM")
        await _sync(wh, "INST-IDEM", "APPROVED")
        remark_after_first = _scrap_of(wh, "INST-IDEM").remark
        for _ in range(2):
            await _sync(wh, "INST-IDEM", "APPROVED")
        scrap = _scrap_of(wh, "INST-IDEM")
        assert scrap.status == "issued" and scrap.remark == remark_after_first
        assert "不重复生效" not in (scrap.remark or "")
        assert wh.on_hand(m.id) == Decimal("7") and len(_scrap_movements(wh)) == 1

    @pytest.mark.asyncio
    async def test_duplicate_rejected_delivery_is_silent(self, env: Any) -> None:
        """重复送达的 REJECTED 同理静默。"""
        wh = _Warehouse()
        m = _add_material(wh, "ABS三通", "DN20", [("L1", Decimal("10"), 0)])
        await _ingest(wh, _fill_form([(m, 3)]), "INST-IDEM-RJ")
        await _sync(wh, "INST-IDEM-RJ", "REJECTED")
        first = _scrap_of(wh, "INST-IDEM-RJ").remark
        await _sync(wh, "INST-IDEM-RJ", "REJECTED")
        assert _scrap_of(wh, "INST-IDEM-RJ").status == "rejected"
        assert _scrap_of(wh, "INST-IDEM-RJ").remark == first

    @pytest.mark.asyncio
    async def test_feishu_approved_after_platform_rejected_only_leaves_a_note(self, env: Any) -> None:
        """平台已驳回、审批人之后在飞书点了通过 → 结论矛盾：只留痕，不改状态、不动账。"""
        wh = _Warehouse()
        m = _add_material(wh, "ABS三通", "DN20", [("L1", Decimal("10"), 0)])
        await _ingest(wh, _fill_form([(m, 3)]), "INST-LATE-OK")
        await scrap_service.reject_scrap(
            _RoutingDB(wh), _scrap_of(wh, "INST-LATE-OK").id,  # type: ignore[arg-type]
            rejected_by="陈娇", reason="平台驳回：实物未核对",
        )
        await _sync(wh, "INST-LATE-OK", "APPROVED")
        scrap = _scrap_of(wh, "INST-LATE-OK")
        assert scrap.status == "rejected"
        assert "飞书审批单后续通过" in (scrap.remark or "") and "不重复生效" in (scrap.remark or "")
        assert wh.on_hand(m.id) == Decimal("10") and _scrap_movements(wh) == []

    @pytest.mark.asyncio
    async def test_platform_approved_scrap_ignores_late_feishu_approval(self, env: Any) -> None:
        """平台先「通过」（待出库）后飞书实例也通过 → 仍停在 approved 等仓管出库，不自动扣。"""
        wh = _Warehouse()
        m = _add_material(wh, "ABS三通", "DN20", [("L1", Decimal("10"), 0)])
        await _ingest(wh, _fill_form([(m, 3)]), "INST-PA-001")
        scrap = _scrap_of(wh, "INST-PA-001")
        scrap.status, scrap.approval_status = "approved", "approved"  # 平台通过后的态
        await _sync(wh, "INST-PA-001", "APPROVED")
        assert scrap.status == "approved" and wh.on_hand(m.id) == Decimal("10")
        assert _scrap_movements(wh) == []


# ═══════════════════════════════════════════════════════════════
# 5. 可报废量不足 / 与领料共用额度
# ═══════════════════════════════════════════════════════════════


class TestShortage:
    @pytest.mark.asyncio
    async def test_over_available_is_rejected_not_reserved_and_instance_withdrawn(
        self, env: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """申请量 > 可报废量 → rejected 留痕单、不预扣、撤回飞书实例、挂提交后通知。"""
        calls: list[dict[str, Any]] = []

        async def _fake_request(method: str, url: str, **kw: Any) -> dict[str, Any]:
            calls.append({"url": url, **kw})
            return {}

        async def _token(**_: Any) -> str:
            return "tok"

        monkeypatch.setattr(feishu_http, "feishu_request", _fake_request)
        monkeypatch.setattr(feishu_http, "get_tenant_token", _token)
        monkeypatch.setattr(ai, "_credentials", lambda: ("aid", "asec"))

        wh = _Warehouse()
        m = _add_material(wh, "ABS三通", "DN20", [("L1", Decimal("2"), 0)])
        result = await _ingest(wh, _fill_form([(m, 5)]), "INST-SHORT")

        assert result["action"] == "rejected_scrap" and result["doc_no"].startswith("WJK-BF-")
        scrap = wh.scraps[0]
        assert scrap.status == "rejected" and "可报废量不足" in (scrap.remark or "")
        # 未预扣、零流水；实例被退回；通知挂在提交后
        assert wh.scrap_reserved(m.id) == Decimal("0") and wh.available(m.id) == Decimal("2")
        assert _scrap_movements(wh) == []
        assert len(calls) == 1 and calls[0]["json_body"]["instance_code"] == "INST-SHORT"
        assert result["_after_commit"] is ai._notify_scrap_rejected

    @pytest.mark.asyncio
    async def test_scrap_quantity_shares_quota_with_pending_requisition(self, env: Any) -> None:
        """领料单 pending 占用的量，报废填报不能再用（可报废量 = 库存 − 领料/报废占用）。"""
        wh = _Warehouse()
        m = _add_material(wh, "ABS三通", "DN20", [("L1", Decimal("10"), 0)])
        wh.req_reservations.append(_ReqReservation(material_id=m.id, need_qty=Decimal("8")))
        result = await _ingest(wh, _fill_form([(m, 5)]), "INST-SHARE")
        assert result["action"] == "rejected_scrap"
        assert wh.scraps[0].status == "rejected"
        # 刚好等于剩余额度则可通过
        ok = await _ingest(wh, _fill_form([(m, 2)]), "INST-SHARE-OK")
        assert ok["action"] == "ingested" and wh.available(m.id) == Decimal("0")


# ═══════════════════════════════════════════════════════════════
# 6. 轮询兜底
# ═══════════════════════════════════════════════════════════════


class _FakeChannel:
    def __init__(self, results: dict[str, str | None]) -> None:
        self.results = results

    async def poll_scrap_result(self, _db: Any, scrap: HardwareScrap) -> str | None:
        return self.results.get(scrap.approval_instance_code or "")


class TestPollingFallback:
    @pytest.mark.asyncio
    async def test_poll_releases_reservation_when_instance_canceled(self, env: Any, monkeypatch: pytest.MonkeyPatch) -> None:
        """撤回事件丢失 → 轮询发现实例 CANCELED → cancelled、释放预扣。

        回归：poll_scrap_result 原来不认 CANCELED，返回 None，单据永远 pending。
        """
        wh = _Warehouse()
        m = _add_material(wh, "ABS三通", "DN20", [("L1", Decimal("10"), 0)])
        await _ingest(wh, _fill_form([(m, 3)]), "INST-POLL-CX")
        monkeypatch.setattr(ac, "get_scrap_approval_channel", lambda: _FakeChannel({"INST-POLL-CX": "canceled"}))

        stats = await ac.poll_pending_scraps(_RoutingDB(wh))  # type: ignore[arg-type]

        assert stats == {"checked": 1, "approved": 0, "rejected": 0, "cancelled": 1}
        assert _scrap_of(wh, "INST-POLL-CX").status == "cancelled"
        assert wh.available(m.id) == Decimal("10") and _scrap_movements(wh) == []

    @pytest.mark.asyncio
    async def test_poll_approved_executes_fifo(self, env: Any, monkeypatch: pytest.MonkeyPatch) -> None:
        """轮询到 APPROVED 与事件回流同口径：approve+execute 实扣。"""
        wh = _Warehouse()
        m = _add_material(wh, "ABS三通", "DN20", [("L1", Decimal("10"), 0)])
        await _ingest(wh, _fill_form([(m, 3)]), "INST-POLL-OK")
        monkeypatch.setattr(ac, "get_scrap_approval_channel", lambda: _FakeChannel({"INST-POLL-OK": "approved"}))
        stats = await ac.poll_pending_scraps(_RoutingDB(wh))  # type: ignore[arg-type]
        assert stats["approved"] == 1 and wh.on_hand(m.id) == Decimal("7")
        assert _scrap_of(wh, "INST-POLL-OK").status == "issued"

    @pytest.mark.asyncio
    async def test_one_failing_scrap_does_not_block_siblings(
        self, env: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """两张待审，第一张扣减失败 → 只回滚它自己（保持 pending 下轮重试），第二张照常出库。

        回归：此前异常直接冲出循环，同轮其它单跟着回滚、退料轮询不再执行，
        一张坏单冻结整条审批轮询。
        """
        wh = _Warehouse()
        good = _add_material(wh, "ABS三通", "DN20", [("G1", Decimal("10"), 0)])
        bad = _add_material(wh, "ABS弯头", "DN65", [("B1", Decimal("10"), 0)])
        await _ingest(wh, _fill_form([(bad, 3)]), "INST-BAD")
        await _ingest(wh, _fill_form([(good, 3)]), "INST-GOOD")
        # 坏单的批次在审批期间被盘点清掉 → 执行时 FIFO 缺口
        for lot in wh.lots:
            if lot.material_id == bad.id:
                lot.remaining_quantity = Decimal("0")
        logged: list[tuple[Any, ...]] = []
        monkeypatch.setattr(ac.logger, "exception", lambda *a, **k: logged.append(a))

        monkeypatch.setattr(
            ac, "get_scrap_approval_channel",
            lambda: _FakeChannel({"INST-BAD": "approved", "INST-GOOD": "approved"}),
        )
        db = _RoutingDB(wh)
        stats = await ac.poll_pending_scraps(db)  # type: ignore[arg-type]

        assert stats == {"checked": 2, "approved": 1, "rejected": 0, "cancelled": 0}
        assert _scrap_of(wh, "INST-GOOD").status == "issued" and wh.on_hand(good.id) == Decimal("7")
        bad_scrap = _scrap_of(wh, "INST-BAD")
        assert bad_scrap.status == "pending" and bad_scrap.approval_status == "pending"
        assert bad_scrap.lot_allocations is None
        assert db.savepoint_rollbacks == 1
        # 坏单的批次没被部分扣减；失败被记录（下轮重试）
        assert all(lot.remaining_quantity == Decimal("0") for lot in wh.lots if lot.material_id == bad.id)
        assert logged and "保持待审批下轮重试" in logged[0][0]


# ═══════════════════════════════════════════════════════════════
# 7. 撤回接口本地补位
# ═══════════════════════════════════════════════════════════════


class TestCancelApprovalInstanceShim:
    @pytest.mark.asyncio
    async def test_posts_cancel_with_starter_identity(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """按飞书审批 OpenAPI 以提交人身份撤回：POST instances/cancel，user_id_type=user_id。"""
        seen: dict[str, Any] = {}

        async def _fake_request(method: str, url: str, **kw: Any) -> dict[str, Any]:
            seen.update({"method": method, "url": url, **kw})
            return {}

        async def _token(app_id: str | None = None, app_secret: str | None = None) -> str:
            seen["creds"] = (app_id, app_secret)
            return "tok"

        monkeypatch.setattr(feishu_http, "feishu_request", _fake_request)
        monkeypatch.setattr(feishu_http, "get_tenant_token", _token)

        ok = await ac.cancel_approval_instance("DEF", "INST-1", "u_1", app_id="aid", app_secret="asec")

        assert ok is True
        assert seen["method"] == "POST"
        assert seen["url"] == "https://open.feishu.cn/open-apis/approval/v4/instances/cancel"
        assert seen["headers"] == {"Authorization": "Bearer tok"}
        assert seen["params"] == {"user_id_type": "user_id"}
        assert seen["json_body"] == {"approval_code": "DEF", "instance_code": "INST-1", "user_id": "u_1"}
        assert seen["creds"] == ("aid", "asec")

    @pytest.mark.asyncio
    async def test_api_failure_returns_false_instead_of_raising(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """飞书侧失败（定义未开撤销 / 已审批）返回 False 交调用方留痕，不抛、不阻断本地操作。"""
        async def _token(**_: Any) -> str:
            return "tok"

        async def _boom(*_: Any, **__: Any) -> dict[str, Any]:
            raise feishu_http.FeishuAPIError("1390xxx instance already approved")

        monkeypatch.setattr(feishu_http, "get_tenant_token", _token)
        monkeypatch.setattr(feishu_http, "feishu_request", _boom)
        assert await ac.cancel_approval_instance("DEF", "INST-1", "u_1") is False

    @pytest.mark.asyncio
    async def test_platform_approve_on_feishu_channel_scrap_works(
        self, env: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """平台「通过」飞书通道待审单：尽力撤回实例后置 approved（待出库）。

        回归：cancel_scrap_approval 第一行 import 的 cancel_instance 不存在 →
        任何待审报废单的通过/驳回/撤回都 500。
        """
        calls: list[dict[str, Any]] = []

        async def _fake_request(method: str, url: str, **kw: Any) -> dict[str, Any]:
            calls.append({"url": url, **kw})
            return {}

        async def _token(**_: Any) -> str:
            return "tok"

        monkeypatch.setattr(feishu_http, "feishu_request", _fake_request)
        monkeypatch.setattr(feishu_http, "get_tenant_token", _token)
        monkeypatch.setattr(ac, "get_approval_code", lambda: APPROVAL_CODE)
        monkeypatch.setattr(ac.FeishuApprovalChannel, "_credentials", staticmethod(lambda: ("aid", "asec")))
        monkeypatch.setattr(ac, "_resolve_scrap_starter_user_id", _returns("u_starter"))

        wh = _Warehouse()
        m = _add_material(wh, "ABS三通", "DN20", [("L1", Decimal("10"), 0)])
        await _ingest(wh, _fill_form([(m, 3)]), "INST-PLAT-OK")
        scrap = await scrap_service.approve_scrap(
            _RoutingDB(wh), _scrap_of(wh, "INST-PLAT-OK").id, approved_by="陈娇", withdraw_instance=True,  # type: ignore[arg-type]
        )
        assert scrap.status == "approved" and scrap.approval_status == "approved"
        assert len(calls) == 1 and calls[0]["json_body"]["instance_code"] == "INST-PLAT-OK"
        # 预扣保持、不动账，等仓管出库
        assert wh.available(m.id) == Decimal("7") and wh.on_hand(m.id) == Decimal("10")

    @pytest.mark.asyncio
    async def test_manual_channel_scrap_never_calls_feishu(
        self, env: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """manual 通道（飞书分支未配置）的单，平台通过不碰飞书接口。"""
        async def _boom(*_: Any, **__: Any) -> dict[str, Any]:
            raise AssertionError("manual 通道不应调飞书")

        monkeypatch.setattr(feishu_http, "feishu_request", _boom)
        wh = _Warehouse()
        m = _add_material(wh, "ABS三通", "DN20", [("L1", Decimal("10"), 0)])
        scrap = await scrap_service.create_scrap(
            _RoutingDB(wh),  # type: ignore[arg-type]
            dept_name="AI创新部", requested_by="叶海斌", scrap_reason="damaged",
            items=[{"material_id": str(m.id), "quantity": "3"}],
            approver_user_id="chenjiao", approver_name="陈娇",
        )
        env.setattr(ac, "get_scrap_approval_channel", lambda: None)
        await scrap_service.submit_scrap(_RoutingDB(wh), scrap.id)  # type: ignore[arg-type]
        assert scrap.approval_channel == "manual" and scrap.status == "pending"
        approved = await scrap_service.approve_scrap(
            _RoutingDB(wh), scrap.id, approved_by="陈娇", withdraw_instance=True,  # type: ignore[arg-type]
        )
        assert approved.status == "approved"


# ═══════════════════════════════════════════════════════════════
# 8. 指定批次出库（平台发起的报废可指定批次）
# ═══════════════════════════════════════════════════════════════


class TestPreferredLotExecute:
    @pytest.mark.asyncio
    async def test_preferred_lot_beats_fifo(self, env: Any, monkeypatch: pytest.MonkeyPatch) -> None:
        """指定批次出库：即使有更早批次，也只扣指定的那批。"""
        monkeypatch.setattr(ac, "get_scrap_approval_channel", lambda: None)
        wh = _Warehouse()
        m = _add_material(wh, "ABS三通", "DN20", [("L-OLD", Decimal("5"), 0), ("L-NEW", Decimal("5"), 9)])
        new_lot = next(lot for lot in wh.lots if lot.lot_no == "L-NEW")
        scrap = await scrap_service.create_scrap(
            _RoutingDB(wh),  # type: ignore[arg-type]
            dept_name="AI创新部", requested_by="叶海斌", scrap_reason="expired",
            items=[{"material_id": str(m.id), "quantity": "3", "preferred_lot_id": str(new_lot.id)}],
        )
        await scrap_service.submit_scrap(_RoutingDB(wh), scrap.id)  # type: ignore[arg-type]
        await scrap_service.approve_scrap(_RoutingDB(wh), scrap.id, approved_by="陈娇")  # type: ignore[arg-type]
        done = await scrap_service.execute_scrap(_RoutingDB(wh), scrap.id, executed_by="仓管")  # type: ignore[arg-type]

        by_lot = {lot.lot_no: lot.remaining_quantity for lot in wh.lots}
        assert by_lot == {"L-OLD": Decimal("5"), "L-NEW": Decimal("2")}
        assert done.lot_allocations and done.lot_allocations[0]["mode"] == "preferred"
        assert wh.on_hand(m.id) == Decimal("7")

    @pytest.mark.asyncio
    async def test_preferred_lot_insufficient_rejects_whole_execution(self, env: Any, monkeypatch: pytest.MonkeyPatch) -> None:
        """指定批次余额不足 → 整单拒绝出库，零扣减、状态停在 approved 可重试。"""
        monkeypatch.setattr(ac, "get_scrap_approval_channel", lambda: None)
        wh = _Warehouse()
        m = _add_material(wh, "ABS三通", "DN20", [("L-OLD", Decimal("5"), 0), ("L-NEW", Decimal("1"), 9)])
        new_lot = next(lot for lot in wh.lots if lot.lot_no == "L-NEW")
        scrap = await scrap_service.create_scrap(
            _RoutingDB(wh),  # type: ignore[arg-type]
            dept_name="AI创新部", requested_by="叶海斌", scrap_reason="expired",
            items=[{"material_id": str(m.id), "quantity": "3", "preferred_lot_id": str(new_lot.id)}],
        )
        await scrap_service.submit_scrap(_RoutingDB(wh), scrap.id)  # type: ignore[arg-type]
        await scrap_service.approve_scrap(_RoutingDB(wh), scrap.id, approved_by="陈娇")  # type: ignore[arg-type]
        with pytest.raises(HardwareError, match="指定批次余额不足"):
            await scrap_service.execute_scrap(_RoutingDB(wh), scrap.id, executed_by="仓管")  # type: ignore[arg-type]
        assert wh.on_hand(m.id) == Decimal("6") and _scrap_movements(wh) == []
        assert wh.scraps[0].status == "approved"

    @pytest.mark.asyncio
    async def test_submit_rejects_when_available_insufficient(self, env: Any, monkeypatch: pytest.MonkeyPatch) -> None:
        """平台发起的报废提交时也要过可报废量校验（预扣防超卖），不进 pending。"""
        monkeypatch.setattr(ac, "get_scrap_approval_channel", lambda: None)
        wh = _Warehouse()
        m = _add_material(wh, "ABS三通", "DN20", [("L1", Decimal("2"), 0)])
        scrap = await scrap_service.create_scrap(
            _RoutingDB(wh),  # type: ignore[arg-type]
            dept_name="AI创新部", requested_by="叶海斌", scrap_reason="damaged",
            items=[{"material_id": str(m.id), "quantity": "5"}],
        )
        with pytest.raises(HardwareError, match="可报废量不足"):
            await scrap_service.submit_scrap(_RoutingDB(wh), scrap.id)  # type: ignore[arg-type]
        assert scrap.status == "draft"

    @pytest.mark.asyncio
    async def test_direct_class_material_cannot_be_scrapped(self, env: Any) -> None:
        """车间单独需求类（direct）不占库存，无报废概念 → 发起即拒。"""
        wh = _Warehouse()
        m = _Material(id=uuid4(), name="专用定制件", spec="X1", managed_class="direct")
        wh.materials.append(m)
        with pytest.raises(HardwareError, match="无报废概念"):
            await scrap_service.create_scrap(
                _RoutingDB(wh),  # type: ignore[arg-type]
                dept_name="AI创新部", requested_by="叶海斌", scrap_reason="damaged",
                items=[{"material_id": str(m.id), "quantity": "1"}],
            )
