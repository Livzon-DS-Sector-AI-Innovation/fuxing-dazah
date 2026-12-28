"""五金库 REST 子路由：挂 warehouse api.py 聚合处 → /api/v1/warehouse/hardware/*。

只做入参、依赖注入、调 service、统一响应；权限码 warehouse:hardware:*。
"""

from __future__ import annotations

import logging
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.exceptions import ForbiddenException
from app.core.response import paginated_response, success_response
from app.modules.warehouse.hardware import approval_docs, service
from app.modules.warehouse.hardware import planning as planning_service
from app.modules.warehouse.hardware import scrap as scrap_service
from app.modules.warehouse.hardware import stocktake as stocktake_service
from app.modules.warehouse.hardware.schemas import (
    CodeBackfillStatsResponse,
    EnvLogResponse,
    EnvLogUpsert,
    ImportStatsResponse,
    LocationCreate,
    LocationResponse,
    MaterialCreate,
    MaterialResponse,
    MaterialStockDetailResponse,
    MaterialUpdate,
    MovementErpMark,
    MovementResponse,
    PhotoScreeningBody,
    PlanGenerate,
    PlanItemResponse,
    PlanItemUpdate,
    PlanResponse,
    ReceiptAccept,
    ReceiptCreate,
    ReceiptParseDocument,
    ReceiptParseItem,
    ReceiptParseResponse,
    ReceiptReject,
    ReceiptResponse,
    RequisitionApprove,
    RequisitionCreate,
    RequisitionIssue,
    RequisitionReject,
    RequisitionResponse,
    ReturnAcceptBody,
    ReturnCreate,
    ReturnFromRequisitionCreate,
    ReturnReject,
    ReturnResponse,
    ReturnSign,
    ScrapApprove,
    ScrapCreate,
    ScrapExecute,
    ScrapItemResponse,
    ScrapReject,
    ScrapResponse,
    StockRowResponse,
    StocktakeConfirm,
    StocktakeCreate,
    StocktakeItemFill,
    StocktakeItemResponse,
    StocktakeResponse,
    StocktakeReview,
)
from app.platform.identity.models import User
from app.platform.permission import deps as permission_deps
from app.platform.permission.deps import require_permission, require_user

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/hardware", tags=["warehouse-hardware"])


def _clean(value: str | None) -> str | None:
    text = value.strip() if value else ""
    return text or None


def _material_response(m: Any) -> dict[str, Any]:
    return MaterialResponse.model_validate(m).model_dump(mode="json")


def _movement_response(m: Any) -> dict[str, Any]:
    return MovementResponse.model_validate(m).model_dump(mode="json")


# ── 库存总览 ──


@router.get("/stock", summary="五金库库存总览（available=on_hand−reserved）")
async def list_stock(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=200),
    keyword: str | None = Query(default=None, description="名称/规格/编码关键词"),
    category: str | None = Query(default=None, description="类别"),
    managed_class: str | None = Query(default="stocked", description="stocked/direct/空=全部"),
    low_only: bool = Query(default=False, description="只看安全库存预警"),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_permission("warehouse:hardware:stock:read")),
) -> JSONResponse:
    rows, total = await service.list_stock_rows(
        db,
        keyword=_clean(keyword),
        category=_clean(category),
        managed_class=_clean(managed_class),
        low_only=low_only,
        page=page,
        page_size=page_size,
    )
    data = [
        {
            **StockRowResponse(
                material=MaterialResponse.model_validate(r["material"]),
                on_hand=r["on_hand"],
                reserved=r["reserved"],
                available=r["available"],
                is_low=r["is_low"],
                low_gap=r["low_gap"],
            ).model_dump(mode="json"),
            "category": r["material"].category,
            "name": r["material"].name,
            "spec": r["material"].spec,
            "unit": r["material"].unit,
            "code": r["material"].code,
            "safety_stock": float(r["material"].safety_stock),
        }
        for r in rows
    ]
    return paginated_response(data, page, page_size, total)


@router.get("/stock/summary", summary="库存概览统计（物料数/预警数/在手总量）")
async def stock_summary(
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_permission("warehouse:hardware:stock:read")),
) -> JSONResponse:
    rows, _total = await service.list_stock_rows(
        db, page=1, page_size=1, managed_class=None
    )
    # 全量拉取聚合（492 项规模一次查询可承受）
    all_rows, total = await service.list_stock_rows(
        db, page=1, page_size=5000, managed_class=None
    )
    low = [r for r in all_rows if r["is_low"]]
    stocked = [r for r in all_rows if r["material"].managed_class == "stocked"]
    return success_response(
        {
            "total_materials": total,
            "stocked_materials": len(stocked),
            "low_count": len(low),
            "on_hand_total": float(sum((r["on_hand"] for r in all_rows), start=0)),
            "reserved_total": float(sum((r["reserved"] for r in all_rows), start=0)),
            "low_materials": [
                {
                    "id": str(r["material"].id),
                    "name": r["material"].name,
                    "spec": r["material"].spec,
                    "available": float(r["available"]),
                    "safety_stock": float(r["material"].safety_stock),
                }
                for r in low[:20]
            ],
        }
    )


@router.get("/stock/export", summary="库存明细导出 Excel（全量，含 direct 类）")
async def export_stock(
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_permission("warehouse:hardware:stock:read")),
):
    """全量导出库存明细：一物料一行，列与库存页表格一致。

    不随页面筛选变化（固定 managed_class=None 含 direct 类），供盘点/归档。
    注意：必须注册在 /stock/{material_id} 之前，否则会被路径参数吞掉。
    """
    from datetime import datetime as _dt
    from urllib.parse import quote

    from fastapi.responses import Response

    from app.modules.warehouse.hardware.excel_io import export_stock_excel

    # page_size 取 5000 与 summary 同口径；页面上限 200，导出需单独放大
    rows, _total = await service.list_stock_rows(
        db, managed_class=None, page=1, page_size=5000
    )
    xlsx = export_stock_excel(rows)
    filename = f"五金库库存明细_{_dt.now().strftime('%Y%m%d_%H%M%S')}.xlsx"
    return Response(
        content=xlsx,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}"},
    )


@router.get("/stock/{material_id}", summary="物料库存详情（批次 FIFO 序+近流水）")
async def get_stock_detail(
    material_id: UUID,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_permission("warehouse:hardware:stock:read")),
) -> JSONResponse:
    detail = await service.get_material_stock(db, material_id)
    data = MaterialStockDetailResponse(
        stock=StockRowResponse(
            material=MaterialResponse.model_validate(detail["material"]),
            on_hand=detail["on_hand"],
            reserved=detail["reserved"],
            available=detail["available"],
            is_low=detail["is_low"],
            low_gap=detail["low_gap"],
        ),
        lots=detail["lots"],
        recent_movements=[
            MovementResponse.model_validate(m) for m in detail["recent_movements"]
        ],
    )
    return success_response(data.model_dump(mode="json"))


@router.get("/stock/{material_id}/fifo-suggestion", summary="发料 FIFO 批次建议")
async def fifo_suggestion(
    material_id: UUID,
    qty: str = Query(..., description="需发数量"),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_permission("warehouse:hardware:stock:read")),
) -> JSONResponse:
    from decimal import Decimal, InvalidOperation

    try:
        qty_dec = Decimal(qty)
    except InvalidOperation as exc:
        raise HTTPException(status_code=422, detail="数量格式错误") from exc
    plan = await service.suggest_fifo_allocation(db, material_id, qty_dec)
    return success_response(plan)


# ── 物料主数据 ──


@router.get("/materials", summary="物料主数据分页列表")
async def list_materials(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=200),
    keyword: str | None = Query(default=None),
    category: str | None = Query(default=None),
    managed_class: str | None = Query(default=None),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_permission("warehouse:hardware:stock:read")),
) -> JSONResponse:
    items, total = await service.list_materials(
        db,
        keyword=_clean(keyword),
        category=_clean(category),
        managed_class=_clean(managed_class),
        page=page,
        page_size=page_size,
    )
    return paginated_response(
        [MaterialResponse.model_validate(m).model_dump(mode="json") for m in items],
        page, page_size, total,
    )


