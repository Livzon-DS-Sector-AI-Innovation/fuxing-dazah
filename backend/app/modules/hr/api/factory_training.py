"""厂级培训两级管理路由：一级批次（含名单快照）+ 各部门二级转训记录。

一级培训 = 发起部门全员 + HR 勾选部门全员 + 一级培训师/部门负责人/安全员，
名单在批次创建时合成快照（可刷新、可手动补充）；授课人不是学员，不进名单；
二级培训 = 其余部门由参加一级培训的角色人转训（默认即该部门二级培训师），
参训人员直接从培训人员名单勾选（服务端按工号去重并剔除一级人员与授课人）
→ 登记后可生成材料（通知/签到表/评估表）→ 可一键写入培训台账；
一级培训同样可以一键生成一整套材料；覆盖核查点名漏训的人；
转训任务可按部门汇总，飞书通知各部门培训管理员。

权限（2026-12-09 起与 SOP 培训同一套口径，deps._HR_PATH_PERMISSIONS 同步登记）：
查看 = 培训查看、生成材料 = 培训文档、其余操作 = 培训管理；
单独的厂级培训权限（hr:training:factory）对全部接口照常有效。
此前所有接口只认 hr:training:factory，而这个权限码默认只有超管有，其他人打开页面直接 403。
数据范围（2026-12-10）：厂级培训对培训管理员开放——看和出材料（一级材料 / 各部门二级材料）不卡范围；
发起执行、改场次、调一级名单、选题，有部门范围就能做；二级转训登记、写台账按部门范围校验；
删除场次、通知各部门培训管理员转训会波及全厂，仅全量数据权限可操作。
"""
import logging
import zipfile
from datetime import date as date_type
from io import BytesIO
from typing import Any
from urllib.parse import quote

