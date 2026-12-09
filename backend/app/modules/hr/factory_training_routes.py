"""厂级培训两级管理路由：一级批次（含名单快照）+ 各部门二级转训记录。

一级培训 = 发起部门全员 + HR 勾选部门全员 + 一级培训师/部门负责人/安全员，
名单在批次创建时合成快照（可刷新、可手动补充）；
二级培训 = 其余部门由一级培训师转训，参训人员直接从培训人员名单勾选
（服务端按工号去重并剔除一级人员）→ 登记后可生成材料（通知/签到表/评估表）
→ 可一键写入培训台账；覆盖核查点名漏训的人。

权限：管理接口 hr:training:factory（deps._HR_PATH_PERMISSIONS 同步登记）；
只读计算接口（通知页合成一级名单/建议勾选部门）走 hr:training:read。
批次级操作（全厂性质）仅全量数据权限可操作；部门二级记录按数据范围校验。
"""
import logging
import zipfile
from datetime import date as date_type
from io import BytesIO
from urllib.parse import quote

from fastapi import APIRouter, Body, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.exceptions import AppException, ForbiddenException
from app.core.response import success_response
from app.modules.hr.deps import HrAccessContext, require_hr_access
from app.modules.hr.factory_training_materials import (
    build_level2_documents,
    is_registered,
    load_plan_assessment_method,
)
from app.modules.hr.factory_training_service import (
    ROLE_HEAD,
    ROLE_SAFETY,
    ROLE_TRAINER,
    apply_extras,
    compute_coverage,
    compute_level1_roster,
    effective_level1_numbers,
    get_batch_or_404,
    get_record_or_404,
    load_active_profiles,
    merge_extras,
    sync_dept_records,
    write_ledgers_for_record,
)
from app.modules.hr.models import FactoryTrainingBatch, FactoryTrainingDeptRecord
from app.modules.hr.training_department_order import (
    sort_by_training_department,
    sort_training_departments,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/factory-training", tags=["HR-厂级培训"])


# ─── 请求体 ───


class Level1RosterPreviewBody(BaseModel):
    """通知页合成一级名单（不落库）：受训部门选「厂级」时调用。"""

    initiator_department: str = Field(..., description="发起（主办）部门")
    level1_all_departments: list[str] = Field(default_factory=list, description="全员参加一级的部门")
    include_roles: list[str] | None = Field(None, description="带出的角色分类（部门负责人/安全员/一级培训师）；null=全部三类")
    extras: list[dict[str, str]] | None = Field(
        None,
        description="手动补充的一级人员 [{employee_number,name}]；通知页关联培训执行批次后改勾选重算时带上",
    )


class FactoryBatchCreateBody(BaseModel):
    year: int = Field(..., ge=2000, le=2100)
    plan_item_id: str | None = Field(None, max_length=36, description="关联的年度计划明细 ID（厂级计划明细发起执行时必带）")
    include_roles: list[str] | None = Field(None, description="一级名单带出的角色分类；null=全部三类")
    subject: str = Field(..., max_length=256)
    initiator_department: str = Field(..., max_length=128)
    level1_date: date_type | None = None
    level1_all_departments: list[str] = Field(default_factory=list)
    remark: str | None = Field(None, max_length=512)


class FactoryBatchUpdateBody(BaseModel):
    year: int | None = Field(None, ge=2000, le=2100)
    include_roles: list[str] | None = None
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


class EvaluationStatsBody(BaseModel):
    """效果评估表统计（口径同 SOP 全套材料）：不合格恒 0，优秀+合格=参加考核。"""

    actual_count: int = Field(0, ge=0, description="实到人数")
    exam_count: int = Field(0, ge=0, description="参加考核人数")
    excellent_count: int = Field(0, ge=0, description="优秀人数")
    qualified_count: int = Field(0, ge=0, description="合格人数")


class RecordMaterialsBody(BaseModel):
    """单部门生成材料的可选项；不带请求体 = 评估表按默认口径预填（全员实到）。"""

    blank: bool = Field(False, description="True=效果评估表统计区留空（不预填）")
    evaluation_stats: EvaluationStatsBody | None = Field(
        None, description="评估表统计；缺省按默认口径预填"
    )


class BatchMaterialsBody(BaseModel):
    """整批打包的可选项；不带请求体 = 各部门评估表按默认口径预填。"""

    blank: bool = Field(False, description="True=所有部门的效果评估表统计区留空")
    evaluation_stats: dict[str, EvaluationStatsBody] | None = Field(
        None, description="按部门名给统计；没给的部门按默认口径预填"
    )


# ─── 工具 ───


_KNOWN_ROLES = {ROLE_HEAD, ROLE_SAFETY, ROLE_TRAINER}


def _normalize_include_roles(roles: list[str] | None) -> list[str] | None:
    """角色分类取值收敛到已知三类；None 原样返回（=默认全部）。未知值忽略。"""
    if roles is None:
        return None
    return [r for r in roles if r in _KNOWN_ROLES]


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
        "level1_include_roles": batch.level1_include_roles or [ROLE_HEAD, ROLE_SAFETY, ROLE_TRAINER],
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
    # 各部门二级记录按培训系统的部门顺序排
    return sort_by_training_department(records, key=lambda r: r.department)


async def _recompute_snapshot(session: AsyncSession, batch: FactoryTrainingBatch) -> dict:
    """按当前名单/角色配置重算一级名单快照（并入手动补充），同步二级记录。"""
    roster_result = await compute_level1_roster(
        session,
        initiator_department=batch.initiator_department,
        level1_all_departments=batch.level1_all_departments or [],
        include_roles=batch.level1_include_roles,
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


# ─── 只读计算接口（通知页复用） ───


@router.get("/suggest-level1-departments", summary="建议全员参加一级培训的部门")
async def suggest_level1_departments(
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(require_hr_access("hr:training:read")),
):
    """无在职一级培训师的部门（无法开展二级转训），作发起时的预勾建议。

    departments 是培训人员名单上的体现部门清单（有可出席人员的部门）：一级名单
    按体现部门取人，发起部门/全员部门的下拉选项取它而不是部门表——名单里没有的
    部门名（新旧组织架构并存时常见）选了带不出人。
    """
    result = await compute_level1_roster(
        session, initiator_department="", level1_all_departments=[]
    )
    return success_response(data={
        "departments": sort_training_departments(result["dept_plan"]),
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
    + 一级培训师/部门负责人/安全员，按工号去重（一人身兼数职只算一次）；
    带 extras 时并入手动补充人员，名单口径与培训执行批次快照一致。"""
    result = await compute_level1_roster(
        session,
        initiator_department=payload.initiator_department,
        level1_all_departments=payload.level1_all_departments,
        include_roles=_normalize_include_roles(payload.include_roles),
    )
    result = await merge_extras(session, result, payload.extras)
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
        level1_include_roles=_normalize_include_roles(payload.include_roles),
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
    if updates.get("include_roles") is not None:
        updates["include_roles"] = _normalize_include_roles(updates["include_roles"])
    resync = (
        "level1_all_departments" in updates
        or "initiator_department" in updates
        or "include_roles" in updates
    )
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


# ─── 二级转训材料 ───


def _safe_filename(text: str, limit: int = 40) -> str:
    """zip 文件名里的主题/部门：去掉文件名不允许的字符并限长。"""
    cleaned = "".join("_" if ch in '\\/:*?"<>|\r\n\t' else ch for ch in text).strip(" .")
    return cleaned[:limit] or "未命名"


def _zip_response(buf: BytesIO, filename: str) -> StreamingResponse:
    buf.seek(0)
    return StreamingResponse(
        buf,
        media_type="application/zip",
        headers={"Content-Disposition": f"attachment; filename*=utf-8''{quote(filename)}"},
    )


def _resolve_stats(blank: bool, provided: EvaluationStatsBody | None) -> dict | None:
    """评估表统计取值：留空 → {}；调用方给了统计 → 字典；否则 None（按默认口径全员实到预填）。"""
    if blank:
        return {}
    return provided.model_dump() if provided is not None else None


@router.post("/batches/{batch_id}/materials", summary="打包全部二级转训材料")
async def export_batch_materials(
    batch_id: str,
    payload: BatchMaterialsBody | None = Body(default=None),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(require_hr_access("hr:training:factory")),
):
    """已登记（转训日期+参训名单）的部门各出一套 培训通知+签到表+效果评估表，按部门分文件夹打包 zip；
    未登记的部门跳过。评估表默认按全员实到预填统计（优秀 20%~60% 随机、其余合格），可按部门传入
    改过的统计或整体留空。整批打包是全厂名单，仅全量数据权限可操作。"""
    _ensure_batch_manage_scope(hr_scope)
    batch = await get_batch_or_404(session, batch_id)
    records = [r for r in await _list_records(session, batch_id) if is_registered(r)]
    if not records:
        raise AppException(
            status_code=422,
            message="没有已登记的二级转训记录：请先在各部门「登记」里填写转训日期并勾选参训名单",
        )
    assessment_method = await load_plan_assessment_method(session, batch.plan_item_id)
    stats_by_dept = (payload.evaluation_stats if payload else None) or {}
    buf = BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for record in records:
            documents = await build_level2_documents(
                session,
                batch,
                record,
                assessment_method,
                _resolve_stats(bool(payload and payload.blank), stats_by_dept.get(record.department)),
            )
            for filename, data in documents:
                zf.writestr(f"{record.department}/{filename}", data)
    return _zip_response(
        buf,
        f"二级转训材料_{_safe_filename(batch.subject)}_"
        f"{date_type.today().strftime('%Y%m%d')}.zip",
    )


@router.post("/batches/{batch_id}/records/{record_id}/materials", summary="生成单个部门的二级转训材料")
async def export_record_materials(
    batch_id: str,
    record_id: str,
    payload: RecordMaterialsBody | None = Body(default=None),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(require_hr_access("hr:training:factory")),
):
    """一个部门的 培训通知+签到表+效果评估表 打包成 zip（根目录三份）；须先登记转训日期与参训名单。
    评估表默认按全员实到预填统计，可传入改过的统计或留空。"""
    batch = await get_batch_or_404(session, batch_id)
    record = await get_record_or_404(session, batch_id, record_id)
    _ensure_record_in_scope(hr_scope, record)
    if not is_registered(record):
        raise AppException(
            status_code=422,
            message=f"「{record.department}」还没有登记二级转训：请先填写转训日期并勾选参训名单",
        )
    assessment_method = await load_plan_assessment_method(session, batch.plan_item_id)
    buf = BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for filename, data in await build_level2_documents(
            session,
            batch,
            record,
            assessment_method,
            _resolve_stats(
                bool(payload and payload.blank), payload.evaluation_stats if payload else None
            ),
        ):
            zf.writestr(filename, data)
    return _zip_response(
        buf,
        f"二级转训材料_{_safe_filename(record.department)}_{record.training_date}.zip",
    )