@router.post("/materials", status_code=201, summary="新增物料（主数据维护）")
async def create_material(
    payload: MaterialCreate,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_permission("warehouse:hardware:material:manage")),
) -> JSONResponse:
    material = await service.create_material_manual(db, payload, user=user)
    return success_response(
        MaterialResponse.model_validate(material).model_dump(mode="json"), status_code=201
    )


@router.put("/materials/{material_id}", summary="编辑物料")
async def update_material(
    material_id: UUID,
    payload: MaterialUpdate,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_permission("warehouse:hardware:material:manage")),
) -> JSONResponse:
    material = await service.update_material(db, material_id, payload, user=user)
    return success_response(MaterialResponse.model_validate(material).model_dump(mode="json"))


@router.delete("/materials/{material_id}", summary="删除物料（软删除并实时清理飞书镜像）")
async def delete_material(
    material_id: UUID,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_permission("warehouse:hardware:material:manage")),
) -> JSONResponse:
    material = await service.delete_material(db, material_id, user=user)
    return success_response(MaterialResponse.model_validate(material).model_dump(mode="json"))


@router.post(
    "/materials/import",
    status_code=201,
    summary="导入物资清单 xlsx（幂等 upsert，code 留空）",
)
async def import_materials(
    file: UploadFile = File(..., description="五金库物资清单 xlsx"),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_permission("warehouse:hardware:material:manage")),
) -> JSONResponse:
    import tempfile
    from pathlib import Path

    from app.modules.warehouse.hardware.importer import import_materials
    from app.modules.warehouse.hardware.mirror_sync import hook_reconcile_mirror

    suffix = Path(file.filename or "").suffix or ".xlsx"
    with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as tmp:
        tmp.write(await file.read())
        tmp_path = Path(tmp.name)
    try:
        stats = await import_materials(db, tmp_path, user_id=user.id)
    finally:
        tmp_path.unlink(missing_ok=True)
    if stats.get("created") or stats.get("updated"):
        hook_reconcile_mirror(db)
    return success_response(
        ImportStatsResponse(**stats).model_dump(mode="json"), status_code=201
    )


@router.post(
    "/materials/import-codes",
    status_code=201,
    summary="编码表回填（P2 通道：采购部《物料编码表》Excel 到位后执行）",
)
async def import_codes(
    file: UploadFile = File(..., description="采购物料编码表 xlsx"),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_permission("warehouse:hardware:material:manage")),
) -> JSONResponse:
    import tempfile
    from pathlib import Path

    from app.modules.warehouse.hardware.importer import backfill_codes
    from app.modules.warehouse.hardware.mirror_sync import hook_reconcile_mirror

    suffix = Path(file.filename or "").suffix or ".xlsx"
    with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as tmp:
        tmp.write(await file.read())
        tmp_path = Path(tmp.name)
    try:
        stats = await backfill_codes(db, tmp_path, user_id=user.id)
    finally:
        tmp_path.unlink(missing_ok=True)
    if stats.get("backfilled") or stats.get("new_materials"):
        hook_reconcile_mirror(db)
    return success_response(
        CodeBackfillStatsResponse(**stats).model_dump(mode="json"), status_code=201
    )


# ── 库位 ──


@router.get("/locations", summary="五金库库位列表")
async def list_locations(
    keyword: str | None = Query(default=None),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_permission("warehouse:hardware:stock:read")),
) -> JSONResponse:
    locs = await service.list_locations(db, keyword=_clean(keyword))
    return success_response(
        [LocationResponse.model_validate(loc).model_dump(mode="json") for loc in locs]
    )


@router.post("/locations", status_code=201, summary="新增库位")
async def create_location(
    payload: LocationCreate,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_permission("warehouse:hardware:location:manage")),
) -> JSONResponse:
    loc = await service.create_location(
        db, code=payload.code, zone=payload.zone, description=payload.description, user=user
    )
    return success_response(
        LocationResponse.model_validate(loc).model_dump(mode="json"), status_code=201
    )


# ── 入库单（M2 起用；API 契约 M1 一并立好）──


@router.get("/receipts", summary="入库单分页列表")
async def list_receipts(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=200),
    status: str | None = Query(default=None, description="draft/accepted/rejected"),
    source: str | None = Query(default=None, description="ocr/manual/erp_import"),
    keyword: str | None = Query(default=None, description="单号/供应商/送货单号"),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_permission("warehouse:hardware:inbound:read")),
) -> JSONResponse:
    items, total = await service.list_receipts(
        db, status=_clean(status), source=_clean(source), keyword=_clean(keyword),
        page=page, page_size=page_size,
    )
    data = [
        ReceiptResponse.model_validate(
            await _receipt_with_items(db, r)
        ).model_dump(mode="json")
        for r in items
    ]
    return paginated_response(data, page, page_size, total)


async def _receipt_with_items(db: AsyncSession, receipt: Any) -> Any:
    """组装响应（items + 物料名冗余，避免前端二次查询）。"""
    from sqlalchemy import select

    from app.modules.warehouse.hardware.models import HardwareMaterial

    items = await service.list_receipt_items(db, receipt.id)
    material_ids = {i.material_id for i in items if i.material_id}
    materials: dict[UUID, HardwareMaterial] = {}
    if material_ids:
        rows = (
            await db.execute(
                select(HardwareMaterial).where(HardwareMaterial.id.in_(material_ids))
            )
        ).scalars().all()
        materials = {m.id: m for m in rows}
    payload = ReceiptResponse.model_validate(receipt)
    payload.items = [
        {
            "id": str(i.id),
            "material_id": str(i.material_id) if i.material_id else None,
            "material_name": materials[i.material_id].name if i.material_id in materials else None,
            "material_code": materials[i.material_id].code if i.material_id in materials else None,
            "name": i.name,
            "spec": i.spec,
            "unit": i.unit,
            "quantity": i.quantity,
            "location_id": str(i.location_id) if i.location_id else None,
            "lot_no": i.lot_no,
            "expiry_date": i.expiry_date,
            "remaining_quantity": i.remaining_quantity,
            "match_confidence": i.match_confidence,
            "match_score": i.match_score,
            "unit_price": i.unit_price,
        }
        for i in items
    ]
    return payload


# 2026-11-19 改版：入库文件来自 ERP 导出（非人工模板），模板下载端点退役
# （原 GET /receipts/excel-template；前端与机器人指引均已改 ERP 直传口径）。


@router.get("/receipts/{receipt_id}", summary="入库单详情")
async def get_receipt(
    receipt_id: UUID,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_permission("warehouse:hardware:inbound:read")),
) -> JSONResponse:
    receipt = await service.get_receipt(db, receipt_id)
    return success_response(
        ReceiptResponse.model_validate(
            await _receipt_with_items(db, receipt)
        ).model_dump(mode="json")
    )


@router.post(
    "/receipts/excel/parse",
    summary="上传入库 Excel 解析自动填单（纯解析不落库，入库方式②）",
)
async def parse_receipt_excel_endpoint(
    file: UploadFile = File(..., description="入库登记 Excel（模板下载后填写）"),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_permission("warehouse:hardware:inbound:create")),
) -> JSONResponse:
    """Excel → 行解析 → 名称+规格四级匹配 → 结构化结果（不建草稿不动账）。

    前端表单预填 → 人工核对修正 → POST /receipts（source=excel +
    excel_result 留痕回传）。与「纯手动填写」共用同一张表单与落库通道。
    """
    from app.modules.warehouse.hardware import matcher as hw_matcher
    from app.modules.warehouse.hardware.excel_io import (
        ExcelParseError,
        build_parse_documents,
        parse_receipt_excel,
    )
    from app.modules.warehouse.hardware.receipt_pipeline import load_active_materials

    content = await file.read()
    try:
        parsed = parse_receipt_excel(content, file.filename or "")
    except ExcelParseError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    # 名称+规格四级匹配（与 OCR/手动同语义；未匹配不阻断——标黄人工处理）
    materials = await load_active_materials(db)
    items: list[ReceiptParseItem] = []
    matched_stocked = matched_direct = unmatched = 0
    for row in parsed["items"]:
        result = hw_matcher.match_one(
            name=row["name"], spec=row.get("spec"), materials=materials
        )
        items.append(
            ReceiptParseItem(
                material_id=str(result.material.id) if result.material else None,
                name=(result.material.name if result.material else row["name"]),
                spec=(result.material.spec if result.material else row.get("spec")),
                unit=(result.material.unit if result.material else row.get("unit")),
                quantity=row["quantity"],
                match_confidence=result.method,
                match_score=result.score,
                matched_name=result.material.name if result.material else None,
                low_confidence=result.low_confidence,
                managed_class=result.material.managed_class if result.material else None,
            )
        )
        if result.material and result.material.managed_class == "stocked":
            matched_stocked += 1
        elif result.material:
            matched_direct += 1
        else:
            unmatched += 1

    # 按行级「入库单号」分单（2026-11-20 拍板：Web 端对齐机器人通道/ERP 导入
    # 的既定口径——ERP 流水文件天然多单，拍平成一张草稿会串单号/供应商）；
    # 分组纯函数在 excel_io（含无单号兜底组），api 层只做模型包装。
    documents = [
        ReceiptParseDocument(**d)
        for d in build_parse_documents(parsed["items"], items)
    ]

    header = parsed["header"] or {}
    mode = "stocked" if matched_stocked > 0 else ("direct" if matched_direct > 0 else "stocked")
    body = ReceiptParseResponse(
        mode=mode,
        supplier_name=header.get("supplier_name"),
        delivery_note_no=header.get("delivery_note_no"),
        items=items,
        documents=documents,
        matched_stocked=matched_stocked,
        matched_direct=matched_direct,
        unmatched=unmatched,
        errors=parsed["errors"],
        excel_result=parsed,
    )
    return success_response(body.model_dump(mode="json"))


