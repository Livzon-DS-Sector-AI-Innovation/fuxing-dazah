"""老厂三张台账路由：离职记录、入职台账、离职台账（含导出与离职证明）。"""

from datetime import date
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, Form, Query
from fastapi.responses import HTMLResponse, JSONResponse, StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.exceptions import ForbiddenException
from app.core.response import paginated_response, success_response
from app.modules.hr.api._deps import (
    _xlsx_response,
    get_departure_service,
    get_offboarding_service,
    get_onboarding_service,
)
from app.modules.hr.deps import (
    HrAccessContext,
    check_sensitive_permission,
    get_hr_scope,
)
from app.modules.hr.schemas.employee import mask_sensitive_fields
from app.modules.hr.schemas.records import (
    DepartureRecordCreate,
    DepartureRecordResponse,
    DepartureRecordUpdate,
    OffboardingRecordCreate,
    OffboardingRecordResponse,
    OffboardingRecordUpdate,
    OnboardingRecordResponse,
)
from app.modules.hr.service.records import (
    DepartureRecordService,
    OffboardingRecordService,
    OnboardingRecordService,
)
from app.modules.hr.service.termination_certificate import TerminationCertificateService
from app.shared.schemas import PageParams

router = APIRouter()


async def _ensure_record_in_scope(hr_scope: HrAccessContext, record: Any) -> None:
    """离职记录数据范围校验：记录按部门归属，越界抛 403。"""
    if hr_scope.is_unrestricted:
        return
    hr_scope.ensure_dept_writable([getattr(record, "department", None)])


