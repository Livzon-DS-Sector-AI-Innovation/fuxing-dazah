"""厂级培训两级管理路由：一级批次（含名单快照）+ 各部门二级转训记录。

一级培训 = 发起部门全员 + HR 勾选部门全员 + 一级培训师/部门负责人/安全员，
名单在批次创建时合成快照（可刷新、可手动补充）；
二级培训 = 其余部门由一级培训师转训，上传名单附件（.xlsx 可解析）→
按工号去重并剔除一级人员 → 可一键写入培训台账；覆盖核查点名漏训的人。

权限：管理接口 hr:training:factory（deps._HR_PATH_PERMISSIONS 同步登记）；
只读计算接口（通知页合成一级名单/建议勾选部门）走 hr:training:read。
批次级操作（全厂性质）仅全量数据权限可操作；部门二级记录按数据范围校验。
"""
import logging
import uuid
from datetime import date as date_type
from io import BytesIO

from fastapi import APIRouter, Depends, HTTPException, Query, UploadFile
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.exceptions import ForbiddenException
from app.core.file_storage import (
    cleanup_object,
    content_disposition,
    read_object,
    store_object,
    validate_upload,
)
from app.core.response import success_response
from app.modules.hr.deps import HrAccessContext, require_hr_access
from app.modules.hr.factory_training_service import (
    _ATTACHMENT_ALLOWED,
    _ATTACHMENT_MAX_SIZE,
    _XLSX_EXTENSIONS,
    apply_extras,
    compute_coverage,
    compute_level1_roster,
    effective_level1_numbers,
    get_batch_or_404,
    get_record_or_404,
    load_active_profiles,
    match_trainees,
    parse_roster_xlsx,
    sync_dept_records,
    write_ledgers_for_record,
)
from app.modules.hr.models import FactoryTrainingBatch, FactoryTrainingDeptRecord

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/factory-training", tags=["HR-厂级培训"])

_STORAGE_MODULE = "hr"
_ATTACHMENT_KEY_PREFIX = "factory-training-attachments"


# ─── 请求体 ───


class Level1RosterPreviewBody(BaseModel):
    """通知页合成一级名单（不落库）：受训部门选「厂级」时调用。"""

    initiator_department: str = Field(..., description="发起（主办）部门")
    level1_all_departments: list[str] = Field(default_factory=list, description="全员参加一级的部门")


class FactoryBatchCreateBody(BaseModel):
    year: int = Field(..., ge=2000, le=2100)
    plan_item_id: str | None = Field(None, max_length=36, description="关联的年度计划明细 ID（厂级计划明细发起执行时必带）")
    subject: str = Field(..., max_length=256)
    initiator_department: str = Field(..., max_length=128)
    level1_date: date_type | None = None
    level1_all_departments: list[str] = Field(default_factory=list)
    remark: str | None = Field(None, max_length=512)


class FactoryBatchUpdateBody(BaseModel):
    year: int | None = Field(None, ge=2000, le=2100)
    subject: str | None = Field(None, max_length=256)
    initiator_department: str | None = Field(None, max_length=128)
    level1_date: date_type | None = None
    level1_all_departments: list[str] | None = None
    status: str | None = Field(None, max_length=16)
    remark: str | None = Field(None, max_length=512)


class Level1ExtrasBody(BaseModel):
    extras: list[dict[str, str]] = Field(default_factory=list, description="[{employee_number,name}]")


class FactoryRecordUpdateBody(BaseModel):
    trainer_employee_number: str | None = Field(None, max_length=32)
    trainer_name: str | None = Field(None, max_length=64)
    training_date: date_type | None = None
    trainees: list[dict[str, str]] | None = None
    status: str | None = Field(None, max_length=16)


# ─── 工具 ───


def _ensure_batch_manage_scope(hr_scope: HrAccessContext) -> None:
    """批次级操作是全厂性质：仅全量数据权限可操作。"""
    if not hr_scope.is_unrestricted:
        raise ForbiddenException("厂级培训批次为全厂数据，仅全量数据权限可操作")


def _ensure_record_in_scope(hr_scope: HrAccessContext, record: FactoryTrainingDeptRecord) -> None:
    """二级转训记录按部门归属校验数据范围，越界抛 403。"""
    if hr_scope.is_unrestricted:
        return
    if not hr_scope.scoped_departments:
        raise ForbiddenException("数据范围限制：仅可访问本人相关数据")
    if record.department not in hr_scope.scoped_departments:
        raise ForbiddenException(f"数据范围限制：仅可操作授权部门记录（{record.department}）")