@router.post("/receipts/ocr", status_code=201, summary="送货单拍照 OCR → 入库草稿（不动账）")
async def ocr_receipt(
    file: UploadFile = File(..., description="送货单照片"),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_permission("warehouse:hardware:inbound:create")),
) -> JSONResponse:
    import base64

    from app.modules.warehouse.hardware.receipt_pipeline import (
        ScenarioDisabled as HwScenarioDisabled,
    )
    from app.modules.warehouse.hardware.receipt_pipeline import (
        build_ocr_draft,
    )

    content = await file.read()
    content_type = file.content_type or "image/jpeg"
    if content_type not in ("image/jpeg", "image/png", "image/jpg"):
        raise HTTPException(status_code=422, detail="仅支持 JPEG/PNG 图片")
    image_b64 = base64.b64encode(content).decode()
    try:
        receipt, summary = await build_ocr_draft(
            db, image_b64=image_b64, content_type=content_type,
            operator=user.display_name if hasattr(user, "display_name") else None,
        )
    except HwScenarioDisabled as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:  # noqa: BLE001 — LLM 失败转可读错误
        logger.exception("五金送货单 OCR 失败")
        raise HTTPException(status_code=502, detail=f"识别失败，请用手动登记兜底: {exc}") from exc
    payload = await _receipt_with_items(db, receipt)
    # excluded_count：识别到但不在五金库物资清单内、未建单的行数（前端据此提示）
    return success_response(
        {"receipt": payload.model_dump(mode="json"), "match_summary": summary["rows"],
         "matched_stocked": summary["matched_stocked"],
         "matched_direct": summary["matched_direct"],
         "unmatched": summary["unmatched"],
         "excluded_count": summary["excluded_count"]},
        status_code=201,
    )


@router.post("/receipts", status_code=201, summary="登记入库草稿（manual 兜底/OCR 落库）")
async def create_receipt(
    payload: ReceiptCreate,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_permission("warehouse:hardware:inbound:create")),
) -> JSONResponse:
    receipt = await service.create_receipt(db, payload, user=user)
    return success_response(
        ReceiptResponse.model_validate(
            await _receipt_with_items(db, receipt)
        ).model_dump(mode="json"), status_code=201,
    )


@router.post("/receipts/{receipt_id}/accept", summary="确认入账（仓管员审核，库存+）")
async def accept_receipt(
    receipt_id: UUID,
    payload: ReceiptAccept,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_permission("warehouse:hardware:inbound:confirm")),
) -> JSONResponse:
    receipt = await service.accept_receipt(
        db, receipt_id,
        inspected_by_warehouse=payload.inspected_by_warehouse,
        inspected_by_dept=payload.inspected_by_dept,
        inspect_checklist=payload.inspect_checklist,
        items=payload.items,
        user=user,
    )
    return success_response(
        ReceiptResponse.model_validate(
            await _receipt_with_items(db, receipt)
        ).model_dump(mode="json")
    )


@router.post("/receipts/{receipt_id}/reject", summary="拒收退供应商（留证+通知采购）")
async def reject_receipt(
    receipt_id: UUID,
    payload: ReceiptReject,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_permission("warehouse:hardware:inbound:confirm")),
) -> JSONResponse:
    receipt = await service.reject_receipt(db, receipt_id, reason=payload.reason, user=user)
    await _notify_receipt_rejected(db, receipt)
    return success_response(
        ReceiptResponse.model_validate(
            await _receipt_with_items(db, receipt)
        ).model_dump(mode="json")
    )


async def _notify_receipt_rejected(db: AsyncSession, receipt: Any) -> None:
    """拒收通知采购（push 事件，失败不影响主业务）。"""
    try:
        from app.modules.warehouse.push_center.events import fire_push_event

        await fire_push_event(
            db,
            "hardware_receipt_rejected",
            {
                "receipt_no": receipt.receipt_no,
                "supplier_name": receipt.supplier_name or "-",
                "reason": receipt.rejected_reason or "-",
            },
        )
    except Exception:  # noqa: BLE001
        logger.exception("拒收通知推送失败（不影响拒收主流程）")


# ── 领用申请（M3 起用；API 契约 M1 一并立好）──


@router.get("/requisitions", summary="领用申请分页列表")
async def list_requisitions(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=200),
    status: str | None = Query(default=None),
    dept_name: str | None = Query(default=None),
    req_type: str | None = Query(default=None),
    keyword: str | None = Query(default=None, description="单号/领用人"),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_permission("warehouse:hardware:requisition:read")),
) -> JSONResponse:
    items, total = await service.list_requisitions(
        db, status=_clean(status), dept_name=_clean(dept_name),
        req_type=_clean(req_type), keyword=_clean(keyword),
        page=page, page_size=page_size,
    )
    data = [await _requisition_response(db, r) for r in items]
    return paginated_response(data, page, page_size, total)


@router.get("/requisitions/export", summary="领料出库台账导出 Excel（明细展平，当前筛选口径）")
async def export_requisitions(
    status: str | None = Query(default=None),
    dept_name: str | None = Query(default=None),
    req_type: str | None = Query(default=None),
    keyword: str | None = Query(default=None, description="单号/领用人"),
    page_size: int = Query(default=500, ge=1, le=2000, description="导出单数上限"),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_permission("warehouse:hardware:requisition:read")),
):
    """出库 Excel：领料单+明细展平（一明细行一物理行），随列表当前筛选。

    明细含 物资编码/名称/规格/需求数量/实发数量（FIFO 实扣结果）——出库
    台账口径。page_size=导出单数上限（单据 × 明细行天然展平，无需分页）。
    """
    from datetime import datetime as _dt
    from urllib.parse import quote

    from fastapi.responses import Response

    from app.modules.warehouse.hardware.excel_io import export_requisitions_excel
    from app.modules.warehouse.hardware.models import HardwareMaterial

    reqs, _total = await service.list_requisitions(
        db, status=_clean(status), dept_name=_clean(dept_name),
        req_type=_clean(req_type), keyword=_clean(keyword),
        page=1, page_size=page_size,
    )
    items_by_req: dict[Any, list[dict[str, Any]]] = {}
    for req in reqs:
        rows = await service.list_requisition_items(db, req.id)
        enriched: list[dict[str, Any]] = []
        for it in rows:
            material = await db.get(HardwareMaterial, it.material_id) if it.material_id else None
            enriched.append(
                {
                    "material_code": material.code if material else None,
                    "material_name": material.name if material else "-",
                    "spec": material.spec if material else None,
                    "unit": material.unit if material else None,
                    "need_qty": it.need_qty,
                    "issued_qty": it.issued_qty,
                }
            )
        items_by_req[req.id] = enriched
    xlsx = export_requisitions_excel(reqs, items_by_req)
    filename = f"五金库领料出库台账_{_dt.now().strftime('%Y%m%d_%H%M%S')}.xlsx"
    return Response(
        content=xlsx,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}"},
    )