@router.get("/offboarding-records", summary="离职记录列表")
async def list_offboarding_records(
    employee_id: UUID | None = Query(None, description="员工ID筛选"),
    keyword: str | None = Query(None, description="姓名或工号关键词"),
    page_params: PageParams = Depends(),
    service: OffboardingRecordService = Depends(get_offboarding_service),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    records, total = await service.list_records_in_scope(
        hr_scope=hr_scope,
        employee_id=employee_id,
        keyword=keyword,
        page=page_params.page,
        page_size=page_params.page_size,
    )
    data = [
        OffboardingRecordResponse.model_validate(r).model_dump(mode="json")
        for r in records
    ]
    return paginated_response(
        data=data,
        page=page_params.page,
        page_size=page_params.page_size,
        total=total,
    )


@router.post("/offboarding-records", summary="创建离职记录")
async def create_offboarding_record(
    payload: OffboardingRecordCreate,
    service: OffboardingRecordService = Depends(get_offboarding_service),
) -> JSONResponse:
    record = await service.create_record(payload)
    # 手动构建响应，避免触发未加载的 relationship
    data = {
        "id": str(record.id),
        "employee_id": str(record.employee_id),
        "offboarding_date": (
            record.offboarding_date.isoformat()
            if record.offboarding_date else None
        ),
        "offboarding_type": record.offboarding_type,
        "reason": record.reason,
        "handover_status": record.handover_status,
        "notes": record.notes,
        "created_at": record.created_at.isoformat() if record.created_at else None,
        "updated_at": record.updated_at.isoformat() if record.updated_at else None,
    }
    return success_response(
        data=data,
        message="离职记录创建成功，员工状态已更新为离职",
        status_code=201,
    )


@router.get("/offboarding-records/{record_id}", summary="离职记录详情")
async def get_offboarding_record(
    record_id: UUID,
    service: OffboardingRecordService = Depends(get_offboarding_service),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    record = await service.get_record(record_id)
    await _ensure_record_in_scope(hr_scope, record)
    return success_response(
        data=OffboardingRecordResponse.model_validate(record).model_dump(mode="json"),
    )


@router.put("/offboarding-records/{record_id}", summary="更新离职记录")
async def update_offboarding_record(
    record_id: UUID,
    payload: OffboardingRecordUpdate,
    service: OffboardingRecordService = Depends(get_offboarding_service),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    record = await service.get_record(record_id)
    await _ensure_record_in_scope(hr_scope, record)
    record = await service.update_record(record_id, payload)
    return success_response(
        data=OffboardingRecordResponse.model_validate(record).model_dump(mode="json"),
        message="离职记录更新成功",
    )


@router.delete("/offboarding-records/{record_id}", summary="删除离职记录")
async def delete_offboarding_record(
    record_id: UUID,
    service: OffboardingRecordService = Depends(get_offboarding_service),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    record = await service.get_record(record_id)
    await _ensure_record_in_scope(hr_scope, record)
    await service.delete_record(record_id)
    return success_response(message="离职记录删除成功")


@router.get("/onboarding-records", summary="老厂入职台账列表")
async def list_onboarding_records(
    department: str | None = Query(None, description="部门筛选"),
    position: str | None = Query(None, description="岗位筛选"),
    is_employed: str | None = Query("是", description="是否在职筛选，默认仅显示在职"),
    year: int | None = Query(None, ge=1900, le=2999, description="入职年份筛选（按入职日期归类）"),
    keyword: str | None = Query(None, description="姓名或工号关键词"),
    sort_by: str = Query("hire_date", description="排序字段"),
    sort_order: str = Query("desc", description="排序方向"),
    page_params: PageParams = Depends(),
    service: OnboardingRecordService = Depends(get_onboarding_service),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    records, total = await service.list_records_in_scope(
        hr_scope=hr_scope,
        department=department,
        position=position,
        is_employed=is_employed,
        year=year,
        keyword=keyword,
        sort_by=sort_by,
        sort_order=sort_order,
        page=page_params.page,
        page_size=page_params.page_size,
    )
    # 数据源=员工档案；台账表按工号补充来源（无台账记录=飞书同步档案）
    sources = await service.ledger_sources(
        [r.employee_number for r in records if r.employee_number]
    )
    data = [
        {
            "id": str(r.id),
            "employee_number": r.employee_number,
            "name": r.name,
            "department": r.department,
            "position": r.position,
            "hire_date": r.hire_date,
            "education": r.education,
            "school": r.school,
            "major": r.major,
            "phone": r.phone,
            "graduation_date": r.graduation_date,
            # 员工档案无 is_employed 列，按 status 派生
            "is_employed": "否" if r.status == "离职" else "是",
            "source": sources.get(r.employee_number),
        }
        for r in records
    ]
    return paginated_response(
        data=data,
        page=page_params.page,
        page_size=page_params.page_size,
        total=total,
    )


@router.get("/onboarding-records/filter-options", summary="入职台账筛选选项（入职年份现有取值聚合）")
async def get_onboarding_filter_options(
    service: OnboardingRecordService = Depends(get_onboarding_service),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    # 与台账列表口径一致：按授权部门收敛年份聚合；self_only 可见本人记录，年份仅返回当年
    departments: set[str] | None = None
    if not hr_scope.is_unrestricted and hr_scope.scoped_departments:
        departments = set(hr_scope.scoped_departments)
    years = await service.list_hire_years(departments=departments)
    return success_response(data={"years": years})


@router.get("/onboarding-records/export", summary="导出入职台账（Excel）")
async def export_onboarding_records(
    department: str | None = Query(None, description="部门筛选（与列表同口径）"),
    position: str | None = Query(None, description="岗位筛选"),
    is_employed: str | None = Query("是", description="是否在职筛选，默认仅在职"),
    year: int | None = Query(None, ge=1900, le=2999, description="入职年份筛选"),
    keyword: str | None = Query(None, description="姓名或工号关键词"),
    sort_by: str = Query("hire_date", description="排序字段"),
    sort_order: str = Query("desc", description="排序方向"),
    service: OnboardingRecordService = Depends(get_onboarding_service),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> StreamingResponse:
    """导出入职台账为 Excel：筛选/数据范围与列表端点完全同口径（导出 = 列表当前筛选结果全量）。"""
    records, _total = await service.list_records_in_scope(
        hr_scope=hr_scope, department=department, position=position,
        is_employed=is_employed, year=year, keyword=keyword,
        sort_by=sort_by, sort_order=sort_order,
        page=1, page_size=100_000,
    )
    sources = await service.ledger_sources([r.employee_number for r in records if r.employee_number])

    wb = service.build_onboarding_export_workbook(records, sources)
    return _xlsx_response(wb, f"入职台账_{date.today().isoformat()}.xlsx")


@router.get("/onboarding-records/{record_id}", summary="入职记录详情")
async def get_onboarding_record(
    record_id: UUID,
    service: OnboardingRecordService = Depends(get_onboarding_service),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    record = await service.get_record(record_id)
    hr_scope.ensure_can_access_department(record.department)
    return success_response(
        data=OnboardingRecordResponse.model_validate(record).model_dump(mode="json"),
    )


@router.delete("/onboarding-records/{record_id}", summary="删除入职台账记录")
async def delete_onboarding_record(
    record_id: UUID,
    service: OnboardingRecordService = Depends(get_onboarding_service),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    record = await service.get_record(record_id)
    hr_scope.ensure_can_access_department(record.department)
    await service.delete_record(record_id)
    return success_response(message="删除成功")


@router.get("/departure-records", summary="老厂离职台账列表")
async def list_departure_records(
    department: str | None = Query(None, description="部门筛选"),
    offboarding_type: str | None = Query(None, description="离职类型筛选"),
    keyword: str | None = Query(None, description="姓名/部门/职位关键词"),
    sort_by: str = Query("offboarding_date", description="排序字段"),
    sort_order: str = Query("desc", description="排序方向"),
    page_params: PageParams = Depends(),
    service: DepartureRecordService = Depends(get_departure_service),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    records, total = await service.list_records_in_scope(
        hr_scope=hr_scope,
        department=department,
        offboarding_type=offboarding_type,
        keyword=keyword,
        page=page_params.page,
        page_size=page_params.page_size,
        sort_by=sort_by,
        sort_order=sort_order,
    )
    data = [
        DepartureRecordResponse.model_validate(r).model_dump(mode="json")
        for r in records
    ]
    return paginated_response(
        data=data,
        page=page_params.page,
        page_size=page_params.page_size,
        total=total,
    )


@router.get("/departure-records/filter-options", summary="离职台账筛选选项（部门/离职类型现有取值聚合）")
async def get_departure_filter_options(
    service: DepartureRecordService = Depends(get_departure_service),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    # 数据范围与台账列表一致：self_only 无法定位本人记录，直接 403
    departments: set[str] | None = None
    if not hr_scope.is_unrestricted:
        if not hr_scope.scoped_departments:
            raise ForbiddenException("数据范围限制：仅可访问本人相关数据")
        departments = set(hr_scope.scoped_departments)
    options = await service.list_filter_options(departments=departments)
    return success_response(data=options)


@router.get("/departure-records/export", summary="导出离职台账（Excel）")
async def export_departure_records(
    department: str | None = Query(None, description="部门筛选（与列表同口径）"),
    offboarding_type: str | None = Query(None, description="离职类型筛选"),
    keyword: str | None = Query(None, description="姓名/部门/职位关键词"),
    sort_by: str = Query("offboarding_date", description="排序字段"),
    sort_order: str = Query("desc", description="排序方向"),
    service: DepartureRecordService = Depends(get_departure_service),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> StreamingResponse:
    """导出离职台账为 Excel：筛选/数据范围与列表端点同口径（self_only 403、部门收敛）；身份证脱敏。"""
    records, _total = await service.list_records_in_scope(
        hr_scope=hr_scope, department=department, offboarding_type=offboarding_type,
        keyword=keyword, sort_by=sort_by, sort_order=sort_order,
        page=1, page_size=100_000,
    )

    wb = service.build_departure_export_workbook(records)
    return _xlsx_response(wb, f"离职台账_{date.today().isoformat()}.xlsx")


@router.post("/departure-records", summary="创建离职台账记录")
async def create_departure_record(
    payload: DepartureRecordCreate,
    service: DepartureRecordService = Depends(get_departure_service),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
    has_sensitive: bool = Depends(check_sensitive_permission),
) -> JSONResponse:
    # 目标部门须在数据范围内（与更新/删除同口径，防跨部门代录离职台账）
    hr_scope.ensure_dept_writable([payload.department])
    record = await service.create_record(payload)
    return success_response(
        data=mask_sensitive_fields(
            DepartureRecordResponse.model_validate(record).model_dump(mode="json"), has_sensitive
        ),
        message="离职台账记录创建成功",
        status_code=201,
    )


@router.get("/departure-records/{record_id}", summary="离职台账记录详情")
async def get_departure_record(
    record_id: UUID,
    service: DepartureRecordService = Depends(get_departure_service),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
    has_sensitive: bool = Depends(check_sensitive_permission),
) -> JSONResponse:
    record = await service.get_record(record_id)
    if not hr_scope.is_unrestricted:
        hr_scope.ensure_dept_writable([record.department])
    return success_response(
        data=mask_sensitive_fields(
            DepartureRecordResponse.model_validate(record).model_dump(mode="json"), has_sensitive
        ),
    )


@router.put("/departure-records/{record_id}", summary="更新离职台账记录")
async def update_departure_record(
    record_id: UUID,
    payload: DepartureRecordUpdate,
    service: DepartureRecordService = Depends(get_departure_service),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
    has_sensitive: bool = Depends(check_sensitive_permission),
) -> JSONResponse:
    record = await service.get_record(record_id)
    if not hr_scope.is_unrestricted:
        hr_scope.ensure_dept_writable([record.department])
    record = await service.update_record(record_id, payload)
    return success_response(
        data=mask_sensitive_fields(
            DepartureRecordResponse.model_validate(record).model_dump(mode="json"), has_sensitive
        ),
        message="离职台账记录更新成功",
    )


@router.delete("/departure-records/{record_id}", summary="删除离职台账记录")
async def delete_departure_record(
    record_id: UUID,
    service: DepartureRecordService = Depends(get_departure_service),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    record = await service.get_record(record_id)
    if not hr_scope.is_unrestricted:
        hr_scope.ensure_dept_writable([record.department])
    await service.delete_record(record_id)
    return success_response(message="离职台账记录删除成功")


@router.post("/departure-records/{record_id}/preview-certificate", summary="预览离职证明")
async def preview_departure_certificate(
    record_id: UUID,
    service: DepartureRecordService = Depends(get_departure_service),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> HTMLResponse:
    certificate_service = TerminationCertificateService(service.repo.session)
    record = await service.get_record(record_id)
    # 证明正文含完整身份证号：与其它离职台账路由同口径做部门范围校验
    hr_scope.ensure_dept_writable([record.department])
    html = await certificate_service.preview_html(record)
    return HTMLResponse(content=html)


@router.post("/departure-records/{record_id}/send-certificate", summary="发送离职证明邮件")
async def send_departure_certificate(
    record_id: UUID, employee_email: str = Form(...),
    service: DepartureRecordService = Depends(get_departure_service),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    certificate_service = TerminationCertificateService(session)
    record = await service.get_record(record_id)
    # 外发邮件带完整身份证号：与其它离职台账路由同口径做部门范围校验
    hr_scope.ensure_dept_writable([record.department])
    await certificate_service.send_certificate(record, employee_email)
    return success_response(message="离职证明已发送")