from fastapi import APIRouter, Body, Depends, HTTPException, Query
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.exceptions import AppException, ForbiddenException
from app.core.response import success_response
from app.modules.hr.deps import HrAccessContext, require_hr_access
from app.modules.hr.models import (
    FactoryTrainingBatch,
    FactoryTrainingDeptRecord,
    QuestionBank,
)
from app.modules.hr.service.assessment_questions import (
    normalize_question,
    normalize_questions,
    question_text,
)
from app.modules.hr.service.factory_training import (
    ROLE_HEAD,
    ROLE_SAFETY,
    ROLE_TRAINER,
    apply_exclusions_to_batch,
    apply_manual_adjustments,
    batch_lecturers,
    batch_trainees,
    compute_coverage,
    compute_level1_roster,
    effective_level1_numbers,
    get_batch_or_404,
    get_record_or_404,
    is_lecturer_row,
    load_active_profiles,
    non_trainee_numbers,
    normalize_exclusions,
    normalize_trainers,
    resolve_lecturers,
    resolve_trainer_text,
    sync_dept_records,
    write_ledgers_for_record,
)
from app.modules.hr.service.factory_training_materials import (
    batch_questions,
    build_level1_documents,
    build_level2_documents,
    is_registered,
    load_plan_assessment_method,
    resolve_assessment_method,
    resolve_training_method,
)
from app.modules.hr.service.factory_training_notify import (
    preview_cascade_notify,
    send_cascade_notify,
)
from app.modules.hr.service.training_department_order import (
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
    exclusions: list[dict[str, Any]] | None = Field(
        None,
        description="手动移出的一级人员 [{employee_number,name,roles,reasons}]；通知页关联培训执行批次后改勾选重算时带上",
    )
    trainer_text: str | None = Field(None, max_length=256, description="授课人（培训师文本）；名单里的授课人不进一级名单")


class FactoryBatchCreateBody(BaseModel):
    year: int = Field(..., ge=2000, le=2100)
    plan_item_id: str | None = Field(None, max_length=36, description="关联的年度计划明细 ID（厂级计划明细发起执行时必带）")
    include_roles: list[str] | None = Field(None, description="一级名单带出的角色分类；null=全部三类")
    subject: str = Field(..., max_length=256)
    trainer_text: str | None = Field(
        None,
        max_length=256,
        description="培训师（授课人）：缺省取年度计划明细的「培训师」列，传空串表示这场没有授课人",
    )
    initiator_department: str = Field(..., max_length=128)
    level1_date: date_type | None = None
    level1_all_departments: list[str] = Field(default_factory=list)
    remark: str | None = Field(None, max_length=512)


class FactoryBatchUpdateBody(BaseModel):
    year: int | None = Field(None, ge=2000, le=2100)
    include_roles: list[str] | None = None
    subject: str | None = Field(None, max_length=256)
    trainer_text: str | None = Field(
        None, max_length=256, description="培训师（授课人）；变化后重算名单快照"
    )
    initiator_department: str | None = Field(None, max_length=128)
    level1_date: date_type | None = None
    level1_all_departments: list[str] | None = None
    status: str | None = Field(None, max_length=16)
    remark: str | None = Field(None, max_length=512)
    assessment_method: str | None = Field(
        None,
        max_length=16,
        description="这场培训实际的考核方式：问答 / 笔试 / 空串（不出考核材料）；传 null = 回到跟随年度计划",
    )


class Level1ExtrasBody(BaseModel):
    extras: list[dict[str, str]] = Field(default_factory=list, description="[{employee_number,name}]")


class Level1ExclusionsBody(BaseModel):
    # 一行就是名单里那一行：roles / reasons 是列表，留着给「已移出」列表展示
    exclusions: list[dict[str, Any]] = Field(
        default_factory=list,
        description="手动移出的一级人员 [{employee_number,name,department,roles,reasons}]，传全量名单",
    )


class BatchQuestionsBody(BaseModel):
    """批次的考核题目（一级材料与考核矩阵共用的一套题）。"""

    questions: list[dict[str, Any]] = Field(
        default_factory=list,
        description="[{type,question,options,answer,score,source}]；题干为空的行丢弃，传空列表=清除",
    )


class RecordQuestionsBody(BaseModel):
    """一个部门二级转训的考核题目（按部门存）。

    questions 传列表 = 存这个部门自己的那套（空列表 = 明确清空，考题区空白手写/不出试卷）；
    不传（null）= 回到用批次（一级）那套。生成二级材料时没自选的部门用批次那套题。
    """

    questions: list[dict[str, Any]] | None = Field(
        None,
        description="null=回到跟随批次那套；列表=存这套（题干为空的行丢弃，空列表=明确清空）",
    )


class FactoryRecordUpdateBody(BaseModel):
    trainers: list[dict[str, str]] | None = Field(
        None,
        description="二级培训师 [{employee_number,name,role}]，须已参加一级培训；传空列表=清除",
    )
    # 兼容旧前端的单人写法：只传工号时同步进培训师列表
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


def _ensure_batch_manage_scope(hr_scope: HrAccessContext, *, factory_wide: bool = False) -> None:
    """厂级培训的批次级操作谁能做。

    厂级培训对培训管理员开放（2026-12-10 用户口径：培训管理员要能发起厂级培训、调整一级名单）：
    受限范围只要解析得出部门就能做——本部门始终算，授权部门要这条授权勾了「厂级培训」才算；
    仅本人范围的账号没有可归属的部门，做不了。
    factory_wide=True 的是会波及全厂的动作（删除场次、通知各部门培训管理员转训），仍只开放给全量数据权限。
    """
    if hr_scope.is_unrestricted:
        return
    if factory_wide:
        raise ForbiddenException("这一步会影响全厂，仅全量数据权限可操作")
    if not hr_scope.scoped_departments:
        raise ForbiddenException("数据范围限制：仅可访问本人相关数据")


def _ensure_record_in_scope(hr_scope: HrAccessContext, record: FactoryTrainingDeptRecord) -> None:
    """二级转训记录按部门归属校验数据范围，越界抛 403。"""
    if hr_scope.is_unrestricted:
        return
    if not hr_scope.scoped_departments:
        raise ForbiddenException("数据范围限制：仅可访问本人相关数据")
    if record.department not in hr_scope.scoped_departments:
        raise ForbiddenException(f"数据范围限制：仅可操作授权部门记录（{record.department}）")


async def _batch_response(session: AsyncSession, batch: FactoryTrainingBatch) -> dict[str, Any]:
    # 材料上写的考核方式：批次上改过用改的（空串=不出考核材料），没改过跟随年度计划明细
    method, method_source = await resolve_assessment_method(session, batch)
    return {
        "id": str(batch.id),
        "year": batch.year,
        "plan_item_id": batch.plan_item_id,
        "subject": batch.subject,
        "trainer_text": await resolve_trainer_text(session, batch),
        "initiator_department": batch.initiator_department,
        "level1_date": batch.level1_date.isoformat() if batch.level1_date else None,
        "level1_all_departments": batch.level1_all_departments or [],
        "level1_include_roles": batch.level1_include_roles or [ROLE_HEAD, ROLE_SAFETY, ROLE_TRAINER],
        # 对外的名单只有学员；授课人单独给（不是学员，二级名单也不带出他）
        "level1_roster": await batch_trainees(session, batch),
        "level1_meta": batch.level1_meta or {},
        "level1_extras": batch.level1_extras or [],
        # 手动移出的人：不在一级名单里，刷新名单也不会回来，可恢复
        "level1_exclusions": batch.level1_exclusions or [],
        "lecturers": await batch_lecturers(session, batch),
        "assessment_method_override": batch.assessment_method,
        "plan_assessment_method": await load_plan_assessment_method(session, batch.plan_item_id),
        "assessment_method": method,
        "assessment_method_source": method_source,
        "assessment_questions": batch.assessment_questions or [],
        "status": batch.status,
        "remark": batch.remark,
        "created_at": batch.created_at.isoformat() if batch.created_at else None,
        "updated_at": batch.updated_at.isoformat() if batch.updated_at else None,
    }


def _record_response(record: FactoryTrainingDeptRecord) -> dict[str, Any]:
    trainers = normalize_trainers(record.trainers)
    if not trainers and record.trainer_employee_number:
        # 旧数据只有单人的转训人两列
        trainers = [{
            "employee_number": record.trainer_employee_number,
            "name": record.trainer_name or "",
            "role": "",
        }]
    return {
        "id": str(record.id),
        "batch_id": str(record.batch_id),
        "department": record.department,
        "trainer_employee_number": record.trainer_employee_number,
        "trainer_name": record.trainer_name,
        "trainers": trainers,
        "training_date": record.training_date.isoformat() if record.training_date else None,
        "trainees": record.trainees or [],
        "status": record.status,
        # 这个部门自己选的考核题目（null=用批次那套，空列表=明确清空）；二级材料生成时定
        "assessment_questions": record.assessment_questions,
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


async def _recompute_snapshot(session: AsyncSession, batch: FactoryTrainingBatch) -> dict[str, Any]:
    """按当前名单/角色配置重算一级名单快照（并入手动补充、剔除手动移出，授课人打标记），同步二级记录。"""
    trainer_text = await resolve_trainer_text(session, batch)
    lecturers, lecturer_warnings = await resolve_lecturers(session, trainer_text)
    previous_roster = batch.level1_roster or []
    roster_result = await compute_level1_roster(
        session,
        initiator_department=batch.initiator_department,
        level1_all_departments=batch.level1_all_departments or [],
        include_roles=batch.level1_include_roles,
        lecturer_numbers={item["employee_number"] for item in lecturers},
    )
    # 手动调整：并入手动补充、剔除手动移出；部门两级归属按调整后的名单重算
    roster_result = await apply_manual_adjustments(
        session,
        roster_result,
        exclusions=batch.level1_exclusions or [],
        extras=batch.level1_extras or [],
    )
    warnings = [*roster_result["warnings"], *lecturer_warnings]
    if batch.trainer_text is None and trainer_text:
        batch.trainer_text = trainer_text  # 加这一列之前发起的批次：回填，之后不再依赖计划明细
    batch.level1_roster = roster_result["rows"]
    batch.level1_meta = {
        "warnings": warnings,
        "dept_plan": roster_result["dept_plan"],
        "lecturers": lecturers,
    }
    sync_result = await sync_dept_records(
        session, batch, roster_result, previous_roster=previous_roster
    )
    return {
        "warnings": warnings,
        "level2_created": sync_result["created"],
        "level2_removed": sync_result["removed"],
    }


# ─── 只读计算接口（通知页复用） ───


@router.get("/suggest-level1-departments", summary="建议全员参加一级培训的部门")
async def suggest_level1_departments(
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(require_hr_access("hr:training:read", "hr:training:factory")),
) -> JSONResponse:
    """没有角色人参加一级培训的部门（开展不了二级转训），作发起时的预勾建议。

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
    hr_scope: HrAccessContext = Depends(require_hr_access("hr:training:read", "hr:training:factory")),
) -> JSONResponse:
    """培训通知页受训部门选「厂级」时的应出席名单：发起部门全员 + 勾选部门全员
    + 一级培训师/部门负责人/安全员，按工号去重（一人身兼数职只算一次）；
    授课人（讲课的人不是学员）不进 rows、单独在 lecturers 里给出；
    带 extras / exclusions 时并入手动补充、剔除手动移出，名单口径与培训执行批次快照一致。"""
    lecturers, lecturer_warnings = await resolve_lecturers(session, payload.trainer_text)
    result = await compute_level1_roster(
        session,
        initiator_department=payload.initiator_department,
        level1_all_departments=payload.level1_all_departments,
        include_roles=_normalize_include_roles(payload.include_roles),
        lecturer_numbers={item["employee_number"] for item in lecturers},
    )
    # 手动调整在含授课人的完整名单上做：授课人同时是本部门角色人时，照常算该部门的二级培训师
    result = await apply_manual_adjustments(
        session, result, exclusions=payload.exclusions, extras=payload.extras
    )
    result["warnings"] = [*result["warnings"], *lecturer_warnings]
    # 对外只给学员名单，授课人单独给（口径同培训执行批次）
    result["rows"] = [row for row in result["rows"] if not is_lecturer_row(row)]
    result["lecturers"] = lecturers
    return success_response(data=result)


# ─── 批次 ───


@router.get("/batches", summary="厂级培训批次列表")
async def list_batches(
    year: int | None = Query(None),
    plan_item_id: str | None = Query(None),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(require_hr_access("hr:training:read", "hr:training:factory")),
) -> JSONResponse:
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
        item = await _batch_response(session, batch)
        records = await _list_records(session, str(batch.id))
        item["level2_total"] = len(records)
        item["level2_done"] = sum(1 for r in records if r.status == "已完成")
        item["level1_count"] = len(item["level1_roster"])  # 学员数，不含授课人
        items.append(item)
    return success_response(data=items)


@router.post("/batches", summary="创建厂级培训批次", status_code=201)
async def create_batch(
    payload: FactoryBatchCreateBody,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(require_hr_access("hr:training:manage", "hr:training:factory")),
) -> JSONResponse:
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
        # 原样存（空串=明确没有授课人，不能再回落到计划明细）
        trainer_text=payload.trainer_text,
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
    data = await _batch_response(session, batch)
    data.update(result)
    return success_response(data=data, message="创建成功", status_code=201)


def _records_in_scope(
    hr_scope: HrAccessContext, records: list[FactoryTrainingDeptRecord],
) -> list[FactoryTrainingDeptRecord]:
    """二级记录按部门范围过滤（记录里带参训名单）：受限用户只拿得到授权部门的，全量范围原样返回。"""
    if hr_scope.is_unrestricted:
        return records
    return [r for r in records if r.department in hr_scope.scoped_departments]


async def _batch_detail_response(
    session: AsyncSession, batch: FactoryTrainingBatch, hr_scope: HrAccessContext,
) -> dict[str, Any]:
    """批次 + 当前用户看得到的各部门二级记录，和详情接口同一个形状。

    「改批次 / 刷新名单 / 补人 / 移出 / 存题目」这些写接口都返回它：前端拿到返回会直接替换页面上的批次，
    不带 records 的话「二级转训登记」页签会空到重新进入为止。批次级操作 2026-12-10 起对培训管理员开放，
    记录与详情接口同一口径按部门过滤——否则刷新一下名单，页签里就带出别的部门的参训名单。
    """
    data = await _batch_response(session, batch)
    records = _records_in_scope(hr_scope, await _list_records(session, str(batch.id)))
    data["records"] = [_record_response(r) for r in records]
    return data


@router.get("/batches/{batch_id}", summary="厂级培训批次详情")
async def get_batch(
    batch_id: str,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(require_hr_access("hr:training:read", "hr:training:factory")),
) -> JSONResponse:
    batch = await get_batch_or_404(session, batch_id)
    records = await _list_records(session, batch_id)
    if not hr_scope.is_unrestricted and not hr_scope.scoped_departments:
        raise ForbiddenException("数据范围限制：仅可访问本人相关数据")
    data = await _batch_response(session, batch)
    records = _records_in_scope(hr_scope, records)
    data["records"] = [_record_response(r) for r in records]
    return success_response(data=data)


@router.put("/batches/{batch_id}", summary="更新厂级培训批次")
async def update_batch(
    batch_id: str,
    payload: FactoryBatchUpdateBody,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(require_hr_access("hr:training:manage", "hr:training:factory")),
) -> JSONResponse:
    """更新批次；勾选的「全员部门」/发起部门/授课人变化后重算名单快照并同步二级记录。"""
    _ensure_batch_manage_scope(hr_scope)
    batch = await get_batch_or_404(session, batch_id)
    updates = payload.model_dump(exclude_unset=True)
    if payload.status and payload.status not in ("进行中", "已完成"):
        raise HTTPException(422, "状态仅支持 进行中/已完成")
    if "assessment_method" in updates and updates["assessment_method"] not in (None, "", "问答", "笔试"):
        raise HTTPException(422, "考核方式仅支持 问答 / 笔试 / 不出考核材料")
    if "include_roles" in updates:
        # 请求字段叫 include_roles，列名是 level1_include_roles：直接 setattr 会写到
        # 一个不存在的属性上，勾选的角色类别一直改不动
        updates["level1_include_roles"] = _normalize_include_roles(updates.pop("include_roles"))
    resync = (
        "level1_all_departments" in updates
        or "initiator_department" in updates
        or "level1_include_roles" in updates
        or "trainer_text" in updates
    )
    for field, value in updates.items():
        setattr(batch, field, value)
    await session.flush()
    result = await _recompute_snapshot(session, batch) if resync else {
        "warnings": [], "level2_created": [], "level2_removed": [],
    }
    await session.refresh(batch)  # updated_at 带 onupdate，UPDATE 后过期，响应前显式刷新
    await session.commit()
    data = await _batch_detail_response(session, batch, hr_scope)
    data.update(result)
    return success_response(data=data, message="更新成功")


@router.delete("/batches/{batch_id}", summary="删除厂级培训批次")
async def delete_batch(
    batch_id: str,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(require_hr_access("hr:training:manage", "hr:training:factory")),
) -> JSONResponse:
    _ensure_batch_manage_scope(hr_scope, factory_wide=True)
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
    hr_scope: HrAccessContext = Depends(require_hr_access("hr:training:manage", "hr:training:factory")),
) -> JSONResponse:
    """按当前名单/角色配置重新合成一级名单（保留手动补充），并同步二级记录。"""
    _ensure_batch_manage_scope(hr_scope)
    batch = await get_batch_or_404(session, batch_id)
    result = await _recompute_snapshot(session, batch)
    await session.refresh(batch)  # updated_at 过期列显式刷新（同 update_batch）
    await session.commit()
    data = await _batch_detail_response(session, batch, hr_scope)
    data.update(result)
    return success_response(data=data, message="已按最新名单与角色配置刷新")


@router.put("/batches/{batch_id}/roster/extras", summary="手动补充一级名单人员")
async def set_batch_extras(
    batch_id: str,
    payload: Level1ExtrasBody,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(require_hr_access("hr:training:manage", "hr:training:factory")),
) -> JSONResponse:
    """规则名单之外手动补人（如勾选遗漏部门的关键人员）；保存后并入快照。"""
    _ensure_batch_manage_scope(hr_scope)
    batch = await get_batch_or_404(session, batch_id)
    batch.level1_extras = payload.extras
    # 补进来 = 这个人要参加：之前移出过的不再算移出（两个名单互斥，以最后一次操作为准）
    added = {str(e.get("employee_number") or "").strip() for e in payload.extras} - {""}
    if added:
        batch.level1_exclusions = [
            x for x in batch.level1_exclusions or []
            if str(x.get("employee_number") or "") not in added
        ]
    await session.flush()
    result = await _recompute_snapshot(session, batch)
    await session.refresh(batch)  # updated_at 过期列显式刷新（同 update_batch）
    await session.commit()
    data = await _batch_detail_response(session, batch, hr_scope)
    data["warnings"] = result["warnings"]
    return success_response(data=data, message="已保存手动补充名单")


@router.put("/batches/{batch_id}/roster/exclusions", summary="移出一级名单人员")
async def set_batch_exclusions(
    batch_id: str,
    payload: Level1ExclusionsBody,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(require_hr_access("hr:training:manage", "hr:training:factory")),
) -> JSONResponse:
    """把这场培训不需要的人移出一级名单（规则带进来的、手动补的都可以移）；传全量移出名单。

    移出的人不进一级名单和一级材料，刷新名单也不会回来，可随时恢复（恢复 = 下一次保存时不带他）；
    被移出的角色人不再是所在部门的二级培训师，保存后二级记录跟着重算。移出与手动补充互斥：
    手动补的人移出后记为「原本是手动补的」，恢复时补回手动补充。"""
    _ensure_batch_manage_scope(hr_scope)
    batch = await get_batch_or_404(session, batch_id)
    exclusions = normalize_exclusions(payload.exclusions)
    missing = [x for x in exclusions if not x["name"]]
    if missing:
        profiles = {p.employee_number: p for p in await load_active_profiles(session)}
        for item in exclusions:
            profile = profiles.get(item["employee_number"])
            if not item["name"] and profile:
                item["name"] = profile.name
    apply_exclusions_to_batch(batch, exclusions)
    await session.flush()
    result = await _recompute_snapshot(session, batch)
    await session.refresh(batch)
    await session.commit()
    data = await _batch_detail_response(session, batch, hr_scope)
    data["warnings"] = result["warnings"]
    return success_response(data=data, message=f"已移出 {len(exclusions)} 人")


@router.put("/batches/{batch_id}/questions", summary="保存这场培训的考核题目")
async def set_batch_questions(
    batch_id: str,
    payload: BatchQuestionsBody,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(require_hr_access("hr:training:manage", "hr:training:factory")),
) -> JSONResponse:
    """保存考核题目（一级材料的考核材料与考核矩阵共用这套题）；传全量题目，空列表=清除。"""
    _ensure_batch_manage_scope(hr_scope)
    batch = await get_batch_or_404(session, batch_id)
    batch.assessment_questions = normalize_questions(payload.questions)
    await session.flush()
    await session.refresh(batch)
    await session.commit()
    return success_response(
        data=await _batch_detail_response(session, batch, hr_scope), message="考核题目已保存"
    )


@router.get("/batches/{batch_id}/question-pool", summary="二级转训可选的题目池")
async def get_batch_question_pool(
    batch_id: str,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(require_hr_access("hr:training:read", "hr:training:factory")),
) -> JSONResponse:
    """二级转训选题的题目池（12-10 用户口径：二级只能选一级培训生成的题库）：

    - 批次上存的那套题（一级材料印的就是它）；
    - 题库里按这场培训的培训主题归档的题（一级生成时存题库按主题/编号关联，这里按主题取回）。
    其他题库的题目不进这个池。题目重复时批次那套优先。看得到这场培训就能取池（同批次详情）。"""
    batch = await get_batch_or_404(session, batch_id)
    pool: dict[str, dict[str, Any]] = {}
    for q in batch_questions(batch):
        pool.setdefault(question_text(q), q)
    rows = (
        await session.execute(
            select(QuestionBank).where(
                QuestionBank.is_deleted == False,  # noqa: E712
                QuestionBank.subject == (batch.subject or "").strip(),
            ).order_by(QuestionBank.usage_count.desc(), QuestionBank.id)
        )
    ).scalars().all()
    for row in rows:
        bank_question = normalize_question({
            "question": row.question,
            "answer": row.answer or "",
            "score": row.score,
            "source": row.source or "题库",
            "file_no": row.file_no,
        })
        if bank_question:
            pool.setdefault(question_text(bank_question), bank_question)
    return success_response(data={
        "subject": batch.subject,
        "questions": list(pool.values()),
    })


@router.get("/batches/{batch_id}/coverage", summary="全厂覆盖核查")
async def get_batch_coverage(
    batch_id: str,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(require_hr_access("hr:training:read", "hr:training:factory")),
) -> JSONResponse:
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
    hr_scope: HrAccessContext = Depends(require_hr_access("hr:training:manage", "hr:training:factory")),
) -> JSONResponse:
    """改二级培训师/转训日期/名单/状态。二级培训师须已参加一级培训，不在名单会校验拦截；
    名单里已在一级或属于授课人的人被服务端剔除。"""
    batch = await get_batch_or_404(session, batch_id)
    record = await get_record_or_404(session, batch_id, record_id)
    _ensure_record_in_scope(hr_scope, record)
    updates = payload.model_dump(exclude_unset=True)
    if payload.status and payload.status not in ("待转训", "已完成"):
        raise HTTPException(422, "状态仅支持 待转训/已完成")
    level1_numbers = effective_level1_numbers(batch)
    roster_names = {
        str(row.get("employee_number") or ""): str(row.get("name") or "")
        for row in batch.level1_roster or []
    }
    if payload.trainers is not None:
        trainers = normalize_trainers(payload.trainers)
        if any(t["employee_number"] not in level1_numbers for t in trainers):
            raise HTTPException(
                422, "二级培训师须已参加一级培训（不在一级名单中，可先在批次详情手动补充）"
            )
        for trainer in trainers:
            trainer["name"] = trainer["name"] or roster_names.get(trainer["employee_number"], "")
        updates["trainers"] = trainers
        updates["trainer_employee_number"] = trainers[0]["employee_number"] if trainers else None
        updates["trainer_name"] = trainers[0]["name"] if trainers else None
    elif updates.get("trainer_employee_number"):
        if updates["trainer_employee_number"] not in level1_numbers:
            raise HTTPException(
                422, "转训人须已参加一级培训（不在一级名单中，可先在批次详情手动补充）"
            )
        updates["trainers"] = [{
            "employee_number": updates["trainer_employee_number"],
            "name": roster_names.get(updates["trainer_employee_number"], ""),
            "role": "",
        }]
        updates["trainer_name"] = updates["trainers"][0]["name"] or updates.get("trainer_name")
    trainees_dropped = 0
    if updates.get("trainees") is not None:
        # 手动勾选的名单同样保证一人有且仅一次：剔一级成员与授课人、按工号去重（前端预过滤后的兜底）
        excluded = await non_trainee_numbers(session, batch)
        seen: set[str] = set()
        cleaned: list[dict[str, Any]] = []
        for t in updates["trainees"] or []:
            number = str(t.get("employee_number") or "").strip()
            if not number or number in excluded or number in seen:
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


@router.put("/batches/{batch_id}/records/{record_id}/questions", summary="保存这个部门的考核题目")
async def set_record_questions(
    batch_id: str,
    record_id: str,
    payload: RecordQuestionsBody,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(require_hr_access("hr:training:manage", "hr:training:factory")),
) -> JSONResponse:
    """二级转训的考核题目按部门存：这个部门自己选过用自己的，没选过用批次（一级）那套。

    questions 传列表 = 存这套（空列表 = 明确清空，问答考题区空白手写、笔试不出试卷）；
    不传（null）= 回到用批次那套。二级转训考的是同一场培训的内容，大多数部门不用动。
    权限与二级登记同一口径：按部门范围校验，越界 403。"""
    batch = await get_batch_or_404(session, batch_id)
    record = await get_record_or_404(session, batch_id, record_id)
    _ensure_record_in_scope(hr_scope, record)
    record.assessment_questions = (
        None if payload.questions is None else normalize_questions(payload.questions)
    )
    await session.flush()
    await session.refresh(record)  # updated_at 过期列显式刷新（同 update_record 流程）
    await session.commit()
    return success_response(
        data=await _batch_detail_response(session, batch, hr_scope), message="考核题目已保存"
    )


@router.post("/batches/{batch_id}/records/{record_id}/write-ledger", summary="二级名单写入培训台账")
async def write_record_ledgers(
    batch_id: str,
    record_id: str,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(require_hr_access("hr:training:manage", "hr:training:factory")),
) -> JSONResponse:
    """逐人写培训台账（方式取年度计划明细的培训方式、与二级材料同口径，讲师=该部门二级培训师），
    同工号+同日期+同主题查重跳过。"""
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


def _resolve_stats(blank: bool, provided: EvaluationStatsBody | None) -> dict[str, Any] | None:
    """评估表统计取值：留空 → {}；调用方给了统计 → 字典；否则 None（按默认口径全员实到预填）。"""
    if blank:
        return {}
    return provided.model_dump() if provided is not None else None


@router.post("/batches/{batch_id}/materials", summary="打包全部二级转训材料")
async def export_batch_materials(
    batch_id: str,
    payload: BatchMaterialsBody | None = Body(default=None),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(require_hr_access("hr:training:document", "hr:training:factory")),
) -> StreamingResponse:
    """已登记（转训日期+参训名单）的部门各出一套材料，按部门分文件夹打包 zip；未登记的部门跳过。
    每套 = 培训通知+签到表+效果评估表，外加按考核方式出的考核材料（问答→问答实操记录表、
    笔试→试卷+参考答案，题目这个部门自己选过用自己那套、没选过用批次那套）。评估表默认按
    全员实到预填统计（优秀 20%~60% 随机、其余合格），可按部门传入改过的统计或整体留空。
    出材料不算改动、不卡数据范围：看得到这场培训就能下（含各部门的二级材料）。"""
    batch = await get_batch_or_404(session, batch_id)
    records = [r for r in await _list_records(session, batch_id) if is_registered(r)]
    if not records:
        raise AppException(
            status_code=422,
            message="没有已登记的二级转训记录：请先在各部门「登记」里填写转训日期并勾选参训名单",
        )
    # 考核方式：批次上改过（这场实际怎么考）用改的，没改过取年度计划明细——与一级材料同一口径
    # 培训方式：直接取年度计划明细，与一级材料同一写法（12-10 用户：自学就写自学，不再写「转训」）
    assessment_method, _ = await resolve_assessment_method(session, batch)
    training_method = await resolve_training_method(session, batch)
    stats_by_dept = (payload.evaluation_stats if payload else None) or {}
    buf = BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for record in records:
            documents = await build_level2_documents(
                session,
                batch,
                record,
                assessment_method,
                training_method,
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
    hr_scope: HrAccessContext = Depends(require_hr_access("hr:training:document", "hr:training:factory")),
) -> StreamingResponse:
    """一个部门的 培训通知+签到表+效果评估表 + 按考核方式出的考核材料 打包成 zip（根目录平铺）；
    须先登记转训日期与参训名单。考核材料同一级口径：问答→问答实操记录表、笔试→试卷+参考答案
    （题目这个部门自己选过用自己那套、没选过用批次那套）。
    评估表默认按全员实到预填统计，可传入改过的统计或留空。出材料不算改动、不卡数据范围：
    培训管理员要能下载各部门的二级材料（2026-12-10）；登记、写台账才按部门范围校验。"""
    batch = await get_batch_or_404(session, batch_id)
    record = await get_record_or_404(session, batch_id, record_id)
    if not is_registered(record):
        raise AppException(
            status_code=422,
            message=f"「{record.department}」还没有登记二级转训：请先填写转训日期并勾选参训名单",
        )
    # 考核方式：批次上改过（这场实际怎么考）用改的，没改过取年度计划明细——与一级材料同一口径
    # 培训方式：直接取年度计划明细，与一级材料同一写法（12-10 用户：自学就写自学，不再写「转训」）
    assessment_method, _ = await resolve_assessment_method(session, batch)
    training_method = await resolve_training_method(session, batch)
    buf = BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for filename, data in await build_level2_documents(
            session,
            batch,
            record,
            assessment_method,
            training_method,
            _resolve_stats(
                bool(payload and payload.blank), payload.evaluation_stats if payload else None
            ),
        ):
            zf.writestr(filename, data)
    return _zip_response(
        buf,
        f"二级转训材料_{_safe_filename(record.department)}_{record.training_date}.zip",
    )


# ─── 一级培训材料 ───


@router.post("/batches/{batch_id}/level1-materials", summary="生成一级培训材料")
async def export_level1_materials(
    batch_id: str,
    payload: RecordMaterialsBody | None = Body(default=None),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(require_hr_access("hr:training:document", "hr:training:factory")),
) -> StreamingResponse:
    """一级培训的一套材料打包成 zip（根目录平铺），做法同二级材料。

    培训通知+签到表+效果评估表，外加按考核方式出的考核材料（问答→问答实操记录表；
    笔试→试卷+单独一份参考答案；其他不出）。名单取批次的一级名单快照（授课人不在其中）；
    培训方式/地点/课时取年度计划明细，考核方式见 resolve_assessment_method，题目取批次上存的
    那套（PUT /batches/{id}/questions）。评估表默认按全员实到预填统计，可传入改过的统计或留空。
    出材料不算改动、不卡数据范围：看得到这场培训就能下。"""
    batch = await get_batch_or_404(session, batch_id)
    buf = BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for filename, data in await build_level1_documents(
            session,
            batch,
            _resolve_stats(
                bool(payload and payload.blank), payload.evaluation_stats if payload else None
            ),
        ):
            zf.writestr(filename, data)
    return _zip_response(
        buf,
        f"一级培训材料_{_safe_filename(batch.subject)}_{batch.level1_date}.zip",
    )


# ─── 转训通知（飞书通知各部门培训管理员） ───


@router.get("/plans/{plan_id}/cascade-notify-preview", summary="转训通知预览")
async def get_cascade_notify_preview(
    plan_id: str,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(require_hr_access("hr:training:read", "hr:training:factory")),
) -> JSONResponse:
    """这份年度计划下各部门的待转训内容与培训管理员（发送前确认清单）。

    一个部门一条：已发起执行、该部门二级记录仍是「待转训」的培训内容汇总在一起；
    培训管理员标注能否在飞书找到（没登录过系统的人收不到）。"""
    _ensure_batch_manage_scope(hr_scope, factory_wide=True)
    return success_response(data=await preview_cascade_notify(session, plan_id))


@router.post("/plans/{plan_id}/cascade-notify", summary="飞书通知各部门培训管理员转训")
async def send_cascade_notification(
    plan_id: str,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(require_hr_access("hr:training:manage", "hr:training:factory")),
) -> JSONResponse:
    """把各部门的待转训内容用飞书卡片发给该部门培训管理员，返回谁收到了、哪些部门没人可收。

    按部门汇总：一个部门一条消息，列出该部门所有仍待转训的培训内容；可随时重新下发，
    内容随执行进度更新。全厂性质，仅全量数据权限可操作。"""
    _ensure_batch_manage_scope(hr_scope, factory_wide=True)
    result = await send_cascade_notify(session, plan_id)
    return success_response(data=result)