async def _requisition_response(db: AsyncSession, req: Any) -> dict[str, Any]:
    from sqlalchemy import select

    from app.modules.warehouse.hardware.models import HardwareMaterial

    items = await service.list_requisition_items(db, req.id)
    material_ids = {i.material_id for i in items}
    materials: dict[UUID, HardwareMaterial] = {}
    if material_ids:
        rows = (
            await db.execute(
                select(HardwareMaterial).where(HardwareMaterial.id.in_(material_ids))
            )
        ).scalars().all()
        materials = {m.id: m for m in rows}
    payload = RequisitionResponse.model_validate(req)
    payload.items = [
        {
            "id": str(i.id),
            "material_id": str(i.material_id),
            "material_name": materials[i.material_id].name,
            "material_code": materials[i.material_id].code,
            "spec": materials[i.material_id].spec,
            "unit": materials[i.material_id].unit,
            "need_qty": i.need_qty,
            "issued_qty": i.issued_qty,
            "fifo_lot_allocations": i.fifo_lot_allocations,
        }
        for i in items
    ]
    return payload.model_dump(mode="json")


async def _approver_candidates(
    db: AsyncSession, keyword: str | None, limit: int
) -> dict[str, Any]:
    """审批人候选共享查询（申领/报废弹窗共用，主管及以上硬过滤）。

    只返回：① 职位命中 主管/经理/部长/总监/副总/厂长/总经理/主任；
    ② 任一部门负责人（identity.departments.leader_user_id）；
    ③ 持 `warehouse:hardware:requisition:approve` 权限的人。
    名单以 identity.users 为准（与发起人/审批人 user_id 同源），由通讯录
    同步任务写入（需应用具备通讯录部门/成员读取权限）。
    """
    from sqlalchemy import text as sa_text

    supervisor_words = ("主管", "经理", "部长", "总监", "副总", "厂长", "总经理", "主任")
    patterns = [f"%{w}%" for w in supervisor_words]
    kw = (keyword or "").strip()
    sql = sa_text(
        """
        select u.name, u.department, u.position, u.feishu_user_id
        from identity.users u
        where u.is_deleted = false
          and coalesce(u.feishu_user_id, '') <> ''
          and (
            u.position ilike any(:patterns)
            or exists (
              select 1 from identity.departments d
              where d.leader_user_id = u.feishu_user_id
            )
            or exists (
              select 1 from permission.user_roles ur
              join permission.role_permissions rp on rp.role_id = ur.role_id
              join permission.permissions p on p.id = rp.permission_id
              where ur.user_id = u.id
                and p.code = 'warehouse:hardware:requisition:approve'
            )
          )
          and (
            :kw = '' or u.name ilike :like
            or coalesce(u.department, '') ilike :like
            or coalesce(u.position, '') ilike :like
          )
        order by (u.position ilike any(:patterns)) desc, u.name
        limit :limit
        """
    )
    rows = (
        await db.execute(
            sql,
            {
                "patterns": patterns,
                "kw": kw,
                "like": f"%{kw}%",
                "limit": limit,
            },
        )
    ).all()
    items = [
        {
            "user_id": r[3],
            "name": r[0],
            "department": r[1],
            "position": r[2],
            "supervisor": True,
        }
        for r in rows
    ]
    return {"items": items, "total": len(items)}


@router.get("/requisition-approvers", summary="审批人候选（主管及以上，发起人自选）")
async def list_requisition_approvers(
    keyword: str | None = Query(default=None, max_length=50),
    limit: int = Query(default=30, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_permission("warehouse:hardware:requisition:create")),
) -> JSONResponse:
    """申领弹窗的审批人下拉数据（飞书 user_id + 姓名/部门/职位）。"""
    return success_response(await _approver_candidates(db, keyword, limit))


@router.get("/scrap-approvers", summary="报废审批人候选（主管及以上，发起人自选）")
async def list_scrap_approvers(
    keyword: str | None = Query(default=None, max_length=50),
    limit: int = Query(default=30, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_permission("warehouse:hardware:scrap:manage")),
) -> JSONResponse:
    """报废弹窗的审批人下拉（数据源与申领同池：主管及以上）。"""
    return success_response(await _approver_candidates(db, keyword, limit))


@router.get("/requisitions/{requisition_id}", summary="领用申请详情")
async def get_requisition(
    requisition_id: UUID,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_permission("warehouse:hardware:requisition:read")),
) -> JSONResponse:
    req = await service.get_requisition(db, requisition_id)
    return success_response(await _requisition_response(db, req))


@router.post("/requisitions", status_code=201, summary="创建领用申请（草稿）")
async def create_requisition(
    payload: RequisitionCreate,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_permission("warehouse:hardware:requisition:create")),
) -> JSONResponse:
    req = await service.create_requisition(db, payload, user=user)
    return success_response(await _requisition_response(db, req), status_code=201)


@router.post("/requisitions/{requisition_id}/submit", summary="提交审批（预扣生效）")
async def submit_requisition(
    requisition_id: UUID,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_permission("warehouse:hardware:requisition:create")),
) -> JSONResponse:
    req = await service.submit_requisition(db, requisition_id, user=user)
    await _after_submit_channel(db, req)
    return success_response(await _requisition_response(db, req))


async def _after_submit_channel(db: AsyncSession, req: Any) -> None:
    """提交后动作：按配置创建审批实例（feishu 通道；未配置自动 manual）。

    紧急单（2026-11-20 改版）与普通单同走审批链（审批单据即闭环手续），
    提交成功后加发仓管加急卡——紧急单可在审批前发料（先发后批）。
    """
    from app.modules.warehouse.hardware.approval_channel import (
        ApprovalChannelError,
        submit_approval,
    )

    try:
        await submit_approval(db, req)
    except ApprovalChannelError as exc:
        # 审批确实没发起 → 显式回退草稿（预扣随 status 撤销），前端可见失败
        # 原因并可重提；不静默转人工审批，也不留「等审批但审批不存在」的假象。
        await _revert_submit_to_draft(db, req)
        raise service.HardwareError(
            f"飞书审批发起失败，单据已留在草稿可重试：{exc}", status_code=502
        ) from exc
    if getattr(req, "req_type", "normal") == "urgent":
        try:
            from app.modules.warehouse.hardware.urgent_flow import send_urgent_notice

            await send_urgent_notice(db, req)
        except Exception:  # noqa: BLE001
            logger.exception("紧急领料加急卡发送失败（不影响申请主流程）")


async def _revert_submit_to_draft(db: AsyncSession, req: Any) -> None:
    """提交后动作失败的回退：pending→draft（预扣=RESERVING_STATUSES 派生，随
    状态一起撤销）。镜像三值刷新钩子已由 service 标脏，无需重复。"""
    if getattr(req, "status", None) != "pending":
        return
    req.status = "draft"
    req.submitted_at = None
    req.monthly_check = None
    req.approval_channel = None
    req.approval_status = None
    req.approval_instance_code = None
    await db.flush()


@router.post("/requisitions/{requisition_id}/approve", summary="审批通过（manual 通道代录）")
async def approve_requisition(
    requisition_id: UUID,
    payload: RequisitionApprove,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_permission("warehouse:hardware:requisition:approve")),
) -> JSONResponse:
    req = await service.approve_requisition(
        db, requisition_id, approver=payload.approver, note=payload.note, user=user
    )
    return success_response(await _requisition_response(db, req))


@router.post("/requisitions/{requisition_id}/reject", summary="驳回（释放预扣）")
async def reject_requisition(
    requisition_id: UUID,
    payload: RequisitionReject,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_permission("warehouse:hardware:requisition:approve")),
) -> JSONResponse:
    req = await service.reject_requisition(
        db, requisition_id, approver=payload.approver, reason=payload.reason, user=user
    )
    await _notify_requisition_rejected(db, req)
    return success_response(await _requisition_response(db, req))


async def _notify_requisition_rejected(db: AsyncSession, req: Any) -> None:
    try:
        from app.modules.warehouse.push_center.events import fire_push_event

        await fire_push_event(
            db,
            "hardware_requisition_rejected",
            {"req_no": req.req_no, "applicant": req.applicant, "reason": req.rejected_reason or "-"},
        )
    except Exception:  # noqa: BLE001
        logger.exception("驳回通知推送失败（不影响主流程）")


