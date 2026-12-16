"""月度绩效考核路由：考核单、考核项目配置、项目评分、汇总报表。"""

from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.exceptions import ForbiddenException
from app.core.response import success_response
from app.modules.hr.deps import HrAccessContext, get_hr_scope
from app.modules.hr.repository.performance import PerformanceEvaluationRepository
from app.modules.hr.schemas.performance import (
    CategoryScoreBatchInput,
    DeptWeightsSaveInput,
    PerformanceCategoryCreate,
    PerformanceCategoryUpdate,
    PerformanceEvaluationCreate,
    PerformanceEvaluationUpdate,
    PerformanceListParams,
)
from app.modules.hr.service.performance import PerformanceEvaluationService

router = APIRouter()


@router.get("/performance-evaluations", summary="月度绩效考核列表")
async def list_performance_evaluations(
    month: str | None = Query(None, description="考核月份"),
    department: str | None = Query(None, description="部门"),
    status: str | None = Query(None, description="状态"),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    service = PerformanceEvaluationService(session)
    params = PerformanceListParams(
        evaluation_month=month, department=department,
        status=status, page=page, page_size=page_size,
    )
    scoped = None if hr_scope.is_unrestricted else hr_scope.scoped_departments
    items, total = await service.list_evaluations(params, departments=scoped)
    return success_response(data={"items": items, "total": total, "page": page, "page_size": page_size})


@router.get("/performance-evaluations/my", summary="我的绩效考核")
async def my_performance_evaluations(
    month: str | None = Query(None, description="考核月份"),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    """部门负责人：看自己的自评 / 分管领导：看所管部门的评估"""
    service = PerformanceEvaluationService(session)
    user_name = hr_scope.user.name or ""
    items, total = await service.list_evaluations(
        PerformanceListParams(evaluation_month=month, page=1, page_size=100),
        departments=hr_scope.scoped_departments if not hr_scope.is_unrestricted else None,
    )
    # 过滤：只显示当前用户是部门负责人或分管领导的记录
    filtered = [
        it for it in items
        if it["department_head"] == user_name or it.get("evaluator_leader") == user_name
    ]
    return success_response(data={"items": filtered, "total": len(filtered)})


@router.post("/performance-evaluations", summary="创建月度绩效考核")
async def create_performance_evaluation(
    payload: PerformanceEvaluationCreate,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    if payload.department:
        hr_scope.ensure_dept_writable([payload.department])
    service = PerformanceEvaluationService(session)
    try:
        result = await service.create_evaluation(payload)
        return success_response(data=result, message="考核记录创建成功", status_code=201)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/performance-evaluations/auto-create", summary="批量生成当月考核")
async def auto_create_performance_evaluations(
    month: str = Query(..., description="考核月份 YYYY-MM"),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    """为授权范围内部门生成当月考核记录（已有则跳过）。"""
    if not hr_scope.is_unrestricted and not hr_scope.scoped_departments:
        raise ForbiddenException("数据范围限制：仅可访问本人相关数据")
    service = PerformanceEvaluationService(session)
    created = await service.auto_create_for_scoped_month(month, hr_scope)
    return success_response(data={"created": len(created)}, message=f"已为 {len(created)} 个部门生成考核")


@router.get("/performance-evaluations/{evaluation_id}", summary="考核详情")
async def get_performance_evaluation(
    evaluation_id: UUID,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    service = PerformanceEvaluationService(session)
    result = await service.get_evaluation(evaluation_id)
    if result is None:
        raise HTTPException(status_code=404, detail="考核记录不存在")
    dept = result.get("department") if isinstance(result, dict) else getattr(result, "department", None)
    if dept:
        hr_scope.ensure_dept_writable([dept])
    # 领导评分入口标记：仅分管领导本人（或管理权限）可评，前端据此禁用输入与按钮
    if isinstance(result, dict):
        from app.platform.permission.deps import get_user_permissions

        perms = await get_user_permissions(str(hr_scope.user.id), session)
        is_manager = "hr:performance:manage" in perms
        leader_name = result.get("evaluator_leader")
        result["can_edit_leader"] = is_manager or (
            bool(leader_name) and leader_name == hr_scope.user.name
        )
    return success_response(data=result)


@router.put("/performance-evaluations/{evaluation_id}", summary="更新考核内容")
async def update_performance_evaluation(
    evaluation_id: UUID,
    payload: PerformanceEvaluationUpdate,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    """更新考核基本信息及指标项（仅草稿状态可编辑；受限用户仅限授权部门）。"""
    service = PerformanceEvaluationService(session)
    current = await service.get_evaluation(evaluation_id)
    if current is None:
        raise HTTPException(status_code=404, detail="考核记录不存在")
    dept = current.get("department") if isinstance(current, dict) else getattr(current, "department", None)
    if dept:
        hr_scope.ensure_dept_writable([dept])
    try:
        result = await service.update_evaluation(evaluation_id, payload)
        return success_response(data=result, message="考核已更新")
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/performance-evaluations/{evaluation_id}/submit-self", summary="提交自评")
async def submit_self_evaluation(
    evaluation_id: UUID,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    service = PerformanceEvaluationService(session)
    try:
        result = await service.submit_self(evaluation_id, hr_scope.user.name or "")
        return success_response(data=result, message="自评已提交")
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except PermissionError as e:
        raise HTTPException(status_code=403, detail=str(e))


@router.post("/performance-evaluations/{evaluation_id}/submit-leader", summary="提交领导评分")
async def submit_leader_evaluation(
    evaluation_id: UUID,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    service = PerformanceEvaluationService(session)
    try:
        result = await service.submit_leader(evaluation_id, hr_scope.user.name or "")
        return success_response(data=result, message="领导评分已提交")
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except PermissionError as e:
        raise HTTPException(status_code=403, detail=str(e))


@router.get("/performance-categories", summary="考核项目列表")
async def list_performance_categories(session: AsyncSession = Depends(get_db)) -> JSONResponse:
    repo = PerformanceEvaluationRepository(session)
    cats = await repo.list_categories()
    return success_response(data=[{
        "id": str(c.id), "name": c.name, "weight": c.weight,
        "evaluator": c.evaluator, "is_active": c.is_active,
        "sort_order": c.sort_order,
        "created_at": c.created_at.isoformat() if c.created_at else None,
    } for c in cats])


@router.post("/performance-categories", summary="创建考核项目")
async def create_performance_category(
    payload: PerformanceCategoryCreate, session: AsyncSession = Depends(get_db),
) -> JSONResponse:
    from app.modules.hr.models import PerformanceCategory
    repo = PerformanceEvaluationRepository(session)
    cat = PerformanceCategory(
        name=payload.name, weight=payload.weight, evaluator=payload.evaluator,
        sort_order=payload.sort_order, is_active=payload.is_active,
    )
    cat = await repo.create_category(cat)
    return success_response(data={"id": str(cat.id)}, message="考核项目已创建", status_code=201)


@router.put("/performance-categories/{category_id}", summary="更新考核项目")
async def update_performance_category(
    category_id: UUID, payload: PerformanceCategoryUpdate, session: AsyncSession = Depends(get_db),
) -> JSONResponse:
    repo = PerformanceEvaluationRepository(session)
    cat = await repo.get_category_by_id(category_id)
    if not cat:
        raise HTTPException(status_code=404, detail="考核项目不存在")
    for field in ("name", "weight", "evaluator", "is_active", "sort_order"):
        v = getattr(payload, field, None)
        if v is not None:
            setattr(cat, field, v)
    await repo.update_category(cat)
    return success_response(data={"id": str(cat.id)}, message="已更新")


@router.delete("/performance-categories/{category_id}", summary="删除考核项目")
async def delete_performance_category(category_id: UUID, session: AsyncSession = Depends(get_db)) -> JSONResponse:
    repo = PerformanceEvaluationRepository(session)
    await repo.delete_category(category_id)
    return success_response(message="已删除")


@router.get("/performance-categories/{category_id}/dept-weights", summary="获取部门权重列表")
async def get_dept_weights(category_id: UUID, session: AsyncSession = Depends(get_db)) -> JSONResponse:
    repo = PerformanceEvaluationRepository(session)
    dws = await repo.get_dept_weights(category_id)
    return success_response(data=[{"department": d.department, "weight": d.weight} for d in dws])


@router.post("/performance-categories/{category_id}/dept-weights", summary="保存部门权重")
async def save_dept_weights(
    category_id: UUID,
    payload: DeptWeightsSaveInput,
    session: AsyncSession = Depends(get_db),
) -> JSONResponse:
    repo = PerformanceEvaluationRepository(session)
    for item in payload.weights:
        await repo.upsert_dept_weight(category_id, item.department, item.weight)
    return success_response(message="部门权重已保存")


@router.get("/performance-evaluations/{evaluation_id}/category-scores", summary="获取考核项目评分")
async def get_category_scores(
    evaluation_id: UUID,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    """评分矩阵数据：每行带 can_edit（当前用户是否为该项目负责人/管理权限）。"""
    service = PerformanceEvaluationService(session)
    result = await service.get_score_matrix(evaluation_id, hr_scope)
    return success_response(data=result)


@router.post("/performance-evaluations/{evaluation_id}/category-scores", summary="批量提交考核项目评分")
async def save_category_scores(
    evaluation_id: UUID, payload: CategoryScoreBatchInput,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    """仅项目负责人（或 hr:performance:manage 权限）可保存本项目评分。

    多人评分模型：每个考核项目有独立负责人，评分对象是部门；部门×项目
    子集由 PerformanceDeptWeight 决定（有的项目 A 部门有、B 部门没有）。
    权重一律以部门权重配置为准（忽略客户端传入值）。
    保存后自动重算该考核的部门加权总分 final_score。
    """
    service = PerformanceEvaluationService(session)
    await service.save_category_scores(evaluation_id, payload, hr_scope)
    return success_response(message="评分已保存")


@router.get("/performance-reports", summary="绩效汇总报表（按项目一张表）")
async def export_performance_report(
    month: str = Query(..., description="考核月份 YYYY-MM"),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> Response:
    """汇总报表：一个工作簿，每个考核项目一个工作表（行=部门评分明细），
    另有「部门总分」总表。适配多人评分模型：部门×项目子集各不相同。
    数据范围受限用户只导出授权部门。"""
    service = PerformanceEvaluationService(session)
    buf = await service.export_report_workbook(month, hr_scope)
    from urllib.parse import quote

    return Response(
        content=buf.getvalue(),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={
            "Content-Disposition": (
                "attachment; "
                f"filename*=UTF-8''{quote(f'绩效汇总_{month}.xlsx')}"
            )
        },
    )
