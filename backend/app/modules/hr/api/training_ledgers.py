"""培训台账路由：台账记录、个人台账页、导出、管理员总览与统计。"""

from datetime import date
from urllib.parse import quote
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse, StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.response import paginated_response, success_response
from app.modules.hr.api._deps import get_training_ledger_service
from app.modules.hr.deps import HrAccessContext, get_hr_scope
from app.modules.hr.schemas.training import (
    TrainingLedgerCreate,
    TrainingLedgerPageCreate,
    TrainingLedgerUpdate,
)
from app.modules.hr.schemas.training_ledgers import (
    BatchDeleteRequest,
    BatchScoreRequest,
)
from app.modules.hr.service import training_ledgers as svc
from app.modules.hr.service.training import (
    TrainingLedgerPageService,
    TrainingLedgerService,
)
from app.shared.schemas import PageParams

router = APIRouter()


def _parse_source_types(value: str | None) -> frozenset[str] | None:
    """逗号分隔的来源类型 → frozenset；没传返回 None（不过滤）。"""
    if not value:
        return None
    types = frozenset(t.strip() for t in value.split(",") if t.strip())
    return types or None


def get_training_ledger_page_service(
    session: AsyncSession = Depends(get_db),
) -> TrainingLedgerPageService:
    return TrainingLedgerPageService(session)