@router.post("/requisitions/{requisition_id}/cancel", summary="取消申请（pending 取消=释放预扣）")
async def cancel_requisition(
    requisition_id: UUID,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_permission("warehouse:hardware:requisition:create")),
) -> JSONResponse:
    req = await service.cancel_requisition(db, requisition_id, user=user)
    # feishu 通道：同步撤回待审实例（best-effort，失败只留备注不阻断本地取消）
    try:
        from app.modules.warehouse.hardware.approval_channel import cancel_approval

        await cancel_approval(db, req)
    except Exception:  # noqa: BLE001
        logger.exception("取消领料单时撤回飞书实例失败（不阻断本地取消）")
    return success_response(await _requisition_response(db, req))


@router.post("/requisitions/{requisition_id}/issue", summary="发料确认（FIFO 实扣+点收）")
async def issue_requisition(
    requisition_id: UUID,
    payload: RequisitionIssue,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_permission("warehouse:hardware:requisition:issue")),
) -> JSONResponse:
    req = await service.issue_requisition(
        db, requisition_id,
        issued_by=payload.issued_by,
        received_by=payload.received_by,
        items=[i.model_dump(mode="json") for i in payload.items],
        user=user,
    )
    return success_response(await _requisition_response(db, req))


# ── 流水 ──


@router.get("/movements", summary="五金库出入库流水分页")
async def list_movements(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=200),
    direction: str | None = Query(default=None, description="inbound/outbound/adjust"),
    business_type: str | None = Query(default=None),
    keyword: str | None = Query(default=None, description="单号/品名/批次"),
    dept_name: str | None = Query(default=None, description="部门（direct 明细/领用部门）"),
    erp_status: str | None = Query(default=None, description="pending/entered"),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_permission("warehouse:hardware:report:read")),
) -> JSONResponse:
    items, total = await service.list_movements(
        db, direction=_clean(direction), business_type=_clean(business_type),
        keyword=_clean(keyword), dept_name=_clean(dept_name), erp_status=_clean(erp_status),
        page=page, page_size=page_size,
    )
    return paginated_response(
        [MovementResponse.model_validate(m).model_dump(mode="json") for m in items],
        page, page_size, total,
    )


@router.post("/movements/mark-entered", summary="ERP 已录标记（月度对账）")
async def mark_movements_entered(
    payload: MovementErpMark,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_permission("warehouse:hardware:report:read")),
) -> JSONResponse:
    count = await service.mark_movements_entered(
        db, [UUID(mid) for mid in payload.movement_ids],
        erp_operator=payload.erp_operator, user=user,
    )
    return success_response({"marked": count})


# ── 盘点（二期 M4：闭环=生成→实盘直填→差异表→人确认→ADJ 入账）──


def _stocktake_response(t: Any) -> dict[str, Any]:
    return StocktakeResponse.model_validate(t).model_dump(mode="json")


@router.get("/stocktakes", summary="盘点单分页列表")
async def list_stocktakes(
    status: str | None = Query(default=None),
    take_type: str | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_permission("warehouse:hardware:stocktake:read")),
) -> JSONResponse:
    items, total = await stocktake_service.list_stocktakes(
        db, status=status, take_type=take_type, page=page, page_size=page_size
    )
    return paginated_response(
        [_stocktake_response(t) for t in items], total=total, page=page, page_size=page_size
    )


@router.post("/stocktakes", status_code=201, summary="生成盘点单（book 快照自当前批次余额）")
async def create_stocktake(
    payload: StocktakeCreate,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_permission("warehouse:hardware:stocktake:manage")),
) -> JSONResponse:
    creator = getattr(user, "display_name", None) or str(user.id)
    take = await stocktake_service.create_stocktake(
        db, take_type=payload.take_type, creator=creator, note=payload.note, user=user
    )
    return success_response(_stocktake_response(take))


@router.get("/stocktakes/{stocktake_id}", summary="盘点单详情（含明细行）")
async def get_stocktake(
    stocktake_id: UUID,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_permission("warehouse:hardware:stocktake:read")),
) -> JSONResponse:
    take = await stocktake_service.get_stocktake(db, stocktake_id)
    items = await stocktake_service.list_stocktake_items(db, stocktake_id)
    return success_response({
        **_stocktake_response(take),
        "items": [
            StocktakeItemResponse.model_validate(i).model_dump(mode="json") for i in items
        ],
    })


@router.put(
    "/stocktakes/{stocktake_id}/items/{item_id}",
    summary="实盘直填（手机；填数即算差异）",
)
async def fill_stocktake_item(
    stocktake_id: UUID,
    item_id: UUID,
    payload: StocktakeItemFill,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_permission("warehouse:hardware:stocktake:manage")),
) -> JSONResponse:
    item = await stocktake_service.fill_stocktake_item(
        db, stocktake_id, item_id,
        actual_qty=payload.actual_qty, explanation=payload.explanation,
    )
    return success_response(StocktakeItemResponse.model_validate(item).model_dump(mode="json"))


@router.get("/stocktakes/{stocktake_id}/export", summary="差异表导出 Excel（报财务）")
async def export_stocktake(
    stocktake_id: UUID,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_permission("warehouse:hardware:stocktake:read")),
):
    from datetime import datetime as _dt
    from urllib.parse import quote

    from fastapi.responses import Response

    xlsx = await stocktake_service.export_stocktake_excel(db, stocktake_id)
    take = await stocktake_service.get_stocktake(db, stocktake_id)
    filename = f"五金库盘点差异表_{take.take_no}_{_dt.now().strftime('%Y%m%d_%H%M%S')}.xlsx"
    return Response(
        content=xlsx,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}"},
    )


@router.post("/stocktakes/{stocktake_id}/review", summary="差异复核（全行盘完才可）")
async def review_stocktake(
    stocktake_id: UUID,
    payload: StocktakeReview,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_permission("warehouse:hardware:stocktake:manage")),
) -> JSONResponse:
    take = await stocktake_service.review_stocktake(
        db, stocktake_id, explained_by=payload.explained_by, note=payload.note
    )
    return success_response(_stocktake_response(take))


@router.post(
    "/stocktakes/{stocktake_id}/confirm",
    summary="确认入账（Web 确认门：人确认才 ADJ 入账）",
)
async def confirm_stocktake(
    stocktake_id: UUID,
    payload: StocktakeConfirm,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_permission("warehouse:hardware:stocktake:manage")),
) -> JSONResponse:
    take = await stocktake_service.confirm_stocktake(
        db, stocktake_id, confirmed_by=payload.confirmed_by
    )
    return success_response(_stocktake_response(take))


@router.post("/stocktakes/{stocktake_id}/cancel", summary="作废盘点单（确认前）")
async def cancel_stocktake(
    stocktake_id: UUID,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_permission("warehouse:hardware:stocktake:manage")),
) -> JSONResponse:
    take = await stocktake_service.cancel_stocktake(db, stocktake_id)
    return success_response(_stocktake_response(take))


# ── 退库（二期 M4：负责人签→仓管员验收→批次回加；2026-11-26 平台审批链路）──


def _return_response(r: Any, *, can_approve: bool | None = None) -> dict[str, Any]:
    data = ReturnResponse.model_validate(r).model_dump(mode="json")
    if can_approve is not None:
        data["can_approve"] = can_approve
    return data


async def _require_return_approve_access(db: AsyncSession, ret: Any, user: User) -> None:
    """平台「通过 / 驳回」准入：持「退料管理」权限，或被选为该单审批人。"""
    from app.modules.warehouse.hardware import return_flow

    perms = await _user_perms(db, user)
    if not return_flow.can_user_approve_return(ret, user=user, perms=perms):
        raise ForbiddenException("无权审批该退料单（需「退料管理」权限，或被选为该单审批人）")


@router.get("/returns", summary="退库单分页列表")
async def list_returns(
    status: str | None = Query(default=None),
    dept_name: str | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_permission("warehouse:hardware:return:manage")),
) -> JSONResponse:
    items, total = await stocktake_service.list_returns(
        db, status=status, dept_name=dept_name, page=page, page_size=page_size
    )
    from app.modules.warehouse.hardware import return_flow

    perms = await _user_perms(db, user)
    return paginated_response(
        [
            _return_response(
                r,
                can_approve=return_flow.can_user_approve_return(r, user=user, perms=perms),
            )
            for r in items
        ],
        total=total, page=page, page_size=page_size,
    )


