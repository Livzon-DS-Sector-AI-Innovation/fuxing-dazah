"""年度培训计划路由：上传、计划与明细、按内容标记完成、导出。"""

from typing import Any
from urllib.parse import quote
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, UploadFile
from fastapi.responses import JSONResponse, StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.response import paginated_response, success_response
from app.modules.hr.api._deps import get_employee_service
from app.modules.hr.deps import HrAccessContext, get_hr_scope
from app.modules.hr.schemas.annual_training_plans import CreatePlanItemBody
from app.modules.hr.schemas.training import (
    AnnualTrainingPlanCreate,
    AnnualTrainingPlanItemBatchUpdate,
    AnnualTrainingPlanUpdate,
)
from app.modules.hr.service import annual_training_plans as svc
from app.modules.hr.service.employee import EmployeeService
from app.modules.hr.service.training import (
    AnnualTrainingPlanItemService,
    AnnualTrainingPlanService,
)
from app.shared.schemas import PageParams

router = APIRouter()


def get_annual_training_plan_service(
    session: AsyncSession = Depends(get_db),
) -> AnnualTrainingPlanService:
    return AnnualTrainingPlanService(session)


def get_annual_training_plan_item_service(
    session: AsyncSession = Depends(get_db),
) -> AnnualTrainingPlanItemService:
    return AnnualTrainingPlanItemService(session)