@router.get("/training-ledgers", summary="培训台账列表")
async def list_training_ledgers(
    employee_number: str | None = Query(None, description="工号筛选"),
    date_from: date | None = Query(None, description="培训日期起"),
    date_to: date | None = Query(None, description="培训日期止"),
    source_types: str | None = Query(None, description="来源类型筛选（逗号分隔；SOP 专属台账传 sop_training）"),
    page_params: PageParams = Depends(),
    service: TrainingLedgerService = Depends(get_training_ledger_service),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    data, total = await svc.list_training_ledgers(
        session, hr_scope, employee_number, date_from, date_to, page_params, service,
        source_types=_parse_source_types(source_types),
    )
    return paginated_response(
        data=data,
        page=page_params.page,
        page_size=page_params.page_size,
        total=total,
    )


@router.post("/training-ledgers", summary="创建培训台账记录")
async def create_training_ledger(
    payload: TrainingLedgerCreate,
    service: TrainingLedgerService = Depends(get_training_ledger_service),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    data = await svc.create_training_ledger(session, hr_scope, payload, service)
    return success_response(
        data=data,
        message="培训台账记录创建成功",
        status_code=201,
    )


@router.post("/training-ledgers/batch-scores", summary="批量保存培训成绩")
async def batch_update_scores(
    body: BatchScoreRequest,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    """批量更新培训台账中的考核成绩字段（受限用户仅可更新授权范围内记录）。"""
    updated = await svc.batch_update_scores(session, hr_scope, body)
    return success_response(data={"updated": updated}, message=f"已更新 {updated} 条")


@router.post("/training-ledgers/batch-delete", summary="批量删除培训台账记录（软删）")
async def batch_delete_training_ledgers(
    body: BatchDeleteRequest,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    """勾选多条台账记录批量软删（受限用户任一越界整批拒绝）。"""
    deleted = await svc.batch_delete_training_ledgers(session, hr_scope, body.ids)
    return success_response(data={"deleted": deleted}, message=f"已删除 {deleted} 条台账记录")


@router.get("/training-ledgers/pages", summary="已创建的培训台账页面列表")
async def list_training_ledger_pages(
    service: TrainingLedgerPageService = Depends(get_training_ledger_page_service),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    data = await svc.list_training_ledger_pages(hr_scope, service)
    return success_response(data=data)


@router.post("/training-ledgers/pages", summary="创建培训台账页面")
async def create_training_ledger_page(
    payload: TrainingLedgerPageCreate,
    service: TrainingLedgerPageService = Depends(get_training_ledger_page_service),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    data = await svc.create_training_ledger_page(session, hr_scope, payload, service)
    return success_response(
        data=data,
        message="培训台账页面创建成功",
        status_code=201,
    )


@router.get("/training-ledgers/person", summary="培训台账表头的人员信息")
async def training_ledger_person(
    employee_number: str = Query(..., description="员工工号"),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    """个人培训台账页的表头：与 Excel 导出同一份数据（培训人员名单），预览即所得。"""
    data = await svc.training_ledger_person(session, hr_scope, employee_number)
    return success_response(data=data)


@router.get("/training-ledgers/export", summary="导出培训台账Excel")
async def export_training_ledger(
    employee_number: str = Query(..., description="员工工号"),
    source_types: str | None = Query(
        None, description="按来源过滤（逗号分隔，如 sop_training）；不传导出全部来源"
    ),
    ledger_service: TrainingLedgerService = Depends(get_training_ledger_service),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> StreamingResponse:
    """根据员工数据生成并导出培训台账 Excel 文件（表头与页面预览同一份数据）；
    传了 source_types 时导出与页面列表同一来源口径。"""
    types = frozenset(t.strip() for t in (source_types or "").split(",") if t.strip()) or None
    buffer, employee_dict = await svc.export_training_ledger(
        session, hr_scope, employee_number, ledger_service, source_types=types,
    )

    safe_name = employee_dict["name"] or "unknown"
    filename = f"{safe_name}培训台账.xlsx"
    encoded_filename = quote(filename, safe="")

    return StreamingResponse(
        iter([buffer.read()]),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={
            "Content-Disposition": f"attachment; filename*=utf-8''{encoded_filename}"
        },
    )


@router.get("/training-ledgers/admin", summary="管理员培训台账总览")
async def ledger_admin(department: str | None = Query(None), training_subject: str | None = Query(None), date_from: date | None = Query(None), date_to: date | None = Query(None), source_types: str | None = Query(None, description="来源类型筛选（逗号分隔；SOP 专属台账传 sop_training）"), page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=200), session: AsyncSession = Depends(get_db), hr_scope: HrAccessContext = Depends(get_hr_scope)) -> JSONResponse:
    data, total = await svc.ledger_admin(
        session, hr_scope, department, training_subject, date_from, date_to, page, page_size,
        source_types=_parse_source_types(source_types),
    )
    return paginated_response(data=data, page=page, page_size=page_size, total=total)


@router.get("/training-ledgers/admin/departments", summary="台账中的部门列表")
async def ledger_admin_departments(source_types: str | None = Query(None, description="来源类型筛选"), session: AsyncSession = Depends(get_db), hr_scope: HrAccessContext = Depends(get_hr_scope)) -> JSONResponse:
    data = await svc.ledger_admin_departments(session, hr_scope, source_types=_parse_source_types(source_types))
    return success_response(data=data)


@router.get("/training-ledgers/admin/subjects", summary="台账中的培训内容列表")
async def ledger_admin_subjects(department: str | None = Query(None), source_types: str | None = Query(None, description="来源类型筛选"), session: AsyncSession = Depends(get_db), hr_scope: HrAccessContext = Depends(get_hr_scope)) -> JSONResponse:
    data = await svc.ledger_admin_subjects(session, hr_scope, department, source_types=_parse_source_types(source_types))
    return success_response(data=data)


@router.get("/training-ledgers/admin/stats", summary="培训台账统计")
async def ledger_admin_stats(department: str | None = Query(None), training_subject: str | None = Query(None), date_from: date | None = Query(None), date_to: date | None = Query(None), source_types: str | None = Query(None, description="来源类型筛选"), session: AsyncSession = Depends(get_db), hr_scope: HrAccessContext = Depends(get_hr_scope)) -> JSONResponse:
    data = await svc.ledger_admin_stats(
        session, hr_scope, department, training_subject, date_from, date_to,
        source_types=_parse_source_types(source_types),
    )
    return success_response(data=data)


@router.get("/training-ledgers/check-existing", summary="添加到台账前查重：已有同日期同主题记录的工号")
async def check_existing_training_ledgers(
    training_date: date = Query(..., description="培训日期"),
    training_subject: str = Query(..., description="培训主题（精确匹配）"),
    employee_numbers: str = Query(..., description="工号列表，逗号分隔"),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    """「添加到培训台账」事前查重（只读）。

    返回入参工号中，库里已有「同工号 + 同培训日期 + 同培训主题」未删除记录的那些工号；
    前端据此在确认框里提示并跳过这些人，不再对其发创建请求。
    数据范围与创建接口同口径（_ensure_ledger_employee_in_scope）：受限用户只拿到其可写人员的查重结果。
    """
    data = await svc.check_existing_training_ledgers(
        session, hr_scope, training_date, training_subject, employee_numbers,
    )
    return success_response(data=data)


@router.get("/training-ledgers/{record_id}", summary="培训台账记录详情")
async def get_training_ledger(
    record_id: UUID,
    service: TrainingLedgerService = Depends(get_training_ledger_service),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    data = await svc.get_training_ledger(session, hr_scope, record_id, service)
    return success_response(data=data)


@router.put("/training-ledgers/{record_id}", summary="更新培训台账记录")
async def update_training_ledger(
    record_id: UUID,
    payload: TrainingLedgerUpdate,
    service: TrainingLedgerService = Depends(get_training_ledger_service),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    data = await svc.update_training_ledger(session, hr_scope, record_id, payload, service)
    return success_response(
        data=data,
        message="培训台账记录更新成功",
    )


@router.delete("/training-ledgers/{record_id}", summary="删除培训台账记录")
async def delete_training_ledger(
    record_id: UUID,
    service: TrainingLedgerService = Depends(get_training_ledger_service),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    await svc.delete_training_ledger(session, hr_scope, record_id, service)
    return success_response(message="培训台账记录删除成功")