def _batch_response(batch: FactoryTrainingBatch) -> dict:
    return {
        "id": str(batch.id),
        "year": batch.year,
        "plan_item_id": batch.plan_item_id,
        "subject": batch.subject,
        "initiator_department": batch.initiator_department,
        "level1_date": batch.level1_date.isoformat() if batch.level1_date else None,
        "level1_all_departments": batch.level1_all_departments or [],
        "level1_roster": batch.level1_roster or [],
        "level1_meta": batch.level1_meta or {},
        "level1_extras": batch.level1_extras or [],
        "status": batch.status,
        "remark": batch.remark,
        "created_at": batch.created_at.isoformat() if batch.created_at else None,
        "updated_at": batch.updated_at.isoformat() if batch.updated_at else None,
    }


def _record_response(record: FactoryTrainingDeptRecord) -> dict:
    return {
        "id": str(record.id),
        "batch_id": str(record.batch_id),
        "department": record.department,
        "trainer_employee_number": record.trainer_employee_number,
        "trainer_name": record.trainer_name,
        "training_date": record.training_date.isoformat() if record.training_date else None,
        "attachment_name": record.attachment_name,
        "attachment_content_type": record.attachment_content_type,
        "attachment_size": record.attachment_size,
        "has_attachment": bool(record.attachment_key),
        "trainees": record.trainees or [],
        "status": record.status,
        "ledgers_written_at": (
            record.ledgers_written_at.isoformat() if record.ledgers_written_at else None
        ),
    }


async def _list_records(session: AsyncSession, batch_id: str) -> list[FactoryTrainingDeptRecord]:
    records = (
        await session.execute(
            select(FactoryTrainingDeptRecord).where(
                FactoryTrainingDeptRecord.is_deleted == False,  # noqa: E712
                FactoryTrainingDeptRecord.batch_id == str(batch_id),
            )
        )
    ).scalars().all()
    return sorted(records, key=lambda r: r.department)


async def _recompute_snapshot(session: AsyncSession, batch: FactoryTrainingBatch) -> dict:
    """按当前名单/角色配置重算一级名单快照（并入手动补充），同步二级记录。"""
    roster_result = await compute_level1_roster(
        session,
        initiator_department=batch.initiator_department,
        level1_all_departments=batch.level1_all_departments or [],
    )
    profiles_by_number = {p.employee_number: p for p in await load_active_profiles(session)}
    merged_rows, extras_warnings = apply_extras(
        roster_result["rows"], batch.level1_extras or [], profiles_by_number
    )
    warnings = [*roster_result["warnings"], *extras_warnings]
    batch.level1_roster = merged_rows
    batch.level1_meta = {"warnings": warnings, "dept_plan": roster_result["dept_plan"]}
    sync_result = await sync_dept_records(session, batch, roster_result)
    return {
        "warnings": warnings,
        "level2_created": sync_result["created"],
        "level2_removed": sync_result["removed"],
    }


def _validate_upload_or_422(filename: str | None, content: bytes) -> tuple[str, str, str]:
    try:
        return validate_upload(
            filename,
            content,
            allowed=_ATTACHMENT_ALLOWED,
            max_size=_ATTACHMENT_MAX_SIZE,
            kind_label="名单附件（.xlsx / PDF / 图片）",
            default_name="二级转训名单",
        )
    except Exception as exc:
        message = getattr(exc, "message", None) or str(exc)
        raise HTTPException(422, message) from exc


# ─── 只读计算接口（通知页复用） ───


@router.get("/suggest-level1-departments", summary="建议全员参加一级培训的部门")
async def suggest_level1_departments(
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(require_hr_access("hr:training:read")),
):
    """无在职一级培训师的部门（无法开展二级转训），作发起时的预勾建议。"""
    result = await compute_level1_roster(
        session, initiator_department="", level1_all_departments=[]
    )
    return success_response(data={
        "suggested_departments": result["suggested_departments"],
        "warnings": result["warnings"],
    })


@router.post("/level1-roster", summary="合成厂级一级培训名单（预览，不落库）")
async def preview_level1_roster(
    payload: Level1RosterPreviewBody,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(require_hr_access("hr:training:read")),
):
    """培训通知页受训部门选「厂级」时的应出席名单：发起部门全员 + 勾选部门全员
    + 一级培训师/部门负责人/安全员，按工号去重（一人身兼数职只算一次）。"""
    result = await compute_level1_roster(
        session,
        initiator_department=payload.initiator_department,
        level1_all_departments=payload.level1_all_departments,
    )
    return success_response(data=result)


