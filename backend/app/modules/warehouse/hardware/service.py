"""五金库库存引擎与单据 service（设计 §三/§四）。

库存口径（收口原则：无单据不动账）：

    on_hand(m)   = Σ receipt_items.remaining_quantity（accepted 入库批次）
    reserved(m)  = Σ requisition_items.need_qty  WHERE 单头 status ∈ (pending, approved)
    available(m) = on_hand − reserved
    预警          = available < safety_stock

- 预扣=纯状态占用（reserved 由状态派生），驳回/取消即释放；
- 实扣=发料时按 FIFO（arrived_at 升序）扣批次 remaining_quantity，
  逐批写 movements（quantity 恒正 + direction 表方向）；
- 入库 accepted：stocked 生成批次占库存；direct 出入双流水净零不占库存。
"""

from __future__ import annotations

import logging
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.warehouse.hardware.models import (
    HardwareLocation,
    HardwareMaterial,
    HardwareMovement,
    HardwareReceipt,
    HardwareReceiptItem,
    HardwareRequisition,
    HardwareRequisitionItem,
    HardwareScrap,
    HardwareScrapItem,
)
from app.modules.warehouse.hardware.schemas import (
    ReceiptCreate,
    ReceiptItemIn,
    RequisitionCreate,
)
from app.platform.identity.models import User

logger = logging.getLogger(__name__)

CN_TZ = ZoneInfo("Asia/Shanghai")
ZERO = Decimal("0")

# 预扣占用状态（reserved 口径）
RESERVING_STATUSES = ("pending", "approved")
# 报废预扣占用状态（与领料单同口径：提交即预扣，出库实扣 / 驳回撤回释放）
SCRAP_RESERVING_STATUSES = ("pending", "approved")

_DOC_PREFIX = {
    HardwareReceipt: "WJK-RK",
    HardwareRequisition: "WJK-LY",
    HardwareMovement: "WJK-MV",
}


def _now() -> datetime:
    return datetime.now(CN_TZ)


class HardwareError(HTTPException):
    """业务校验失败（409/422 语义，走 HTTPException 便于 API 层直通）。"""

    def __init__(self, message: str, status_code: int = 409) -> None:
        super().__init__(status_code=status_code, detail=message)
        self.message = message


# ── 单号：WJK-XX-YYMMDD-NNN 计数式 ──


async def generate_doc_no(
    db: AsyncSession, model: type, prefix: str, *, column: Any = None
) -> str:
    """按当日同前缀序号生成连续单号（仿 safety _gen_hazard_no 模式）。

    column 缺省按模型三分支（一期三表）；二期表显式传列（如
    HardwareStocktake.take_no / HardwareReturn.return_no）。

    **取当日最大序号 +1，不是 count(*)+1**（2026-12-01 修）：
    历史实现用 count 推算下一个号，一旦中间有记录被物理删除（清理测试
    数据、手工修正）或软删（若列参与 count），次日/当日序号就会回退，
    生成一个**已存在**的单号 → 插入撞 uq_*_no 唯一约束 → 整个摄取事务
    回滚，用户看到的是「审批通过但平台没单据、库存没动」。
    取 max 后即使用行被删，序号也只会单调递增，不会重复。
    """
    if column is None:
        column = (
            model.receipt_no
            if model is HardwareReceipt
            else model.req_no
            if model is HardwareRequisition
            else model.movement_no
        )
    head = f"{prefix}-{_now().strftime('%y%m%d')}-"
    last = await db.scalar(
        select(func.max(column)).where(column.like(f"{head}%"))
    )
    seq = 0
    if last:
        try:
            seq = int(str(last).rsplit("-", 1)[-1])
        except (TypeError, ValueError):
            seq = 0
    return f"{head}{seq + 1:03d}"


def build_lot_no(item_id: UUID) -> str:
    """批次号=入库明细行 id 派生（设计 §2.3：lot_no=本行 id 生成）。"""
    return f"LOT{item_id.hex[:10].upper()}"


def fmt_qty(value: Any) -> str:
    """数量的人类可读格式（错误提示/导出/日志用）。

    不要直接用 Decimal.normalize()：它把整十数转成科学计数法
    （Decimal('20').normalize() == Decimal('2E+1')），用户看到「需求 2E+1」。
    这里先按定点展开再剥尾零，保证 20 → "20"、20.50 → "20.5"、0 → "0"。
    """
    try:
        d = value if isinstance(value, Decimal) else Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return str(value)
    if d == d.to_integral_value():
        return str(int(d))
    # 小数：定点展开后剥尾零，避免 2E+1 / 1.500 这类形态
    return format(d.normalize(), "f").rstrip("0").rstrip(".")


# ── 库存口径查询 ──


def _on_hand_subquery():
    return (
        select(
            HardwareReceiptItem.material_id.label("material_id"),
            func.sum(HardwareReceiptItem.remaining_quantity).label("on_hand"),
        )
        .join(HardwareReceipt, HardwareReceipt.id == HardwareReceiptItem.receipt_id)
        .where(
            HardwareReceipt.status == "accepted",
            HardwareReceipt.is_deleted.is_(False),
            HardwareReceiptItem.is_deleted.is_(False),
            HardwareReceiptItem.remaining_quantity.isnot(None),
        )
        .group_by(HardwareReceiptItem.material_id)
        .subquery()
    )


def _scrap_reserved_subquery():
    """报废预扣（2026-11-25）：待审批/待出库的明细量合计（出库动账时随 issued 退出）。"""
    return (
        select(
            HardwareScrapItem.material_id.label("material_id"),
            func.sum(HardwareScrapItem.quantity).label("reserved"),
        )
        .join(HardwareScrap, HardwareScrap.id == HardwareScrapItem.scrap_id)
        .where(
            HardwareScrap.status.in_(SCRAP_RESERVING_STATUSES),
            HardwareScrap.is_deleted.is_(False),
            HardwareScrapItem.is_deleted.is_(False),
        )
        .group_by(HardwareScrapItem.material_id)
        .subquery()
    )


def _reserved_subquery():
    """领料预扣 + 报废预扣合并（reserved 口径；镜像三值同源复用）。

    两域各自按物料聚合后 UNION ALL 再汇总（不能用单侧 LEFT JOIN——另一侧
    空时会把有量的一侧也吃掉）。"""
    req_sq = (
        select(
            HardwareRequisitionItem.material_id.label("material_id"),
            func.sum(HardwareRequisitionItem.need_qty).label("reserved"),
        )
        .join(
            HardwareRequisition,
            HardwareRequisition.id == HardwareRequisitionItem.requisition_id,
        )
        .where(
            HardwareRequisition.status.in_(RESERVING_STATUSES),
            HardwareRequisition.is_deleted.is_(False),
            HardwareRequisitionItem.is_deleted.is_(False),
        )
        .group_by(HardwareRequisitionItem.material_id)
        .subquery()
    )
    scrap_sq = _scrap_reserved_subquery()
    union_sq = (
        select(req_sq.c.material_id.label("material_id"), req_sq.c.reserved.label("reserved"))
        .select_from(req_sq)
        .union_all(
            select(
                scrap_sq.c.material_id.label("material_id"),
                scrap_sq.c.reserved.label("reserved"),
            ).select_from(scrap_sq)
        )
        .subquery()
    )
    return (
        select(
            union_sq.c.material_id.label("material_id"),
            func.sum(union_sq.c.reserved).label("reserved"),
        )
        .group_by(union_sq.c.material_id)
        .subquery()
    )