@router.post("/returns", status_code=201, summary="登记退库单（草稿，仅 stocked）")
async def create_return(
    payload: ReturnCreate,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_permission("warehouse:hardware:return:manage")),
) -> JSONResponse:
    ret = await stocktake_service.create_return(
        db,
        dept_name=payload.dept_name,
        returned_by=payload.returned_by,
        returned_by_open_id=payload.returned_by_open_id,
        items=[i.model_dump() for i in payload.items],
        remark=payload.remark,
    )
    return success_response(_return_response(ret))


@router.get("/returns/{return_id}", summary="退库单详情")
async def get_return(
    return_id: UUID,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_permission("warehouse:hardware:return:manage")),
) -> JSONResponse:
    ret = await stocktake_service.get_return(db, return_id)
    return success_response(_return_response(ret))


@router.post("/returns/{return_id}/sign", summary="部门负责人签收")
async def sign_return(
    return_id: UUID,
    payload: ReturnSign,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_permission("warehouse:hardware:return:manage")),
) -> JSONResponse:
    ret = await stocktake_service.sign_return(db, return_id, leader=payload.leader)
    return success_response(_return_response(ret))


@router.post(
    "/returns/{return_id}/accept",
    summary="仓管员验收（批次回加：原 lot 优先，无则新建 return 批次）",
)
async def accept_return(
    return_id: UUID,
    payload: ReturnAcceptBody,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_permission("warehouse:hardware:return:manage")),
) -> JSONResponse:
    # 平台发起链路：审批通过（approved）才可验收；老登记链路 draft 签收后验收不变
    ret = await stocktake_service.get_return(db, return_id)
    if getattr(ret, "approval_channel", None) and ret.status != "approved":
        raise service.HardwareError(
            f"退料单状态 {ret.status} 不可验收（审批通过后才可验收回加）"
        )
    accepted_by = str(getattr(user, "name", "") or payload.accepted_by)
    ret = await stocktake_service.accept_return(db, return_id, accepted_by=accepted_by)
    return success_response(_return_response(ret))


@router.post("/returns/{return_id}/reject", summary="不合格拒退（留证不动账）")
async def reject_return(
    return_id: UUID,
    payload: ReturnReject,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_permission("warehouse:hardware:return:manage")),
) -> JSONResponse:
    ret = await stocktake_service.get_return(db, return_id)
    if getattr(ret, "approval_channel", None) and ret.status == "pending":
        # 平台发起链路的待审批单：驳回=审批否（走 return_flow，尽力撤回飞书实例）
        from app.modules.warehouse.hardware import return_flow

        ret = await return_flow.reject_return(
            db, return_id,
            rejected_by=str(getattr(user, "name", "") or "仓管"),
            reason=payload.reason, withdraw_instance=True,
        )
        return success_response(_return_response(ret))
    rejected_by = str(getattr(user, "name", "") or "仓管")
    ret = await stocktake_service.reject_return(db, return_id, reason=payload.reason)
    ret.rejected_by = rejected_by
    await db.flush()
    return success_response(_return_response(ret))


# ── 平台退料链路（2026-11-26：从已发料领料单发起，审批→仓管验收回加）──


@router.get("/return-approvers", summary="退料审批人候选（主管及以上，发起人自选）")
async def list_return_approvers(
    keyword: str | None = Query(default=None, max_length=50),
    limit: int = Query(default=30, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_permission("warehouse:hardware:return:manage")),
) -> JSONResponse:
    """退料弹窗的审批人下拉（数据源与申领同池：主管及以上）。"""
    return success_response(await _approver_candidates(db, keyword, limit))


@router.get(
    "/requisitions/{requisition_id}/returnable",
    summary="领料单可退额度（按物料：实发 − 已退/在退，退料弹窗上限）",
)
async def get_returnable_quota(
    requisition_id: UUID,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_permission("warehouse:hardware:requisition:read")),
) -> JSONResponse:
    from sqlalchemy import select as sa_select

    from app.modules.warehouse.hardware import return_flow
    from app.modules.warehouse.hardware.models import HardwareMaterial

    req = await service.get_requisition(db, requisition_id)
    quota = await return_flow.collect_requisition_quota(db, req)
    items = await service.list_requisition_items(db, requisition_id)
    materials = {
        str(m.id): m
        for m in (
            await db.execute(
                sa_select(HardwareMaterial).where(
                    HardwareMaterial.id.in_({i.material_id for i in items})
                )
            )
        ).scalars()
    }
    rows = []
    for key, base in quota.items():
        material = materials.get(key)
        rows.append({
            "material_id": key,
            "name": material.name if material else None,
            "spec": material.spec if material else None,
            "unit": material.unit if material else None,
            "issued": base["issued"],
            "returned": base["returned"],
            "returnable": max(base["issued"] - base["returned"], 0),
        })
    return success_response({"items": rows, "requisition_status": req.status})


@router.post(
    "/returns/from-requisition",
    status_code=201,
    summary="从已发料领料单发起退料（创建并提交审批；多物资走飞书自动按物料拆单）",
)
async def create_return_from_requisition(
    payload: ReturnFromRequisitionCreate,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_permission("warehouse:hardware:return:manage")),
) -> JSONResponse:
    from app.modules.warehouse.hardware import return_flow

    submitted_list = await return_flow.create_and_submit_returns_from_requisition(
        db,
        UUID(str(payload.requisition_id)),
        returned_by=payload.returned_by or str(getattr(user, "name", "") or ""),
        approver_user_id=payload.approver_user_id,
        approver_name=payload.approver_name,
        items=[i.model_dump() for i in payload.items],
        reason_note=payload.reason_note,
        user=user,
    )
    serialized = [_return_response(r) for r in submitted_list]
    body = dict(serialized[0])
    body["split_count"] = len(serialized)
    body["returns"] = serialized
    return success_response(body, status_code=201)


@router.post("/returns/{return_id}/submit", summary="提交退料审批（草稿 → 待审批）")
async def submit_return(
    return_id: UUID,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_permission("warehouse:hardware:return:manage")),
) -> JSONResponse:
    from app.modules.warehouse.hardware import return_flow

    ret = await return_flow.submit_return(db, return_id, user=user)
    return success_response(_return_response(ret))


@router.post("/returns/{return_id}/approve", summary="审批通过（平台点通过 → 待验收）")
async def approve_return(
    return_id: UUID,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_user),
) -> JSONResponse:
    """审批人在平台点通过（与飞书审批单任选其一）。"""
    from app.modules.warehouse.hardware import return_flow

    ret = await return_flow.get_return(db, return_id)
    await _require_return_approve_access(db, ret, user)
    ret = await return_flow.approve_return(
        db, return_id,
        approved_by=str(getattr(user, "name", "") or "审批人"),
        user=user, withdraw_instance=True,
    )
    return success_response(_return_response(ret))


@router.post("/returns/{return_id}/cancel", summary="撤回退料（草稿/待审批可撤）")
async def cancel_return(
    return_id: UUID,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_permission("warehouse:hardware:return:manage")),
) -> JSONResponse:
    from app.modules.warehouse.hardware import return_flow

    ret = await return_flow.cancel_return(db, return_id)
    return success_response(_return_response(ret))


# ── 月度采购计划（二期 M5：25 日快照+P7 公式+AI 注释+表样导出）──


def _plan_response(p: Any) -> dict[str, Any]:
    return PlanResponse.model_validate(p).model_dump(mode="json")


@router.get("/plans", summary="月度采购计划分页列表")
async def list_plans(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_permission("warehouse:hardware:plan:read")),
) -> JSONResponse:
    items, total = await planning_service.list_plans(db, page=page, page_size=page_size)
    return paginated_response(
        [_plan_response(p) for p in items], total=total, page=page, page_size=page_size
    )


@router.get("/plans/{plan_month}", summary="计划详情（含明细行）")
async def get_plan(
    plan_month: str,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_permission("warehouse:hardware:plan:read")),
) -> JSONResponse:
    plan = await planning_service.get_plan_by_month(db, plan_month)
    items = await planning_service.list_plan_items(db, plan.id)
    return success_response({
        **_plan_response(plan),
        "items": [PlanItemResponse.model_validate(i).model_dump(mode="json") for i in items],
    })