# ─── 批次 ───


@router.get("/batches", summary="厂级培训批次列表")
async def list_batches(
    year: int | None = Query(None),
    plan_item_id: str | None = Query(None),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(require_hr_access("hr:training:factory")),
):
    query = select(FactoryTrainingBatch).where(FactoryTrainingBatch.is_deleted == False)  # noqa: E712
    if year:
        query = query.where(FactoryTrainingBatch.year == year)
    if plan_item_id:
        query = query.where(FactoryTrainingBatch.plan_item_id == plan_item_id)
    batches = (
        await session.execute(
            query.order_by(FactoryTrainingBatch.year.desc(), FactoryTrainingBatch.created_at.desc())
        )
    ).scalars().all()
    items = []
    for batch in batches:
        item = _batch_response(batch)
        records = await _list_records(session, str(batch.id))
        item["level2_total"] = len(records)
        item["level2_done"] = sum(1 for r in records if r.status == "已完成")
        item["level1_count"] = len(batch.level1_roster or [])
        items.append(item)
    return success_response(data=items)


@router.post("/batches", summary="创建厂级培训批次", status_code=201)
async def create_batch(
    payload: FactoryBatchCreateBody,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(require_hr_access("hr:training:factory")),
):
    """创建批次并合成一级名单快照；走二级转训的部门自动生成待转训记录。"""
    _ensure_batch_manage_scope(hr_scope)
    if payload.plan_item_id:
        from app.modules.hr.models import AnnualTrainingPlanItem

        item = (
            await session.execute(
                select(AnnualTrainingPlanItem).where(
                    AnnualTrainingPlanItem.id == payload.plan_item_id,
                    AnnualTrainingPlanItem.is_deleted == False,  # noqa: E712
                )
            )
        ).scalar_one_or_none()
        if not item:
            raise HTTPException(404, "关联的年度计划明细不存在")
        dup = (
            await session.execute(
                select(FactoryTrainingBatch).where(
                    FactoryTrainingBatch.plan_item_id == payload.plan_item_id,
                    FactoryTrainingBatch.is_deleted == False,  # noqa: E712
                )
            )
        ).scalar_one_or_none()
        if dup:
            raise HTTPException(422, "该计划明细已发起过执行（一个条目对应一个批次）")
    batch = FactoryTrainingBatch(
        year=payload.year,
        plan_item_id=payload.plan_item_id,
        subject=payload.subject,
        initiator_department=payload.initiator_department,
        level1_date=payload.level1_date,
        level1_all_departments=payload.level1_all_departments,
        level1_roster=[],
        level1_extras=[],
        remark=payload.remark,
        created_by=hr_scope.user.id,
    )
    session.add(batch)
    await session.flush()
    result = await _recompute_snapshot(session, batch)
    # 服务端默认列（created_at/updated_at）在 INSERT 后被标记过期，
    # 异步会话下响应前必须显式 refresh，否则同步访问触发 MissingGreenlet
    await session.refresh(batch)
    await session.commit()
    data = _batch_response(batch)
    data.update(result)
    return success_response(data=data, message="创建成功", status_code=201)


@router.get("/batches/{batch_id}", summary="厂级培训批次详情")
async def get_batch(
    batch_id: str,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(require_hr_access("hr:training:factory")),
):
    batch = await get_batch_or_404(session, batch_id)
    records = await _list_records(session, batch_id)
    if not hr_scope.is_unrestricted:
        if not hr_scope.scoped_departments:
            raise ForbiddenException("数据范围限制：仅可访问本人相关数据")
        records = [r for r in records if r.department in hr_scope.scoped_departments]
    data = _batch_response(batch)
    data["records"] = [_record_response(r) for r in records]
    return success_response(data=data)