@router.post("/annual-training-plans/upload", summary="上传年度培训计划")
async def upload_annual_training_plan(
    file: UploadFile,
    service: EmployeeService = Depends(get_employee_service),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    """上传年度培训计划（Excel 或 Word 模板），按年度+部门自动分类为计划项；厂级行（部门写「厂级」或培训对象为公司全员类）归入「厂级」计划。

    Word 支持两类 QA 表单（.doc / .docx，2026-12-25 起）：TEM.01.1101.004「年度培训计划（年）」
    部门归属取抬头「制定部门」；TEM.01.1107.003「年厂级培训计划/实施表」整份归厂级。
    受限用户仅可导入授权部门的计划，授权部门带品种限定时行品种必须在授权内，越权整份 422。
    """
    fname = (file.filename or "").lower()
    if not fname:
        raise HTTPException(400, "缺少文件名")
    if not fname.endswith((".doc", ".docx", ".xlsx")):
        raise HTTPException(400, "仅支持 .xlsx / .doc / .docx 格式；旧版 .xls 请用 Excel 另存为 .xlsx 后上传")
    try:
        content = await file.read()
        result, factory_note = await svc.upload_annual_training_plan(
            hr_scope, content, service, filename=file.filename,
        )
    except ValueError as e:
        raise HTTPException(400, str(e))
    return success_response(
        data=result,
        message=f"新增 {result['created']} 条，更新 {result['updated']} 条"
        + factory_note
        + (f"，{len(result['errors'])} 条失败" if result.get('errors') else ""),
    )


@router.get("/annual-training-plans", summary="年度培训计划列表")
async def list_annual_training_plans(
    year: int | None = Query(None, description="年度筛选"),
    department: str | None = Query(None, description="部门筛选"),
    page_params: PageParams = Depends(),
    service: AnnualTrainingPlanService = Depends(get_annual_training_plan_service),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    data, total = await svc.list_annual_training_plans(
        session, hr_scope, year, department, page_params, service,
    )
    return paginated_response(
        data=data,
        page=page_params.page,
        page_size=page_params.page_size,
        total=total,
    )


@router.post("/annual-training-plans", summary="创建年度培训计划")
async def create_annual_training_plan(
    payload: AnnualTrainingPlanCreate,
    service: AnnualTrainingPlanService = Depends(get_annual_training_plan_service),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    data = await svc.create_annual_training_plan(hr_scope, payload, service)
    return success_response(
        data=data,
        message="年度培训计划创建成功",
        status_code=201,
    )


@router.get("/annual-training-plans/{plan_id}", summary="年度培训计划详情")
async def get_annual_training_plan(
    plan_id: UUID,
    service: AnnualTrainingPlanService = Depends(get_annual_training_plan_service),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    data = await svc.get_annual_training_plan(session, hr_scope, plan_id, service)
    return success_response(data=data)


@router.put("/annual-training-plans/{plan_id}", summary="更新年度培训计划")
async def update_annual_training_plan(
    plan_id: UUID,
    payload: AnnualTrainingPlanUpdate,
    service: AnnualTrainingPlanService = Depends(get_annual_training_plan_service),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    data = await svc.update_annual_training_plan(session, hr_scope, plan_id, payload, service)
    return success_response(
        data=data,
        message="年度培训计划更新成功",
    )


@router.delete("/annual-training-plans/{plan_id}", summary="删除年度培训计划")
async def delete_annual_training_plan(
    plan_id: UUID,
    service: AnnualTrainingPlanService = Depends(get_annual_training_plan_service),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    await svc.delete_annual_training_plan(session, hr_scope, plan_id, service)
    return success_response(message="年度培训计划删除成功")


@router.get("/annual-plan-items", summary="全部年度计划明细（扁平列表）")
async def list_all_annual_plan_items(
    year: int | None = Query(None, description="年度筛选"),
    department: str | None = Query(None, description="部门筛选"),
    keyword: str | None = Query(None, description="培训内容关键词"),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    """返回所有年度计划明细的扁平列表，关联部门信息，用于表格展示。"""
    data = await svc.list_all_annual_plan_items(session, hr_scope, year, department, keyword)
    return success_response(data=data)


@router.get("/annual-training-plans/{plan_id}/items", summary="年度计划明细列表")
async def list_annual_training_plan_items(
    plan_id: UUID,
    service: AnnualTrainingPlanItemService = Depends(get_annual_training_plan_item_service),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    data = await svc.list_annual_training_plan_items(session, hr_scope, plan_id, service)
    return success_response(data=data)


@router.post("/annual-training-plans/{plan_id}/items", summary="新增年度计划明细")
async def create_annual_training_plan_item(
    plan_id: UUID,
    payload: CreatePlanItemBody,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    data = await svc.create_annual_training_plan_item(session, hr_scope, plan_id, payload)
    return success_response(
        data=data,
        message="创建成功",
        status_code=201,
    )


@router.delete("/annual-training-plans/{plan_id}/items/{item_id}", summary="删除年度计划明细")
async def delete_annual_training_plan_item(
    plan_id: UUID,
    item_id: UUID,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    """软删除一条年度计划明细。"""
    await svc.delete_annual_training_plan_item(session, hr_scope, plan_id, item_id)
    return success_response(message="删除成功")


@router.put("/annual-training-plans/{plan_id}/items/batch", summary="批量更新年度计划明细")
async def batch_update_annual_training_plan_items(
    plan_id: UUID,
    payload: AnnualTrainingPlanItemBatchUpdate,
    service: AnnualTrainingPlanItemService = Depends(get_annual_training_plan_item_service),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    data = await svc.batch_update_annual_training_plan_items(
        session, hr_scope, plan_id, payload, service,
    )
    return success_response(
        data=data,
        message="年度计划明细更新成功",
    )


@router.put("/annual-training-plans/{plan_id}/items/{item_id}", summary="修改年度计划明细")
async def update_annual_training_plan_item(
    plan_id: UUID,
    item_id: UUID,
    payload: CreatePlanItemBody,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    """修改一条年度计划明细（编辑弹窗整行回传，显式传 null 即清空该字段）。

    路由必须声明在 items/batch 之后：放前面的话 PUT items/batch 会先撞上
    {item_id} 路由，「batch」解析不了 UUID 直接 422。
    """
    data = await svc.update_annual_training_plan_item(session, hr_scope, plan_id, item_id, payload)
    return success_response(
        data=data,
        message="保存成功",
    )


@router.post("/annual-training-plans/complete-by-content", summary="按培训内容标记完成")
async def complete_plan_by_content(
    payload: dict[str, Any] | None = None,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    """根据培训内容标记匹配的年度计划明细为已完成（受限用户仅其授权部门）。"""
    updated = await svc.complete_plan_by_content(session, hr_scope, payload)
    return success_response(data={"updated": updated}, message=f"已标记 {updated} 条为完成")


@router.get("/annual-training-plans/{plan_id}/export", summary="导出年度培训计划Excel")
async def export_annual_training_plan(
    plan_id: UUID,
    plan_service: AnnualTrainingPlanService = Depends(get_annual_training_plan_service),
    item_service: AnnualTrainingPlanItemService = Depends(get_annual_training_plan_item_service),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> StreamingResponse:
    """根据年度计划数据生成并导出Excel文件（7.7年度培训计划格式）。"""
    buffer, plan = await svc.export_annual_training_plan(
        session, hr_scope, plan_id, plan_service, item_service,
    )

    safe_dept = plan.department.replace(" ", "_")
    filename = f"{plan.year}年度培训计划_{safe_dept}.xlsx"
    encoded_filename = quote(filename, safe="")

    return StreamingResponse(
        iter([buffer.read()]),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={
            "Content-Disposition": f"attachment; filename*=utf-8''{encoded_filename}"
        },
    )