@router.post("/plans/generate", status_code=201, summary="生成/重跑计划草案（P7 公式，同月幂等）")
async def generate_plan(
    payload: PlanGenerate,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_permission("warehouse:hardware:plan:manage")),
) -> JSONResponse:
    plan_month = payload.plan_month or planning_service.next_month()
    plan = await planning_service.generate_monthly_plan(
        db, plan_month, annotate=payload.annotate, user=user
    )
    return success_response(_plan_response(plan))


@router.put("/plans/{plan_month}/items/{item_id}", summary="编辑计划行（→ is_edited 重跑保留）")
async def update_plan_item(
    plan_month: str,
    item_id: UUID,
    payload: PlanItemUpdate,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_permission("warehouse:hardware:plan:manage")),
) -> JSONResponse:
    plan = await planning_service.get_plan_by_month(db, plan_month)
    item = await planning_service.update_plan_item(
        db, item_id,
        purchase_qty=payload.purchase_qty, remark=payload.remark, ai_note=payload.ai_note,
    )
    if str(item.purchase_plan_id) != str(plan.id):
        raise HTTPException(status_code=404, detail="计划行不属于该计划")
    return success_response(PlanItemResponse.model_validate(item).model_dump(mode="json"))


@router.get("/plans/{plan_month}/export", summary="导出制度附件 4 表样 Excel（11 列）")
async def export_plan(
    plan_month: str,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_permission("warehouse:hardware:plan:read")),
):
    from datetime import datetime as _dt
    from urllib.parse import quote

    from fastapi.responses import Response

    plan = await planning_service.get_plan_by_month(db, plan_month)
    items = await planning_service.list_plan_items(db, plan.id)
    xlsx = planning_service.export_plan_excel(items, plan_month=plan.plan_month)
    plan.status = "exported"
    plan.exported_at = _dt.now()
    plan.exported_by = getattr(user, "display_name", None) or str(user.id)
    await db.flush()
    filename = f"五金库物资月度采购计划表_{plan.plan_month}_{_dt.now().strftime('%Y%m%d_%H%M%S')}.xlsx"
    return Response(
        content=xlsx,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}"},
    )


# ── 温湿度日检（二期 M5：每日一行 upsert）──


@router.post("/env-logs", summary="温湿度日检录入（当日 upsert 幂等）")
async def upsert_env_log(
    payload: EnvLogUpsert,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_permission("warehouse:hardware:env:manage")),
) -> JSONResponse:
    log = await planning_service.upsert_env_log(
        db,
        log_date=payload.log_date,
        temperature=payload.temperature,
        humidity=payload.humidity,
        checked_by=payload.checked_by,
        abnormal_note=payload.abnormal_note,
        user=user,
    )
    return success_response(EnvLogResponse.model_validate(log).model_dump(mode="json"))


@router.get("/env-logs", summary="温湿度记录（近 N 天）")
async def list_env_logs(
    days: int = Query(default=30, ge=1, le=365),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_permission("warehouse:hardware:stock:read")),
) -> JSONResponse:
    logs = await planning_service.list_env_logs(db, days=days)
    return success_response([
        EnvLogResponse.model_validate(l).model_dump(mode="json") for l in logs
    ])


# ── 报表完善（二期 M6：ERP 对账 / direct 明细 / 全量台账导出）──


@router.get("/movements/export", summary="全量流水台账导出 Excel（5000 行封顶）")
async def export_movements(
    direction: str | None = Query(default=None),
    business_type: str | None = Query(default=None),
    keyword: str | None = Query(default=None),
    dept_name: str | None = Query(default=None),
    erp_status: str | None = Query(default=None),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_permission("warehouse:hardware:report:read")),
):
    from datetime import datetime as _dt
    from urllib.parse import quote

    from fastapi.responses import Response

    xlsx, rows, truncated = await service.export_movements_excel(
        db,
        direction=direction, business_type=business_type, keyword=keyword,
        dept_name=dept_name, erp_status=erp_status,
    )
    logger.info("五金流水台账导出: %d 行%s（by %s）", rows, "（截断）" if truncated else "", user.id)
    filename = f"五金库流水台账_{_dt.now().strftime('%Y%m%d_%H%M%S')}.xlsx"
    return Response(
        content=xlsx,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}"},
    )


# ── 报废（三期 M7；2026-11-25 并入申领出库全路径）──


def _scrap_response(
    s: Any, *, items: list[Any] | None = None, can_approve: bool | None = None
) -> dict[str, Any]:
    data = ScrapResponse.model_validate(s).model_dump(mode="json")
    if items is not None:
        data["items"] = [
            ScrapItemResponse.model_validate(i).model_dump(mode="json") for i in items
        ]
    if can_approve is not None:
        data["can_approve"] = can_approve
    return data


async def _user_perms(db: AsyncSession, user: User) -> set[str]:
    """当前用户权限集（经 permission.deps 模块属性调用，保持与 require_permission 同源）。"""
    return await permission_deps.get_user_permissions(str(user.id), db)


async def _require_scrap_approve_access(db: AsyncSession, scrap: Any, user: User) -> None:
    """平台「通过 / 驳回」准入：持「报废管理」权限，或被选为该单审批人。"""
    perms = await _user_perms(db, user)
    if not scrap_service.can_user_approve_scrap(scrap, user=user, perms=perms):
        raise ForbiddenException("无权审批该报废单（需「报废管理」权限，或被选为该单审批人）")


@router.get("/scraps", summary="报废单分页列表")
async def list_scraps(
    status: str | None = Query(default=None),
    scrap_reason: str | None = Query(default=None),
    dept_name: str | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_permission("warehouse:hardware:scrap:read")),
) -> JSONResponse:
    items, total = await scrap_service.list_scraps(
        db, status=status, scrap_reason=scrap_reason, dept_name=dept_name,
        page=page, page_size=page_size,
    )
    perms = await _user_perms(db, user)
    return paginated_response(
        [
            _scrap_response(
                s, can_approve=scrap_service.can_user_approve_scrap(s, user=user, perms=perms)
            )
            for s in items
        ],
        total=total, page=page, page_size=page_size,
    )


@router.post("/scraps", status_code=201, summary="发起报废（四条件单选+留证照片+明细行+指定审批人）")
async def create_scrap(
    payload: ScrapCreate,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_permission("warehouse:hardware:scrap:manage")),
) -> JSONResponse:
    # 报废审批人固定为陈娇（2026-11-27 拍板）：不采信前端传值，统一按工号解析。
    from sqlalchemy import text as sa_text

    from app.modules.warehouse.hardware.approval_channel import (
        SCRAP_FIXED_APPROVER_EMPLOYEE_NO,
        SCRAP_FIXED_APPROVER_NAME,
    )

    approver_user_id = None
    approver_name = SCRAP_FIXED_APPROVER_NAME
    row = (
        await db.execute(
            sa_text(
                "select feishu_user_id, name from identity.users "
                "where employee_no = :no and is_deleted = false limit 1"
            ),
            {"no": SCRAP_FIXED_APPROVER_EMPLOYEE_NO},
        )
    ).first()
    if row and row[0]:
        approver_user_id = str(row[0])
        approver_name = str(row[1] or SCRAP_FIXED_APPROVER_NAME)

    scrap = await scrap_service.create_scrap(
        db,
        dept_name=payload.dept_name,
        requested_by=payload.requested_by,
        requested_by_open_id=payload.requested_by_open_id,
        scrap_reason=payload.scrap_reason,
        reason_note=payload.reason_note,
        items=[i.model_dump() for i in payload.items],
        attachments=payload.attachments,
        remark=payload.remark,
        approver_user_id=approver_user_id,
        approver_name=approver_name,
        user=user,
    )
    items = await scrap_service.list_scrap_items(db, scrap.id)
    return success_response(_scrap_response(scrap, items=items), status_code=201)


@router.get("/scraps/{scrap_id}", summary="报废单详情（含明细行）")
async def get_scrap(
    scrap_id: UUID,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_permission("warehouse:hardware:scrap:read")),
) -> JSONResponse:
    scrap = await scrap_service.get_scrap(db, scrap_id)
    items = await scrap_service.list_scrap_items(db, scrap_id)
    perms = await _user_perms(db, user)
    return success_response(
        _scrap_response(
            scrap,
            items=items,
            can_approve=scrap_service.can_user_approve_scrap(scrap, user=user, perms=perms),
        )
    )