@router.put("/batches/{batch_id}", summary="更新厂级培训批次")
async def update_batch(
    batch_id: str,
    payload: FactoryBatchUpdateBody,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(require_hr_access("hr:training:factory")),
):
    """更新批次；勾选的「全员部门」/发起部门变化后重算名单快照并同步二级记录。"""
    _ensure_batch_manage_scope(hr_scope)
    batch = await get_batch_or_404(session, batch_id)
    updates = payload.model_dump(exclude_unset=True)
    if payload.status and payload.status not in ("进行中", "已完成"):
        raise HTTPException(422, "状态仅支持 进行中/已完成")
    resync = "level1_all_departments" in updates or "initiator_department" in updates
    for field, value in updates.items():
        setattr(batch, field, value)
    await session.flush()
    result = await _recompute_snapshot(session, batch) if resync else {
        "warnings": [], "level2_created": [], "level2_removed": [],
    }
    await session.refresh(batch)  # updated_at 带 onupdate，UPDATE 后过期，响应前显式刷新
    await session.commit()
    data = _batch_response(batch)
    data.update(result)
    return success_response(data=data, message="更新成功")


@router.delete("/batches/{batch_id}", summary="删除厂级培训批次")
async def delete_batch(
    batch_id: str,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(require_hr_access("hr:training:factory")),
):
    _ensure_batch_manage_scope(hr_scope)
    batch = await get_batch_or_404(session, batch_id)
    batch.is_deleted = True
    records = await _list_records(session, batch_id)
    for record in records:
        record.is_deleted = True
        if record.attachment_key:
            cleanup_object(_STORAGE_MODULE, record.attachment_key)
    await session.commit()
    return success_response(message="删除成功")


@router.post("/batches/{batch_id}/roster/refresh", summary="刷新一级名单快照")
async def refresh_batch_roster(
    batch_id: str,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(require_hr_access("hr:training:factory")),
):
    """按当前名单/角色配置重新合成一级名单（保留手动补充），并同步二级记录。"""
    _ensure_batch_manage_scope(hr_scope)
    batch = await get_batch_or_404(session, batch_id)
    result = await _recompute_snapshot(session, batch)
    await session.refresh(batch)  # updated_at 过期列显式刷新（同 update_batch）
    await session.commit()
    data = _batch_response(batch)
    data.update(result)
    return success_response(data=data, message="已按最新名单与角色配置刷新")


@router.put("/batches/{batch_id}/roster/extras", summary="手动补充一级名单人员")
async def set_batch_extras(
    batch_id: str,
    payload: Level1ExtrasBody,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(require_hr_access("hr:training:factory")),
):
    """规则名单之外手动补人（如勾选遗漏部门的关键人员）；保存后并入快照。"""
    _ensure_batch_manage_scope(hr_scope)
    batch = await get_batch_or_404(session, batch_id)
    batch.level1_extras = payload.extras
    await session.flush()
    result = await _recompute_snapshot(session, batch)
    await session.refresh(batch)  # updated_at 过期列显式刷新（同 update_batch）
    await session.commit()
    data = _batch_response(batch)
    data["warnings"] = result["warnings"]
    return success_response(data=data, message="已保存手动补充名单")


@router.get("/batches/{batch_id}/coverage", summary="全厂覆盖核查")
async def get_batch_coverage(
    batch_id: str,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(require_hr_access("hr:training:factory")),
):
    """在职名单对比 一级名单∪各部门二级名单，返回未覆盖人员（漏训点名）。"""
    batch = await get_batch_or_404(session, batch_id)
    coverage = await compute_coverage(session, batch)
    return success_response(data=coverage)


# ─── 二级转训记录 ───


@router.put("/batches/{batch_id}/records/{record_id}", summary="更新二级转训记录")
async def update_record(
    batch_id: str,
    record_id: str,
    payload: FactoryRecordUpdateBody,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(require_hr_access("hr:training:factory")),
):
    """改转训人/日期/名单/状态。转训人应已参加一级培训，不在名单会校验拦截。"""
    batch = await get_batch_or_404(session, batch_id)
    record = await get_record_or_404(session, batch_id, record_id)
    _ensure_record_in_scope(hr_scope, record)
    updates = payload.model_dump(exclude_unset=True)
    if payload.status and payload.status not in ("待转训", "已完成"):
        raise HTTPException(422, "状态仅支持 待转训/已完成")
    if updates.get("trainer_employee_number"):
        level1_numbers = effective_level1_numbers(batch)
        if updates["trainer_employee_number"] not in level1_numbers:
            raise HTTPException(
                422, "转训人须已参加一级培训（不在一级名单中，可先在批次详情手动补充）"
            )
    trainees_dropped = 0
    if updates.get("trainees") is not None:
        # 手动勾选的名单同样保证一人有且仅一次：剔一级成员、按工号去重（前端预过滤后的兜底）
        level1_numbers = effective_level1_numbers(batch)
        seen: set[str] = set()
        cleaned: list[dict] = []
        for t in updates["trainees"] or []:
            number = str(t.get("employee_number") or "").strip()
            if not number or number in level1_numbers or number in seen:
                trainees_dropped += 1
                continue
            seen.add(number)
            cleaned.append({"employee_number": number, "name": str(t.get("name") or "").strip()})
        updates["trainees"] = cleaned
    for field, value in updates.items():
        setattr(record, field, value)
    await session.commit()
    data = _record_response(record)
    data["trainees_dropped"] = trainees_dropped
    return success_response(data=data, message="更新成功")