async def list_stock_rows(
    db: AsyncSession,
    *,
    keyword: str | None = None,
    category: str | None = None,
    managed_class: str | None = "stocked",
    low_only: bool = False,
    page: int = 1,
    page_size: int = 20,
) -> tuple[list[dict[str, Any]], int]:
    """库存总览分页：materials × (on_hand/reserved/available/is_low/low_gap)。"""
    on_hand = _on_hand_subquery()
    reserved = _reserved_subquery()
    stmt = (
        select(
            HardwareMaterial,
            func.coalesce(on_hand.c.on_hand, ZERO).label("on_hand"),
            func.coalesce(reserved.c.reserved, ZERO).label("reserved"),
        )
        .outerjoin(on_hand, on_hand.c.material_id == HardwareMaterial.id)
        .outerjoin(reserved, reserved.c.material_id == HardwareMaterial.id)
        .where(HardwareMaterial.is_deleted.is_(False), HardwareMaterial.active.is_(True))
    )
    if managed_class:
        stmt = stmt.where(HardwareMaterial.managed_class == managed_class)
    if category:
        stmt = stmt.where(HardwareMaterial.category == category)
    if keyword:
        kw = f"%{keyword.strip()}%"
        stmt = stmt.where(
            HardwareMaterial.name.ilike(kw)
            | HardwareMaterial.spec.ilike(kw)
            | func.coalesce(HardwareMaterial.code, "").ilike(kw)
            | func.coalesce(HardwareMaterial.location_no, "").ilike(kw)
        )
    if low_only:
        # available < safety_stock（负 coalesce 前需表达式过滤）
        avail = func.coalesce(on_hand.c.on_hand, ZERO) - func.coalesce(reserved.c.reserved, ZERO)
        stmt = stmt.where(avail < HardwareMaterial.safety_stock)

    total = await db.scalar(
        select(func.count()).select_from(stmt.order_by(None).subquery())
    )
    rows = (
        await db.execute(
            stmt.order_by(HardwareMaterial.category, HardwareMaterial.name)
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
    ).all()

    data = []
    for material, on, res in rows:
        available = (on or ZERO) - (res or ZERO)
        gap = material.safety_stock - available
        data.append(
            {
                "material": material,
                "on_hand": on or ZERO,
                "reserved": res or ZERO,
                "available": available,
                "is_low": available < material.safety_stock,
                "low_gap": gap if gap > ZERO else ZERO,
            }
        )
    return data, int(total or 0)


async def get_material_stock(db: AsyncSession, material_id: UUID) -> dict[str, Any]:
    """单物料库存详情：口径行 + 批次（FIFO 序）+ 近流水。"""
    on_hand = _on_hand_subquery()
    reserved = _reserved_subquery()
    row = (
        await db.execute(
            select(
                HardwareMaterial,
                func.coalesce(on_hand.c.on_hand, ZERO),
                func.coalesce(reserved.c.reserved, ZERO),
            )
            .outerjoin(on_hand, on_hand.c.material_id == HardwareMaterial.id)
            .outerjoin(reserved, reserved.c.material_id == HardwareMaterial.id)
            .where(HardwareMaterial.id == material_id)
        )
    ).first()
    if row is None:
        raise HardwareError("物料不存在", status_code=404)
    material, on, res = row
    available = (on or ZERO) - (res or ZERO)
    gap = material.safety_stock - available

    lots = (
        await db.execute(
            select(HardwareReceiptItem, HardwareLocation.code, HardwareReceipt.receipt_no)
            .join(HardwareReceipt, HardwareReceipt.id == HardwareReceiptItem.receipt_id)
            .outerjoin(HardwareLocation, HardwareLocation.id == HardwareReceiptItem.location_id)
            .where(
                HardwareReceiptItem.material_id == material_id,
                HardwareReceipt.status == "accepted",
                HardwareReceiptItem.is_deleted.is_(False),
            )
            .order_by(HardwareReceiptItem.arrived_at.asc(), HardwareReceiptItem.created_at.asc())
        )
    ).all()
    movements = (
        await db.execute(
            select(HardwareMovement)
            .where(HardwareMovement.material_id == material_id)
            .order_by(HardwareMovement.occurred_at.desc())
            .limit(20)
        )
    ).scalars().all()

    return {
        "material": material,
        "on_hand": on or ZERO,
        "reserved": res or ZERO,
        "available": available,
        "is_low": available < material.safety_stock,
        "low_gap": gap if gap > ZERO else ZERO,
        "lots": [
            {
                "lot_id": item.id,
                "lot_no": item.lot_no,
                "receipt_no": receipt_no,
                "arrived_at": item.arrived_at,
                "expiry_date": item.expiry_date,
                "location_code": loc_code,
                "remaining_quantity": item.remaining_quantity or ZERO,
                "quantity": item.quantity,
            }
            for item, loc_code, receipt_no in lots
        ],
        "recent_movements": list(movements),
    }


async def list_materials(
    db: AsyncSession,
    *,
    keyword: str | None = None,
    category: str | None = None,
    managed_class: str | None = None,
    page: int = 1,
    page_size: int = 50,
) -> tuple[list[HardwareMaterial], int]:
    stmt = select(HardwareMaterial).where(
        HardwareMaterial.is_deleted.is_(False), HardwareMaterial.active.is_(True)
    )
    if managed_class:
        stmt = stmt.where(HardwareMaterial.managed_class == managed_class)
    if category:
        stmt = stmt.where(HardwareMaterial.category == category)
    if keyword:
        kw = f"%{keyword.strip()}%"
        stmt = stmt.where(
            HardwareMaterial.name.ilike(kw)
            | HardwareMaterial.spec.ilike(kw)
            | func.coalesce(HardwareMaterial.code, "").ilike(kw)
            | func.coalesce(HardwareMaterial.location_no, "").ilike(kw)
        )
    total = await db.scalar(select(func.count()).select_from(stmt.subquery()))
    items = (
        await db.execute(
            stmt.order_by(HardwareMaterial.category, HardwareMaterial.name)
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
    ).scalars().all()
    return list(items), int(total or 0)


# ── FIFO ──


async def get_fifo_lots(db: AsyncSession, material_id: UUID) -> list[HardwareReceiptItem]:
    """FIFO 批次序列：arrived_at 升序（临近效期优先），仅 remaining>0。"""
    return list(
        (
            await db.execute(
                select(HardwareReceiptItem)
                .join(HardwareReceipt, HardwareReceipt.id == HardwareReceiptItem.receipt_id)
                .where(
                    HardwareReceiptItem.material_id == material_id,
                    HardwareReceipt.status == "accepted",
                    HardwareReceiptItem.is_deleted.is_(False),
                    HardwareReceiptItem.remaining_quantity > ZERO,
                )
                .order_by(HardwareReceiptItem.arrived_at.asc(), HardwareReceiptItem.created_at.asc())
            )
        ).scalars().all()
    )


async def suggest_fifo_allocation(
    db: AsyncSession, material_id: UUID, qty: Decimal
) -> list[dict[str, Any]]:
    """发料建议（不动账）：按 FIFO 逐批分配，输出 [{lot_no, location_id, available, allocate}]。"""
    lots = await get_fifo_lots(db, material_id)
    remain = qty
    plan: list[dict[str, Any]] = []
    for lot in lots:
        if remain <= ZERO:
            break
        take = min(lot.remaining_quantity or ZERO, remain)
        plan.append(
            {
                "lot_id": str(lot.id),
                "lot_no": lot.lot_no,
                "location_id": str(lot.location_id) if lot.location_id else None,
                "available": lot.remaining_quantity or ZERO,
                "allocate": take,
            }
        )
        remain -= take
    if remain > ZERO:
        plan.append({"shortage": remain, "message": "批次余额不足，缺口见 shortage"})
    return plan


def _consume_fifo(
    lots: list[HardwareReceiptItem], qty: Decimal
) -> list[tuple[HardwareReceiptItem, Decimal]]:
    """在已取出的批次序列上按序扣减（同事务内已锁行），返回 [(lot, take)]。"""
    remain = qty
    allocs: list[tuple[HardwareReceiptItem, Decimal]] = []
    for lot in lots:
        if remain <= ZERO:
            break
        take = min(lot.remaining_quantity or ZERO, remain)
        if take <= ZERO:
            continue
        lot.remaining_quantity = (lot.remaining_quantity or ZERO) - take
        allocs.append((lot, take))
        remain -= take
    if remain > ZERO:
        raise HardwareError(f"批次余额不足，缺口 {fmt_qty(remain)}")
    return allocs


# ── movements 写入 ──


async def _write_movement(
    db: AsyncSession,
    *,
    direction: str,
    business_type: str,
    material: HardwareMaterial | None,
    name: str,
    spec: str | None,
    unit: str | None,
    quantity: Decimal,
    lot: HardwareReceiptItem | None = None,
    operator: str | None = None,
    dept_name: str | None = None,
    ref_table: str | None = None,
    ref_id: UUID | None = None,
    remark: str | None = None,
) -> HardwareMovement:
    mv = HardwareMovement(
        movement_no=await generate_doc_no(db, HardwareMovement, "WJK-MV"),
        direction=direction,
        business_type=business_type,
        material_id=material.id if material else None,
        material_name=name,
        spec=spec,
        unit=unit,
        lot_id=lot.id if lot else None,
        lot_no=lot.lot_no if lot else None,
        quantity=quantity,
        occurred_at=_now(),
        operator=operator,
        dept_name=dept_name,
        ref_table=ref_table,
        ref_id=ref_id,
        remark=remark,
    )
    db.add(mv)
    return mv


# ── 入库单 ──


async def create_receipt(
    db: AsyncSession, payload: ReceiptCreate, *, user: User | None = None
) -> HardwareReceipt:
    """入库草稿：OCR/manual 共用；只建 draft，不动库存（AI 永不自动动账红线）。"""
    # 2026-11-20 拍板：Web Excel 解析通道（source=excel）未匹配行不可建单——
    # 须人工匹配（或删行）后再提交。机器人通道同 source 已只回传匹配行
    # （清单外剔除）；ocr 链 2026-12-28 起同口径（解析段剔除清单外行，草稿
    # 行必挂主数据）；erp_import/manual 不受此守卫约束（依赖 accept 门兜底）。
    if payload.source == "excel":
        bad = [it.name for it in payload.items if not it.material_id]
        if bad:
            raise HardwareError(
                f"存在未匹配行，不可建单：{('、'.join(bad[:5]))}"
                f"{'等' if len(bad) > 5 else ''}"
                "（请人工匹配物料或删除该行后再提交）",
                status_code=422,
            )
    arrived = payload.arrived_at or _now()
    receipt = HardwareReceipt(
        receipt_no=await generate_doc_no(db, HardwareReceipt, "WJK-RK"),
        source=payload.source,
        erp_doc_no=payload.erp_doc_no,
        supplier_name=payload.supplier_name,
        delivery_note_no=payload.delivery_note_no,
        arrived_at=arrived,
        target_dept=payload.target_dept,
        mode=payload.mode,
        status="draft",
        attachments=payload.attachments,
        remark=payload.remark,
        ocr_result=payload.ocr_result or payload.excel_result,  # 解析留痕（截图已退役→Excel；纯手动=None）
        created_by=user.id if user else None,
    )
    db.add(receipt)
    await db.flush()  # 拿 receipt.id

    for item in payload.items:
        material = None
        if item.material_id:
            material = await db.get(HardwareMaterial, UUID(item.material_id))
            if material is None:
                raise HardwareError(f"物料不存在: {item.material_id}", status_code=404)
        db.add(
            HardwareReceiptItem(
                receipt_id=receipt.id,
                material_id=material.id if material else None,
                name=item.name,
                spec=item.spec or (material.spec if material else None),
                unit=item.unit or (material.unit if material else None),
                quantity=item.quantity,
                location_id=UUID(item.location_id) if item.location_id else None,
                expiry_date=item.expiry_date,
                match_confidence=item.match_confidence,
                match_score=item.match_score,
                unit_price=item.unit_price,
                arrived_at=arrived,
            )
        )
    await db.flush()
    return receipt


async def _load_receipt(db: AsyncSession, receipt_id: UUID) -> HardwareReceipt:
    receipt = await db.get(HardwareReceipt, receipt_id)
    if receipt is None:
        raise HardwareError("入库单不存在", status_code=404)
    return receipt


async def get_receipt(db: AsyncSession, receipt_id: UUID) -> HardwareReceipt:
    return await _load_receipt(db, receipt_id)


async def list_receipts(
    db: AsyncSession,
    *,
    status: str | None = None,
    source: str | None = None,
    keyword: str | None = None,
    page: int = 1,
    page_size: int = 20,
) -> tuple[list[HardwareReceipt], int]:
    stmt = select(HardwareReceipt).where(HardwareReceipt.is_deleted.is_(False))
    if status:
        stmt = stmt.where(HardwareReceipt.status == status)
    if source:
        stmt = stmt.where(HardwareReceipt.source == source)
    if keyword:
        kw = f"%{keyword.strip()}%"
        stmt = stmt.where(
            HardwareReceipt.receipt_no.ilike(kw)
            | func.coalesce(HardwareReceipt.supplier_name, "").ilike(kw)
            | func.coalesce(HardwareReceipt.delivery_note_no, "").ilike(kw)
        )
    total = await db.scalar(select(func.count()).select_from(stmt.subquery()))
    items = (
        await db.execute(
            stmt.order_by(HardwareReceipt.created_at.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
    ).scalars().all()
    return list(items), int(total or 0)


async def list_receipt_items(
    db: AsyncSession, receipt_id: UUID
) -> list[HardwareReceiptItem]:
    return list(
        (
            await db.execute(
                select(HardwareReceiptItem)
                .where(
                    HardwareReceiptItem.receipt_id == receipt_id,
                    HardwareReceiptItem.is_deleted.is_(False),
                )
                .order_by(HardwareReceiptItem.created_at.asc())
            )
        ).scalars().all()
    )


async def accept_receipt(
    db: AsyncSession,
    receipt_id: UUID,
    *,
    inspected_by_warehouse: str,
    inspected_by_dept: str | None = None,
    inspect_checklist: dict[str, Any] | None = None,
    items: list[ReceiptItemIn] | None = None,
    user: User | None = None,
    allow_unmatched: bool = False,
) -> HardwareReceipt:
    """draft → accepted：库存唯一增点。

    确认口径（2026-11-20 起）：仅仓管员一屏审核确认即可入账，使用部门
    经办人双签取消（``inspected_by_dept`` 仅作可选留痕，缺省 None）。

    行级判定（两类边界=物资清单）：挂 stocked 物料的行生成批次
    （remaining=quantity）+ inbound 流水；无主数据/direct 物料行出入双流水
    净零直发 target_dept。mode=stocked 的单出现无主数据行时默认阻断
    （allow_unmatched=False），人工逐行指定或改 direct 单。
    行级人工修正（低置信标黄改后）以 items 覆盖草稿原行。

    M8 红线：erp_import 单已与 OCR 单双向 verified（对账载体）→ 禁止再
    入账（防双计——库存已由 OCR 单批次承载）。
    """
    receipt = await _load_receipt(db, receipt_id)
    if receipt.status != "draft":
        raise HardwareError(f"入库单状态 {receipt.status} 不可确认（仅 draft 可确认入账）")
    # direct 单确认前必须已指定直发车间（草稿阶段允许空——OCR 识别不到
    # 部门线索是常态；校验放确认门而非建单：schema 层强制会让真机拍照
    # 建草稿直接失败，2026-11-06 四张真实送货单冒烟实测）
    if receipt.mode == "direct" and not (receipt.target_dept or "").strip():
        raise HardwareError("direct 车间单独需求类确认入账前须指定直发车间 target_dept")
    if receipt.source == "erp_import" and receipt.reconcile_status == "verified":
        raise HardwareError(
            f"ERP 单 {receipt.receipt_no} 已与 OCR 单对账核对通过（verified），"
            "库存由 OCR 单承载，不可重复入账（防双计）"
        )

    # 人工修正：删除草稿行重建
    if items is not None:
        for old in await list_receipt_items(db, receipt_id):
            await db.delete(old)
        await db.flush()
        for item in items:
            material = None
            if item.material_id:
                material = await db.get(HardwareMaterial, UUID(item.material_id))
            db.add(
                HardwareReceiptItem(
                    receipt_id=receipt.id,
                    material_id=material.id if material else None,
                    name=item.name,
                    spec=item.spec or (material.spec if material else None),
                    unit=item.unit or (material.unit if material else None),
                    quantity=item.quantity,
                    location_id=UUID(item.location_id) if item.location_id else None,
                    expiry_date=item.expiry_date,
                    match_confidence=item.match_confidence or "manual",
                    match_score=item.match_score,
                    unit_price=item.unit_price,
                    arrived_at=receipt.arrived_at,
                )
            )
        await db.flush()

    rows = await list_receipt_items(db, receipt_id)
    if not rows:
        raise HardwareError("入库单无明细行")

    operator = user.display_name if user and hasattr(user, "display_name") else inspected_by_warehouse

    for row in rows:
        material = await db.get(HardwareMaterial, row.material_id) if row.material_id else None
        # 行级判定（两类边界=物资清单本身）：行挂 stocked 物料=批次占库存；
        # 无主数据/挂 direct 物料=出入双流水净零直发 target_dept。
        is_stocked_row = material is not None and material.managed_class == "stocked"
        if is_stocked_row:
            row.remaining_quantity = row.quantity
            row.lot_no = build_lot_no(row.id)
            await _write_movement(
                db,
                direction="inbound",
                business_type="receipt",
                material=material,
                name=row.name,
                spec=row.spec,
                unit=row.unit,
                quantity=row.quantity,
                lot=row,
                operator=operator,
                dept_name=None,
                ref_table="hardware_receipts",
                ref_id=receipt.id,
            )
            # 最近入库单价回写主数据
            if row.unit_price is not None:
                material.unit_price = row.unit_price
        else:
            if material is None and receipt.mode == "stocked" and not allow_unmatched:
                raise HardwareError(
                    f"共用类行必须匹配主数据：{row.name}（请人工指定物料，或整单按车间单独需求登记）"
                )
            # direct：出入双流水净零，直发 target_dept，不占库存
            dept = receipt.target_dept
            await _write_movement(
                db,
                direction="inbound",
                business_type="pass_in",
                material=material,
                name=row.name,
                spec=row.spec,
                unit=row.unit,
                quantity=row.quantity,
                operator=operator,
                dept_name=dept,
                ref_table="hardware_receipts",
                ref_id=receipt.id,
            )
            await _write_movement(
                db,
                direction="outbound",
                business_type="pass_out",
                material=material,
                name=row.name,
                spec=row.spec,
                unit=row.unit,
                quantity=row.quantity,
                operator=operator,
                dept_name=dept,
                ref_table="hardware_receipts",
                ref_id=receipt.id,
            )
            if row.unit_price is not None and material is not None:
                material.unit_price = row.unit_price

    receipt.status = "accepted"
    receipt.inspected_by_warehouse = inspected_by_warehouse
    receipt.inspected_by_dept = inspected_by_dept
    receipt.inspect_checklist = inspect_checklist
    receipt.accepted_at = _now()
    if user:
        receipt.updated_by = user.id
    await db.flush()
    await _fire_direct_pickup(db, receipt, rows)
    # 镜像三值刷新钩子：入账动 on_hand（stocked 匹配行；定时任务批量刷）
    from app.modules.warehouse.hardware.mirror_sync import mark_stock_dirty

    mark_stock_dirty(*(row.material_id for row in rows if row.material_id))
    return receipt


async def _fire_direct_pickup(
    db: AsyncSession, receipt: HardwareReceipt, rows: list[HardwareReceiptItem]
) -> None:
    """direct 行确认入账 → 推办事员领取卡（失败不影响主业务，设计 §9.5）。"""
    direct_rows = [r for r in rows if not r.lot_no]  # 未生成批次=direct 行
    if not direct_rows or not receipt.target_dept:
        return
    try:
        from app.modules.warehouse.push_center.events import fire_push_event

        await fire_push_event(
            db,
            "hardware_direct_pickup",
            {
                "dept": receipt.target_dept,
                "supplier": receipt.supplier_name,
                "receipt_no": receipt.receipt_no,
                "rows": [
                    {"name": r.name, "spec": r.spec, "quantity": float(r.quantity), "unit": r.unit}
                    for r in direct_rows
                ],
            },
        )
    except Exception:  # noqa: BLE001
        logger.exception("direct 领取卡推送失败（不影响入账主流程）")


async def reject_receipt(
    db: AsyncSession,
    receipt_id: UUID,
    *,
    reason: str,
    user: User | None = None,
) -> HardwareReceipt:
    """draft → rejected：拒收退供应商（留证+通知采购走 push，不动库存）。"""
    receipt = await _load_receipt(db, receipt_id)
    if receipt.status != "draft":
        raise HardwareError(f"入库单状态 {receipt.status} 不可拒收（仅 draft 可拒收）")
    receipt.status = "rejected"
    receipt.rejected_reason = reason
    if user:
        receipt.updated_by = user.id
    await db.flush()
    return receipt


# ── 领用申请（M3 状态机；M1 先落核心供单测）──


async def create_requisition(
    db: AsyncSession, payload: RequisitionCreate, *, user: User | None = None
) -> HardwareRequisition:
    # open_id 缺省取登录用户 identity 三绑（前端发起的紧急单由此可收催办/
    # 闭环/驳回通知，spec 2026-11-19；对话/审批路径各自显式传入）
    applicant_open_id = payload.applicant_open_id
    if not applicant_open_id and user is not None:
        applicant_open_id = getattr(user, "feishu_open_id", None)
    req = HardwareRequisition(
        req_no=await generate_doc_no(db, HardwareRequisition, "WJK-LY"),
        dept_name=payload.dept_name,
        applicant=payload.applicant,
        applicant_open_id=applicant_open_id,
        applicant_user_id=user.id if user else None,
        approver_user_id=payload.approver_user_id,
        approver_name=payload.approver_name,
        purpose=payload.purpose,
        req_type=payload.req_type,
        urgent_reason=payload.urgent_reason,
        status="draft",
        remark=payload.remark,
        created_by=user.id if user else None,
    )
    db.add(req)
    await db.flush()
    for item in payload.items:
        material = await db.get(HardwareMaterial, UUID(item.material_id))
        if material is None:
            raise HardwareError(f"物料不存在: {item.material_id}", status_code=404)
        if material.managed_class != "stocked":
            raise HardwareError(
                f"{material.name} 是车间单独需求类（不占库存），无需领料审批，到货直接领取"
            )
        db.add(
            HardwareRequisitionItem(
                requisition_id=req.id,
                material_id=material.id,
                need_qty=item.need_qty,
            )
        )
    await db.flush()
    return req


async def _load_requisition(
    db: AsyncSession, requisition_id: UUID
) -> HardwareRequisition:
    req = await db.get(HardwareRequisition, requisition_id)
    if req is None:
        raise HardwareError("领用申请不存在", status_code=404)
    return req


async def get_requisition(
    db: AsyncSession, requisition_id: UUID
) -> HardwareRequisition:
    return await _load_requisition(db, requisition_id)


async def list_requisitions(
    db: AsyncSession,
    *,
    status: str | None = None,
    dept_name: str | None = None,
    req_type: str | None = None,
    keyword: str | None = None,
    page: int = 1,
    page_size: int = 20,
) -> tuple[list[HardwareRequisition], int]:
    stmt = select(HardwareRequisition).where(HardwareRequisition.is_deleted.is_(False))
    if status:
        stmt = stmt.where(HardwareRequisition.status == status)
    if dept_name:
        stmt = stmt.where(HardwareRequisition.dept_name == dept_name)
    if req_type:
        stmt = stmt.where(HardwareRequisition.req_type == req_type)
    if keyword:
        kw = f"%{keyword.strip()}%"
        stmt = stmt.where(
            HardwareRequisition.req_no.ilike(kw)
            | HardwareRequisition.applicant.ilike(kw)
        )
    total = await db.scalar(select(func.count()).select_from(stmt.subquery()))
    items = (
        await db.execute(
            stmt.order_by(HardwareRequisition.created_at.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
    ).scalars().all()
    return list(items), int(total or 0)


async def list_requisition_items(
    db: AsyncSession, requisition_id: UUID
) -> list[HardwareRequisitionItem]:
    return list(
        (
            await db.execute(
                select(HardwareRequisitionItem)
                .where(
                    HardwareRequisitionItem.requisition_id == requisition_id,
                    HardwareRequisitionItem.is_deleted.is_(False),
                )
                .order_by(HardwareRequisitionItem.created_at.asc())
            )
        ).scalars().all()
    )


async def find_material_by_name_spec(
    db: AsyncSession, name: str, spec: str
) -> HardwareMaterial | None:
    """名称+规格（平台唯一键）精确查找在册物资（对话入口用；未命中 None）。"""
    stmt = select(HardwareMaterial).where(
        HardwareMaterial.is_deleted.is_(False),
        HardwareMaterial.active.is_(True),
        HardwareMaterial.name == name,
    )
    if spec:
        stmt = stmt.where(HardwareMaterial.spec == spec)
    return (await db.execute(stmt.limit(1))).scalars().first()


async def available_of_material(db: AsyncSession, material_id: UUID) -> Decimal:
    on_hand = await db.scalar(
        select(func.coalesce(
            select(func.sum(HardwareReceiptItem.remaining_quantity))
            .select_from(HardwareReceiptItem)
            .join(HardwareReceipt, HardwareReceipt.id == HardwareReceiptItem.receipt_id)
            .where(
                HardwareReceiptItem.material_id == material_id,
                HardwareReceipt.status == "accepted",
                HardwareReceipt.is_deleted.is_(False),
                HardwareReceiptItem.is_deleted.is_(False),
            )
            .scalar_subquery(),
            ZERO,
        ))
    )
    reserved_sq = _reserved_subquery()
    reserved = await db.scalar(
        select(func.coalesce(reserved_sq.c.reserved, ZERO))
        .select_from(reserved_sq)
        .where(reserved_sq.c.material_id == material_id)
    )
    return (on_hand or ZERO) - (reserved or ZERO)


async def submit_requisition(
    db: AsyncSession, requisition_id: UUID, *, user: User | None = None
) -> HardwareRequisition:
    """draft → pending：提交即预扣（available 校验，防超卖）。"""
    req = await _load_requisition(db, requisition_id)
    if req.status != "draft":
        raise HardwareError(f"申请状态 {req.status} 不可提交（仅 draft 可提交）")
    items = await list_requisition_items(db, requisition_id)
    if not items:
        raise HardwareError("申请无明细行")
    # 逐物料校验可用量（同单同物料合并校验）
    need_by_material: dict[UUID, Decimal] = {}
    for item in items:
        need_by_material[item.material_id] = (
            need_by_material.get(item.material_id, ZERO) + item.need_qty
        )
    for material_id, need in need_by_material.items():
        available = await available_of_material(db, material_id)
        if available < need:
            material = await db.get(HardwareMaterial, material_id)
            name = material.name if material else str(material_id)
            raise HardwareError(
                f"{name} 可用量不足：可用 {fmt_qty(available)}，需求 {fmt_qty(need)}"
            )
    req.status = "pending"
    req.submitted_at = _now()
    # 月度核对快照：当月已领 vs 月需求（领用标准数据支撑，设计 §2.4）
    req.monthly_check = await build_monthly_check(db, req.dept_name, need_by_material)
    if user:
        req.updated_by = user.id
    await db.flush()
    # 镜像三值刷新钩子：提交即预扣，reserved 上行
    from app.modules.warehouse.hardware.mirror_sync import mark_stock_dirty

    mark_stock_dirty(*need_by_material.keys())
    return req


async def build_monthly_check(
    db: AsyncSession, dept_name: str, need_by_material: dict[UUID, Decimal]
) -> dict[str, Any]:
    """该部门当月已领量 vs 月需求快照（仓管员核对领用标准支撑）。"""
    month_start = _now().replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    rows: dict[str, Any] = {"dept": dept_name, "month": month_start.strftime("%Y-%m"), "items": []}
    for material_id in need_by_material:
        material = await db.get(HardwareMaterial, material_id)
        if material is None:
            continue
        issued = await db.scalar(
            select(func.coalesce(func.sum(HardwareMovement.quantity), ZERO)).where(
                HardwareMovement.material_id == material_id,
                HardwareMovement.direction == "outbound",
                HardwareMovement.business_type.in_(("req_issue", "urgent_issue")),
                HardwareMovement.dept_name == dept_name,
                HardwareMovement.occurred_at >= month_start,
            )
        )
        demand = None
        if material.monthly_demands:
            demand = material.monthly_demands.get(
                _match_demand_dept(material.monthly_demands, dept_name)
            )
        rows["items"].append(
            {
                "material": material.name,
                "month_issued": float(issued or ZERO),
                "monthly_demand": float(demand) if demand is not None else None,
            }
        )
    return rows


def _match_demand_dept(demands: dict[str, Any], dept_name: str) -> str:
    """部门名→月需求键（完全匹配优先，包含匹配兜底）。"""
    if dept_name in demands:
        return dept_name
    for key in demands:
        if key and (key in dept_name or dept_name in key):
            return key
    return dept_name


async def approve_requisition(
    db: AsyncSession,
    requisition_id: UUID,
    *,
    approver: str,
    note: str | None = None,
    user: User | None = None,
) -> HardwareRequisition:
    """pending → approved（预扣保持；超额在审批环节提示需生产总监，manual 通道落备注）。

    紧急单先发后批（2026-11-20 拍板）：issued 的 urgent 单（仓管已在审批前
    发料）收到审批通过只落审批结果，status 保持 issued 不回退状态机——审批
    单据本身即闭环手续。
    """
    req = await _load_requisition(db, requisition_id)
    if req.status == "issued" and req.req_type == "urgent":
        req.approval_status = "approved"
        req.approved_by = approver
        req.approved_at = _now()
        if note:
            req.approval_note = note
        if user:
            req.updated_by = user.id
        await db.flush()
        return req
    if req.status != "pending":
        raise HardwareError(f"申请状态 {req.status} 不可审批（仅 pending 可审批）")
    req.status = "approved"
    req.approval_status = "approved"
    req.approved_by = approver
    req.approved_at = _now()
    if note:
        req.approval_note = note
    if user:
        req.updated_by = user.id
    await db.flush()
    return req


async def reject_requisition(
    db: AsyncSession,
    requisition_id: UUID,
    *,
    approver: str,
    reason: str,
    user: User | None = None,
) -> HardwareRequisition:
    """pending → rejected：释放预扣（reserved 状态派生，随状态变更自动释放）。"""
    req = await _load_requisition(db, requisition_id)
    if req.status != "pending":
        raise HardwareError(f"申请状态 {req.status} 不可驳回（仅 pending 可驳回）")
    req.status = "rejected"
    req.approval_status = "rejected"
    req.approved_by = approver
    req.approved_at = _now()
    req.rejected_reason = reason
    if user:
        req.updated_by = user.id
    await db.flush()
    # 镜像三值刷新钩子：驳回释放预扣，reserved 下行
    await _mark_requisition_stock_dirty(db, req)
    return req


async def cancel_requisition(
    db: AsyncSession, requisition_id: UUID, *, user: User | None = None
) -> HardwareRequisition:
    """draft/pending → cancelled：pending 取消即释放预扣。"""
    req = await _load_requisition(db, requisition_id)
    if req.status not in ("draft", "pending"):
        raise HardwareError(f"申请状态 {req.status} 不可取消")
    req.status = "cancelled"
    if user:
        req.updated_by = user.id
    await db.flush()
    # 镜像三值刷新钩子：pending 取消释放预扣（draft 未预扣，登记无害）
    await _mark_requisition_stock_dirty(db, req)
    return req


async def _mark_requisition_stock_dirty(
    db: AsyncSession, req: HardwareRequisition
) -> None:
    """领料单状态迁移后的镜像三值刷新登记（按单明细物料批）。"""
    from app.modules.warehouse.hardware.mirror_sync import mark_stock_dirty

    items = (
        await db.execute(
            select(HardwareRequisitionItem.material_id).where(
                HardwareRequisitionItem.requisition_id == req.id,
                HardwareRequisitionItem.is_deleted.is_(False),
            )
        )
    ).scalars().all()
    mark_stock_dirty(*items)


async def issue_requisition(
    db: AsyncSession,
    requisition_id: UUID,
    *,
    issued_by: str,
    received_by: str,
    items: list[dict[str, Any]] | None = None,
    user: User | None = None,
) -> HardwareRequisition:
    """发料实扣：库存唯一减点。

    - normal/excess：approved → issued；urgent：pending 也可直接发（先发后批，
      审批单据本身即闭环手续，2026-11-20 拍板）
    - 每行 issued_qty（缺省=need_qty）按 FIFO 扣批次 remaining，逐批写流水
    - 领用人点收 received_by=系统签收
    """
    req = await _load_requisition(db, requisition_id)
    if req.status not in ("approved", "pending"):
        raise HardwareError(f"申请状态 {req.status} 不可发料")
    if req.status == "pending" and req.req_type != "urgent":
        raise HardwareError("非紧急申请须审批通过后才能发料")

    issued_map: dict[UUID, Decimal] = {}
    if items:
        for it in items:
            issued_map[UUID(str(it.get("item_id")))] = Decimal(str(it.get("issued_qty")))

    rows = await list_requisition_items(db, requisition_id)
    if not rows:
        raise HardwareError("申请无明细行")
    operator = user.display_name if user and hasattr(user, "display_name") else issued_by
    now = _now()

    for row in rows:
        material = await db.get(HardwareMaterial, row.material_id)
        if material is None:
            raise HardwareError("领料行物料不存在", status_code=404)
        qty = issued_map.get(row.id, row.need_qty)
        if qty <= ZERO:
            raise HardwareError("实发量必须大于 0")
        if qty > row.need_qty:
            # 实发量「可改」是让仓管少发；多发等于绕过审批、吃掉未预扣的额度
            # （2026-12-28：前后端此前都只校验 >0，审批 5 个可实发 50 个）
            raise HardwareError(
                f"{material.name} 实发 {fmt_qty(qty)} 超过申请量 {fmt_qty(row.need_qty)}"
                f"（实发量只能小于等于申请量，超出请重新申领）"
            )
        lots = await get_fifo_lots(db, row.material_id)
        allocs = _consume_fifo(lots, qty)
        row.issued_qty = qty
        row.fifo_lot_allocations = [
            {
                "lot_id": str(lot.id),
                "lot_no": lot.lot_no,
                "location_id": str(lot.location_id) if lot.location_id else None,
                "qty": float(take),
            }
            for lot, take in allocs
        ]
        for lot, take in allocs:
            await _write_movement(
                db,
                direction="outbound",
                business_type="urgent_issue" if req.req_type == "urgent" else "req_issue",
                material=material,
                name=material.name,
                spec=material.spec,
                unit=material.unit,
                quantity=take,
                lot=lot,
                operator=operator,
                dept_name=req.dept_name,
                ref_table="hardware_requisitions",
                ref_id=req.id,
            )

    req.status = "issued"
    req.issued_by = issued_by
    req.issued_at = now
    req.received_by = received_by
    if user:
        req.updated_by = user.id
    await db.flush()
    # 镜像三值刷新钩子：发料实扣（on_hand 下行 + 预扣释放）
    from app.modules.warehouse.hardware.mirror_sync import mark_stock_dirty

    mark_stock_dirty(*(row.material_id for row in rows))
    return req


# ── movements 查询与 ERP 标记 ──


async def list_movements(
    db: AsyncSession,
    *,
    direction: str | None = None,
    business_type: str | None = None,
    keyword: str | None = None,
    dept_name: str | None = None,
    erp_status: str | None = None,
    occurred_from: datetime | None = None,
    occurred_to: datetime | None = None,
    page: int = 1,
    page_size: int = 20,
) -> tuple[list[HardwareMovement], int]:
    stmt = select(HardwareMovement).where(HardwareMovement.is_deleted.is_(False))
    if direction:
        stmt = stmt.where(HardwareMovement.direction == direction)
    if business_type:
        stmt = stmt.where(HardwareMovement.business_type == business_type)
    if dept_name:
        stmt = stmt.where(HardwareMovement.dept_name == dept_name)
    if erp_status:
        stmt = stmt.where(HardwareMovement.erp_status == erp_status)
    if occurred_from:
        stmt = stmt.where(HardwareMovement.occurred_at >= occurred_from)
    if occurred_to:
        stmt = stmt.where(HardwareMovement.occurred_at <= occurred_to)
    if keyword:
        kw = f"%{keyword.strip()}%"
        stmt = stmt.where(
            HardwareMovement.movement_no.ilike(kw)
            | HardwareMovement.material_name.ilike(kw)
            | func.coalesce(HardwareMovement.lot_no, "").ilike(kw)
        )
    total = await db.scalar(select(func.count()).select_from(stmt.subquery()))
    items = (
        await db.execute(
            stmt.order_by(HardwareMovement.occurred_at.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
    ).scalars().all()
    return list(items), int(total or 0)


async def mark_movements_entered(
    db: AsyncSession,
    movement_ids: list[UUID],
    *,
    erp_operator: str | None = None,
    user: User | None = None,
) -> int:
    """ERP 已录标记（一期人工通道，月度对账列出未录清单）。"""
    count = 0
    now = _now()
    for mid in movement_ids:
        mv = await db.get(HardwareMovement, mid)
        if mv is None:
            continue
        if mv.erp_status != "entered":
            mv.erp_status = "entered"
            mv.erp_entered_at = now
            mv.erp_operator = erp_operator or (
                user.display_name if user and hasattr(user, "display_name") else None
            )
            count += 1
    await db.flush()
    return count


#: 台账导出行数上限（防全量导出拖垮；超限由调用方提示）
MOVEMENT_EXPORT_LIMIT = 5000

_BIZ_LABEL = {
    "receipt": "入库", "pass_in": "直发入", "pass_out": "直发出",
    "req_issue": "领料出库", "urgent_issue": "紧急发料", "return_in": "退库",
    "stocktake_adj": "盘点调整", "scrap": "报废",
}
_DIRECTION_LABEL = {"inbound": "入", "outbound": "出", "adjust": "调"}


async def export_movements_excel(
    db: AsyncSession,
    *,
    direction: str | None = None,
    business_type: str | None = None,
    keyword: str | None = None,
    dept_name: str | None = None,
    erp_status: str | None = None,
    occurred_from: datetime | None = None,
    occurred_to: datetime | None = None,
    limit: int = MOVEMENT_EXPORT_LIMIT,
) -> tuple[bytes, int, bool]:
    """全量流水台账导出 Excel（列=台账口径；返回 (xlsx, 行数, 是否截断)）。"""
    from io import BytesIO

    from openpyxl import Workbook

    # 复用 list_movements 过滤语义，一页取满 limit
    items, total = await list_movements(
        db,
        direction=direction, business_type=business_type, keyword=keyword,
        dept_name=dept_name, erp_status=erp_status,
        occurred_from=occurred_from, occurred_to=occurred_to,
        page=1, page_size=limit,
    )
    truncated = total > limit

    # 物料编码批量查（无 relationship；direct 未匹配行无编码）
    material_ids = {mv.material_id for mv in items if mv.material_id}
    code_by_id: dict[Any, str | None] = {}
    if material_ids:
        rows = (
            await db.execute(
                select(HardwareMaterial.id, HardwareMaterial.code).where(
                    HardwareMaterial.id.in_(material_ids)
                )
            )
        ).all()
        code_by_id = {mid: code for mid, code in rows}

    wb = Workbook()
    ws = wb.active
    ws.title = "流水台账"
    ws.append([
        "流水号", "时间", "方向", "业务类型", "物料编码", "物资名称",
        "规格型号", "单位", "批次", "数量", "经办人", "部门",
        "ERP状态", "来源单据", "备注",
    ])
    for mv in items:
        ws.append([
            mv.movement_no,
            mv.occurred_at.strftime("%Y-%m-%d %H:%M") if mv.occurred_at else "",
            _DIRECTION_LABEL.get(mv.direction, mv.direction),
            _BIZ_LABEL.get(mv.business_type, mv.business_type),
            code_by_id.get(mv.material_id) or "",
            mv.material_name,
            mv.spec or "",
            mv.unit or "",
            mv.lot_no or "",
            float(mv.quantity),
            mv.operator or "",
            mv.dept_name or "",
            "已录" if mv.erp_status == "entered" else "未录",
            mv.ref_table or "",
            mv.remark or "",
        ])
    buffer = BytesIO()
    wb.save(buffer)
    return buffer.getvalue(), len(items), truncated


# ── 物料主数据维护 ──


def _clean_opt_text(value: Any) -> str | None:
    """可空文本字段归一：去首尾空白，空串转 None（防唯一索引/脏空串）。"""
    if value is None:
        return None
    text = str(value).strip()
    return text or None


async def _ensure_material_unique(
    db: AsyncSession,
    *,
    code: str | None,
    name: str,
    spec: str | None,
    exclude_id: UUID | None = None,
) -> None:
    """校验编码与（名称+规格）在未删除物料中的唯一性。"""
    if code:
        code_stmt = (
            select(func.count())
            .select_from(HardwareMaterial)
            .where(
                HardwareMaterial.code == code,
                HardwareMaterial.is_deleted.is_(False),
            )
        )
        if exclude_id is not None:
            code_stmt = code_stmt.where(HardwareMaterial.id != exclude_id)
        if await db.scalar(code_stmt):
            raise HardwareError(f"物料编码已存在: {code}", status_code=409)

    spec_cond = (
        HardwareMaterial.spec == spec
        if spec is not None
        else HardwareMaterial.spec.is_(None)
    )
    ns_stmt = (
        select(func.count())
        .select_from(HardwareMaterial)
        .where(
            HardwareMaterial.name == name,
            spec_cond,
            HardwareMaterial.is_deleted.is_(False),
        )
    )
    if exclude_id is not None:
        ns_stmt = ns_stmt.where(HardwareMaterial.id != exclude_id)
    if await db.scalar(ns_stmt):
        label = f"{name}（{spec}）" if spec else name
        raise HardwareError(f"相同名称和规格的物料已存在: {label}", status_code=409)


async def create_material_manual(
    db: AsyncSession, payload: Any, *, user: User | None = None
) -> HardwareMaterial:
    """主数据手工新增（管理端）。校验编码与名称+规格唯一性，并实时同步飞书镜像。"""
    name = str(payload.name).strip()
    unit = str(payload.unit).strip()
    category = str(payload.category).strip()
    if not name or not unit or not category:
        raise HardwareError("物资名称、计量单位和类别不能为空", status_code=422)
    code = _clean_opt_text(payload.code)
    spec = _clean_opt_text(payload.spec)
    location_no = _clean_opt_text(payload.location_no)
    await _ensure_material_unique(db, code=code, name=name, spec=spec)

    material = HardwareMaterial(
        code=code,
        name=name,
        spec=spec,
        unit=unit,
        category=category,
        location_no=location_no,
        managed_class=payload.managed_class,
        direct_dept=_clean_opt_text(payload.direct_dept),
        inspect_class=_clean_opt_text(payload.inspect_class),
        safety_stock=payload.safety_stock,
        max_stock=payload.max_stock,
        monthly_demands=payload.monthly_demands,
        lead_time_days=payload.lead_time_days,
        secondary_holder=_clean_opt_text(payload.secondary_holder),
        no_expiry=payload.no_expiry,
        remark=_clean_opt_text(payload.remark),
        created_by=user.id if user else None,
    )
    db.add(material)
    await db.flush()
    # 镜像同步钩子（事务提交后实时同步到飞书多维表）
    from app.modules.warehouse.hardware.mirror_sync import hook_material_upserted

    hook_material_upserted(db, material.id)
    return material


_NULLABLE_TEXT_MATERIAL_FIELDS = frozenset({
    "spec", "location_no", "code", "direct_dept", "inspect_class",
    "secondary_holder", "remark",
})
_REQUIRED_TEXT_MATERIAL_FIELDS = frozenset({"name", "unit", "category"})
_OTHER_MATERIAL_FIELDS = (
    "managed_class", "safety_stock", "max_stock", "monthly_demands",
    "lead_time_days", "no_expiry", "active",
)


async def update_material(
    db: AsyncSession, material_id: UUID, payload: Any, *, user: User | None = None
) -> HardwareMaterial:
    """主数据编辑：支持显式清空可空字段（编码/位号/规格等），并实时同步飞书镜像。"""
    material = await db.get(HardwareMaterial, material_id)
    if material is None or material.is_deleted:
        raise HardwareError("物料不存在", status_code=404)

    fields_set: set[str] | None = getattr(payload, "model_fields_set", None)
    all_fields = (
        tuple(_REQUIRED_TEXT_MATERIAL_FIELDS)
        + tuple(_NULLABLE_TEXT_MATERIAL_FIELDS)
        + _OTHER_MATERIAL_FIELDS
    )

    for field in all_fields:
        if fields_set is not None:
            if field not in fields_set:
                continue
            raw = getattr(payload, field, None)
        else:
            raw = getattr(payload, field, None)
            if raw is None:
                continue

        if field in _REQUIRED_TEXT_MATERIAL_FIELDS:
            if raw is None or not str(raw).strip():
                raise HardwareError(f"字段 {field} 不能为空", status_code=422)
            setattr(material, field, str(raw).strip())
        elif field in _NULLABLE_TEXT_MATERIAL_FIELDS:
            setattr(material, field, _clean_opt_text(raw))
        elif field in ("managed_class", "safety_stock", "active"):
            if raw is not None:
                setattr(material, field, raw)
        else:
            setattr(material, field, raw)

    await _ensure_material_unique(
        db,
        code=material.code,
        name=material.name,
        spec=material.spec,
        exclude_id=material_id,
    )
    if user:
        material.updated_by = user.id
    await db.flush()
    # UPDATE 后 select re-fetch（SQLAlchemy async 铁律，防止 updated_at 懒加载报错）
    fresh = (
        await db.execute(
            select(HardwareMaterial).where(HardwareMaterial.id == material_id)
        )
    ).scalar_one()
    from app.modules.warehouse.hardware.mirror_sync import hook_material_upserted

    hook_material_upserted(db, fresh.id)
    return fresh


async def delete_material(
    db: AsyncSession, material_id: UUID, *, user: User | None = None
) -> HardwareMaterial:
    """软删除物料（校验在手/预扣均为 0），并实时从飞书多维表镜像移除。"""
    material = await db.get(HardwareMaterial, material_id)
    if material is None or material.is_deleted:
        raise HardwareError("物料不存在", status_code=404)

    on_hand_sq = _on_hand_subquery()
    reserved_sq = _reserved_subquery()
    stock_row = (
        await db.execute(
            select(
                func.coalesce(on_hand_sq.c.on_hand, ZERO),
                func.coalesce(reserved_sq.c.reserved, ZERO),
            )
            .select_from(HardwareMaterial)
            .outerjoin(on_hand_sq, on_hand_sq.c.material_id == HardwareMaterial.id)
            .outerjoin(reserved_sq, reserved_sq.c.material_id == HardwareMaterial.id)
            .where(HardwareMaterial.id == material_id)
        )
    ).one()
    on_hand_qty = stock_row[0] or ZERO
    reserved_qty = stock_row[1] or ZERO
    if on_hand_qty > ZERO or reserved_qty > ZERO:
        raise HardwareError(
            f"该物料仍有在手库存（{fmt_qty(on_hand_qty)}）或预扣量（{fmt_qty(reserved_qty)}），请先清零后再删除",
            status_code=409,
        )

    material.is_deleted = True
    material.active = False
    if user:
        material.updated_by = user.id
    await db.flush()
    fresh = (
        await db.execute(
            select(HardwareMaterial).where(HardwareMaterial.id == material_id)
        )
    ).scalar_one()
    from app.modules.warehouse.hardware.mirror_sync import hook_material_deleted

    hook_material_deleted(db, fresh.id)
    return fresh


# ── 库位 ──


async def list_locations(db: AsyncSession, *, keyword: str | None = None) -> list[HardwareLocation]:
    stmt = select(HardwareLocation).where(
        HardwareLocation.is_deleted.is_(False), HardwareLocation.active.is_(True)
    )
    if keyword:
        kw = f"%{keyword.strip()}%"
        stmt = stmt.where(HardwareLocation.code.ilike(kw) | HardwareLocation.zone.ilike(kw))
    return list((await db.execute(stmt.order_by(HardwareLocation.code))).scalars().all())


async def create_location(
    db: AsyncSession, *, code: str, zone: str, description: str | None, user: User | None = None
) -> HardwareLocation:
    exists = await db.scalar(
        select(func.count()).select_from(HardwareLocation).where(HardwareLocation.code == code)
    )
    if exists:
        raise HardwareError(f"库位编码已存在: {code}")
    loc = HardwareLocation(
        code=code, zone=zone, description=description, created_by=user.id if user else None
    )
    db.add(loc)
    await db.flush()
    return loc


# ── M9 observe→auto 阶段1：direct 类高置信自动入账（默认关，设计 §9.3）──

#: runtime 键（runtime_registry 注册；env 兜底，DB 优先）
AUTO_DIRECT_ENABLED_KEY = "hardware_ocr_auto_direct_enabled"
AUTO_DIRECT_THRESHOLD_KEY = "hardware_ocr_auto_direct_min_confidence"


async def try_auto_accept_direct(
    db: AsyncSession, receipt_id: UUID, *, operator: str | None = None
) -> HardwareReceipt | None:
    """direct 高置信自动入账评估（草稿创建后即时调用；幂等）。

    生效条件（全部满足才自动 accepted）：
    ① 开关开（runtime_configs > env > 默认关）；
    ② 单内全部行为 direct 类（行级判定：无批次载体——material 缺失或
       managed_class=direct；**stocked 行永不自动**红线）；
    ③ 全部行匹配置信度 ≥ 阈值（match_score 0-100 分制 vs 阈值×100；
       score=NULL 视为不满足）；
    ④ 无照片初筛异常标记（photo_screening.flagged 均非 true）；
    ⑤ 状态 draft（accepted 单幂等原样返回 None）。

    满足→accepted（system:auto 自动入账 + auto_accepted + 触发快照落库）；
    任一不满足→返回 None（留人工队列，零副作用）。开关关→首条件短路，
    行为与现状逐字节一致。
    """
    from app.modules.warehouse.ops_config.runtime_store import runtime_store

    receipt = await _load_receipt(db, receipt_id)
    if receipt.status != "draft":
        return None

    enabled_view = runtime_store.get_view(AUTO_DIRECT_ENABLED_KEY)
    enabled = int(enabled_view.value or 0) == 1
    threshold = float(runtime_store.get_value(AUTO_DIRECT_THRESHOLD_KEY) or 0.9)
    threshold_score = Decimal(str(threshold)) * Decimal("100")

    decision_snapshot: dict[str, Any] = {
        "switch_source": enabled_view.source,
        "enabled": enabled,
        "threshold": threshold,
        "screening_flagged": None,
        "row_scores": None,
        "decision": "skipped_switch_off" if not enabled else None,
        "evaluated_at": _now().isoformat(),
        "operator": operator or "system",
    }
    if not enabled:
        return None  # ① 短路：零副作用

    rows = await list_receipt_items(db, receipt_id)
    if not rows:
        decision_snapshot["decision"] = "rejected_no_rows"
        receipt.auto_accept_snapshot = decision_snapshot
        return None

    # ② 全部行 direct 类（stocked 行存在=永不自动）
    stocked_rows: list[str] = []
    for row in rows:
        material = await db.get(HardwareMaterial, row.material_id) if row.material_id else None
        if material is not None and material.managed_class == "stocked":
            stocked_rows.append(row.name)
    if stocked_rows:
        decision_snapshot["decision"] = f"rejected_stocked_rows:{';'.join(stocked_rows[:3])}"
        receipt.auto_accept_snapshot = decision_snapshot
        await db.flush()
        return None

    # ③ 全部行置信 ≥ 阈值
    row_scores: list[dict[str, Any]] = []
    low_rows: list[str] = []
    for row in rows:
        score = row.match_score
        ok = score is not None and score >= threshold_score
        row_scores.append({
            "name": row.name,
            "score": float(score) if score is not None else None,
            "method": row.match_confidence,
            "pass": ok,
        })
        if not ok:
            low_rows.append(row.name)
    decision_snapshot["row_scores"] = row_scores
    if low_rows:
        decision_snapshot["decision"] = f"rejected_low_confidence:{';'.join(low_rows[:3])}"
        receipt.auto_accept_snapshot = decision_snapshot
        await db.flush()
        return None

    # ④ 无照片初筛异常标记
    screening_flagged = any((r.photo_screening or {}).get("flagged") for r in rows)
    decision_snapshot["screening_flagged"] = screening_flagged
    if screening_flagged:
        decision_snapshot["decision"] = "rejected_screening_flagged"
        receipt.auto_accept_snapshot = decision_snapshot
        await db.flush()
        return None

    # 全条件满足：自动 accepted（复用 accept_receipt 主体——direct 双流水净零）
    decision_snapshot["decision"] = "auto_accepted"
    receipt.auto_accept_snapshot = decision_snapshot
    accepted = await accept_receipt(
        db,
        receipt_id,
        inspected_by_warehouse="system:auto",
        inspected_by_dept="system:auto",
        allow_unmatched=True,
    )
    accepted.auto_accepted = True
    accepted.auto_accept_snapshot = decision_snapshot
    await db.flush()
    logger.info(
        "direct 单自动入账: receipt=%s threshold=%s source=%s",
        accepted.receipt_no, threshold, enabled_view.source,
    )
    return accepted