@router.post("/scraps/{scrap_id}/submit", summary="提交报废（预扣生效 → 待审批）")
async def submit_scrap(
    scrap_id: UUID,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_permission("warehouse:hardware:scrap:manage")),
) -> JSONResponse:
    scrap = await scrap_service.submit_scrap(db, scrap_id, user=user)
    return success_response(_scrap_response(scrap))


@router.post("/scraps/{scrap_id}/approve", summary="审批通过（平台点通过 → 待出库，预扣保持）")
async def approve_scrap(
    scrap_id: UUID,
    payload: ScrapApprove,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_user),
) -> JSONResponse:
    """审批人在平台点通过（与飞书审批单两条路任选其一）。"""
    scrap = await scrap_service.get_scrap(db, scrap_id)
    await _require_scrap_approve_access(db, scrap, user)
    scrap = await scrap_service.approve_scrap(
        db, scrap_id, approved_by=str(getattr(user, "name", "") or payload.approved_by),
        user=user, withdraw_instance=True,
    )
    return success_response(_scrap_response(scrap))


@router.post("/scraps/{scrap_id}/execute", summary="出库（待出库 → 已出库，仓管实扣，唯一动账点）")
async def execute_scrap(
    scrap_id: UUID,
    payload: ScrapExecute,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_permission("warehouse:hardware:scrap:manage")),
) -> JSONResponse:
    scrap = await scrap_service.execute_scrap(
        db, scrap_id, executed_by=payload.executed_by, user=user
    )
    return success_response(_scrap_response(scrap))


@router.post("/scraps/{scrap_id}/reject", summary="驳回报废（待审批可驳，释放预扣）")
async def reject_scrap(
    scrap_id: UUID,
    payload: ScrapReject,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_user),
) -> JSONResponse:
    scrap = await scrap_service.get_scrap(db, scrap_id)
    await _require_scrap_approve_access(db, scrap, user)
    scrap = await scrap_service.reject_scrap(
        db, scrap_id,
        rejected_by=str(getattr(user, "name", "") or payload.rejected_by),
        reason=payload.reason,
        withdraw_instance=True,
    )
    return success_response(_scrap_response(scrap))


@router.post("/scraps/{scrap_id}/cancel", summary="撤回报废（草稿/待审批可撤，释放预扣）")
async def cancel_scrap(
    scrap_id: UUID,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_permission("warehouse:hardware:scrap:manage")),
) -> JSONResponse:
    scrap = await scrap_service.cancel_scrap(db, scrap_id)
    return success_response(_scrap_response(scrap))


@router.get("/outbound-docs", summary="出库单据合并分页（领料单 + 报废单，按状态归入页签）")
async def list_outbound_docs(
    status: str | None = Query(
        default=None,
        description="draft/pending/approved/issued/rejected/cancelled；空=全部",
    ),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=200),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_user),
) -> JSONResponse:
    """「申请单据」列表与顶部统计卡的数据源：两类单据同一分页、状态同名。

    两表状态同名同义（pending 待审批 / approved 待发料·待出库 / issued 已发料·
    已出库），按状态直接归入页签。按用户的单据读取权限决定包含哪类单据
    （与 /requisitions、/scraps 的读取权限一致），两类都无权则 403。行内带
    各自端点同构的 requisition / scrap 数据，前端直接复用现有弹窗。
    """
    perms = await _user_perms(db, user)
    kinds = [
        kind
        for kind, code in (
            (approval_docs.KIND_REQUISITION, "warehouse:hardware:requisition:read"),
            (approval_docs.KIND_SCRAP, "warehouse:hardware:scrap:read"),
        )
        if code in perms
    ]
    if not kinds:
        raise ForbiddenException("缺少权限: warehouse:hardware:requisition:read 或 scrap:read")
    refs, total = await approval_docs.list_outbound_docs(
        db, kinds=kinds, statuses=[status] if status else None, page=page, page_size=page_size
    )
    data: list[dict[str, Any]] = []
    for kind, doc_id in refs:
        if kind == approval_docs.KIND_REQUISITION:
            req = await service.get_requisition(db, doc_id)
            data.append({
                "doc_kind": kind,
                "id": str(doc_id),
                "requisition": await _requisition_response(db, req),
                "scrap": None,
            })
        else:
            scrap = await scrap_service.get_scrap(db, doc_id)
            data.append({
                "doc_kind": kind,
                "id": str(doc_id),
                "requisition": None,
                "scrap": _scrap_response(
                    scrap,
                    items=await scrap_service.list_scrap_items(db, doc_id),
                    can_approve=scrap_service.can_user_approve_scrap(
                        scrap, user=user, perms=perms
                    ),
                ),
            })
    return paginated_response(data, page, page_size, total)


# ── 实物照片初筛（三期 M7，advisory 只标记）──


@router.post(
    "/receipts/{receipt_id}/photo-screening",
    summary="实物照片初筛（破损/锈蚀/渗漏/受潮 advisory 标记，只标记不拦截）",
)
async def photo_screening(
    receipt_id: UUID,
    payload: PhotoScreeningBody,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_permission("warehouse:hardware:inbound:confirm")),
) -> JSONResponse:
    from app.modules.warehouse.hardware import photo_screening as screening_service

    summary = await screening_service.screen_receipt_photos(
        db, receipt_id,
        photos=payload.photos,
        operator=user.display_name if hasattr(user, "display_name") else payload.operator,
    )
    return success_response(summary)


# ── ERP 导入与并存对账（三期 M8）──


@router.post("/erp/import", status_code=201, summary="ERP 导出文件上传导入（A 档，erp_doc_no 幂等）")
async def import_erp_file(
    file: UploadFile = File(..., description="ERP 入库导出文件（xlsx/csv）"),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_permission("warehouse:hardware:erp:import")),
) -> JSONResponse:
    import os

    from app.modules.warehouse.hardware.erp_import import import_erp_file as do_import

    suffix = os.path.splitext(file.filename or "")[1].lower()
    if suffix not in (".xlsx", ".xlsm", ".csv"):
        raise HTTPException(status_code=422, detail="仅支持 xlsx/csv 文件")
    content = await file.read()
    operator = user.display_name if hasattr(user, "display_name") else None
    try:
        result = await do_import(
            db, data=content, filename=file.filename or "erp.xlsx", operator=operator
        )
    except service.HardwareError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    logger.info("ERP 文件导入: %s 单=%d skip=%d（by %s）", file.filename, result["created"], result["skipped"], user.id)
    return success_response(result, status_code=201)


@router.get("/erp/receipts", summary="erp_import 单列表（匹配状态筛选）")
async def list_erp_receipts(
    reconcile_status: str | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_permission("warehouse:hardware:erp:read")),
) -> JSONResponse:
    from app.modules.warehouse.hardware import erp_reconcile

    items, total = await erp_reconcile.list_erp_receipts(
        db, reconcile_status=reconcile_status, page=page, page_size=page_size
    )
    data = [
        ReceiptResponse.model_validate(
            await _receipt_with_items(db, r)
        ).model_dump(mode="json")
        for r in items
    ]
    return paginated_response(data, page, page_size, total)


@router.get("/erp/reconcile-diffs", summary="OCR↔ERP 差异清单（两栏：erp有ocr无/ocr有erp无）")
async def list_reconcile_diffs(
    days: int = Query(default=30, ge=1, le=365),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_permission("warehouse:hardware:erp:read")),
) -> JSONResponse:
    from app.modules.warehouse.hardware import erp_reconcile

    diffs = await erp_reconcile.list_reconcile_diffs(db, days=days)
    return success_response(diffs)


@router.post(
    "/receipts/{receipt_id}/reconcile",
    summary="手动触发对账匹配（单号重试；幂等）",
)
async def reconcile_receipt(
    receipt_id: UUID,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_permission("warehouse:hardware:erp:read")),
) -> JSONResponse:
    from app.modules.warehouse.hardware import erp_reconcile

    receipt = await service.get_receipt(db, receipt_id)
    status = await erp_reconcile.match_erp_receipt(db, receipt)
    return success_response({"receipt_id": str(receipt.id), "reconcile_status": status})