@router.post("/batches/{batch_id}/records/{record_id}/attachment", summary="上传二级名单附件")
async def upload_record_attachment(
    batch_id: str,
    record_id: str,
    file: UploadFile,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(require_hr_access("hr:training:factory")),
):
    """上传部门转训名单：.xlsx 解析人员（工号优先）并自动去重、剔除一级人员；
    图片/PDF 仅存档，人员需手动勾选。旧版 .xls/.doc 按平台口径拒收。"""
    batch = await get_batch_or_404(session, batch_id)
    record = await get_record_or_404(session, batch_id, record_id)
    _ensure_record_in_scope(hr_scope, record)

    content = await file.read()
    safe_name, extension, mime = _validate_upload_or_422(file.filename, content)

    parse_report: dict = {"entries": [], "errors": [], "excluded": [], "unmatched": []}
    if extension in _XLSX_EXTENSIONS:
        parsed = parse_roster_xlsx(content)
        matched = await match_trainees(
            session,
            department=record.department,
            entries=parsed["entries"],
            level1_numbers=effective_level1_numbers(batch),
        )
        record.trainees = matched["trainees"]
        parse_report = {
            "entries": parsed["entries"],
            "errors": parsed["errors"],
            "excluded": matched["excluded"],
            "unmatched": matched["unmatched"],
        }

    if record.attachment_key:
        cleanup_object(_STORAGE_MODULE, record.attachment_key)
    storage_key = f"{_ATTACHMENT_KEY_PREFIX}/{batch_id}/{record_id}/{uuid.uuid4().hex}.{extension}"
    store_object(_STORAGE_MODULE, storage_key, content, mime)
    record.attachment_key = storage_key
    record.attachment_name = safe_name
    record.attachment_content_type = mime
    record.attachment_size = len(content)
    await session.commit()

    data = _record_response(record)
    data["parse"] = parse_report
    message = "附件已保存"
    if extension in _XLSX_EXTENSIONS:
        message = f"已解析 {len(record.trainees or [])} 人"
        if parse_report["excluded"]:
            message += f"，剔除 {len(parse_report['excluded'])} 人"
        if parse_report["unmatched"]:
            message += f"，未匹配 {len(parse_report['unmatched'])} 人"
    return success_response(data=data, message=message)


@router.get("/batches/{batch_id}/records/{record_id}/attachment", summary="下载二级名单附件")
async def download_record_attachment(
    batch_id: str,
    record_id: str,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(require_hr_access("hr:training:factory")),
):
    record = await get_record_or_404(session, batch_id, record_id)
    _ensure_record_in_scope(hr_scope, record)
    if not record.attachment_key:
        raise HTTPException(404, "该记录没有名单附件")
    obj = read_object(_STORAGE_MODULE, record.attachment_key)
    if not obj:
        raise HTTPException(404, "附件文件丢失，请重新上传")
    data, mime = obj
    return StreamingResponse(
        BytesIO(data),
        media_type=mime,
        headers={
            "Content-Disposition": content_disposition(
                "attachment", record.attachment_name or "名单附件"
            ),
        },
    )


@router.post("/batches/{batch_id}/records/{record_id}/write-ledger", summary="二级名单写入培训台账")
async def write_record_ledgers(
    batch_id: str,
    record_id: str,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(require_hr_access("hr:training:factory")),
):
    """逐人写培训台账（方式=转训，讲师=转训人），同工号+同日期+同主题查重跳过。"""
    batch = await get_batch_or_404(session, batch_id)
    record = await get_record_or_404(session, batch_id, record_id)
    _ensure_record_in_scope(hr_scope, record)
    result = await write_ledgers_for_record(session, batch, record, operator_id=hr_scope.user.id)
    await session.commit()
    message = f"已写入 {result['written']} 条台账记录"
    if result["skipped"]:
        message += f"，{result['skipped']} 条已存在跳过"
    return success_response(data={**_record_response(record), **result}, message=message)
