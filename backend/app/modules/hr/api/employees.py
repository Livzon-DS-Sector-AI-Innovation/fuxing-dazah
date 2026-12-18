"""员工档案路由：列表/筛选/增删改/导出、异动种类字典。"""

from datetime import date
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse, StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.response import paginated_response, success_response
from app.modules.hr import feishu_identity
from app.modules.hr.api._deps import _xlsx_response, get_employee_service
from app.modules.hr.deps import (
    HrAccessContext,
    check_sensitive_permission,
    get_hr_scope,
)
from app.modules.hr.schemas.employee import (
    EmployeeCreate,
    EmployeeResponse,
    EmployeeUpdate,
    mask_sensitive_fields,
)
from app.modules.hr.service.employee import EmployeeService
from app.modules.hr.service.employee_export import EmployeeExportService
from app.shared.schemas import PageParams

router = APIRouter()


class EmployeeFieldFilterParams:
    """员工列表/导出共用的字段级筛选 Query 参数（类依赖注入）。

    两个端点共用同一依赖，导出与列表天然同口径（导出内容 = 列表当前筛选结果）；
    字段名与 repository.list_employees 对齐。
    注：不用 Pydantic 查询参数模型（Annotated[Model, Query()]）——
    FastAPI 0.136 下与其他内联 Query 参数共存时会静默失效（实测），类依赖无此问题。
    """

    def __init__(
        self,
        position: str | None = Query(None, description="岗位（精确）"),
        duty: str | None = Query(None, description="职务（精确）"),
        job_category: str | None = Query(None, description="职能分类（精确）"),
        level: str | None = Query(None, description="职级（精确）"),
        report_grade: str | None = Query(None, description="岗位职级（精确）"),
        status_category: str | None = Query(None, description="员工性质/统计类别（精确）"),
        gender: str | None = Query(None, description="性别（精确）"),
        ethnicity: str | None = Query(None, description="民族（精确）"),
        native_place: str | None = Query(None, description="籍贯（精确）"),
        marital_status: str | None = Query(None, description="婚姻状况（精确）"),
        household_type: str | None = Query(None, description="户口类型（精确）"),
        education: str | None = Query(None, description="学历（精确）"),
        degree_type: str | None = Query(None, description="学位类型（精确）"),
        classification: str | None = Query(None, description="学习形式（精确）"),
        school: str | None = Query(None, description="毕业院校（精确）"),
        major: str | None = Query(None, description="专业（精确）"),
        hr_analysis: str | None = Query(None, description="人力资源分析（精确）"),
        domain_account: str | None = Query(None, description="域账号（前缀匹配）"),
        departure_reason: str | None = Query(None, description="离职原因（包含匹配）"),
        age_min: int | None = Query(None, description="年龄下限（含，换算出生年份）"),
        age_max: int | None = Query(None, description="年龄上限（含，换算出生年份）"),
        birth_year_min: int | None = Query(None, description="出生年份下限（含）"),
        birth_year_max: int | None = Query(None, description="出生年份上限（含）"),
        hire_date_after: date | None = Query(None, description="入职日期起（含）"),
        hire_date_before: date | None = Query(None, description="入职日期止（含）"),
        work_start_date_after: date | None = Query(None, description="参加工作时间起（含）"),
        work_start_date_before: date | None = Query(None, description="参加工作时间止（含）"),
        graduation_date_after: date | None = Query(None, description="毕业时间起（含）"),
        graduation_date_before: date | None = Query(None, description="毕业时间止（含）"),
        departure_date_after: date | None = Query(None, description="离职日期起（含）"),
        departure_date_before: date | None = Query(None, description="离职日期止（含）"),
        contract_start_date_after: date | None = Query(None, description="合同开始日期起（含）"),
        contract_start_date_before: date | None = Query(None, description="合同开始日期止（含）"),
        contract_end_date_after: date | None = Query(None, description="合同结束日期起（含）"),
        contract_end_date_before: date | None = Query(None, description="合同结束日期止（含）"),
    ):
        self.position = position
        self.duty = duty
        self.job_category = job_category
        self.level = level
        self.report_grade = report_grade
        self.status_category = status_category
        self.gender = gender
        self.ethnicity = ethnicity
        self.native_place = native_place
        self.marital_status = marital_status
        self.household_type = household_type
        self.education = education
        self.degree_type = degree_type
        self.classification = classification
        self.school = school
        self.major = major
        self.hr_analysis = hr_analysis
        self.domain_account = domain_account
        self.departure_reason = departure_reason
        self.age_min = age_min
        self.age_max = age_max
        self.birth_year_min = birth_year_min
        self.birth_year_max = birth_year_max
        self.hire_date_after = hire_date_after
        self.hire_date_before = hire_date_before
        self.work_start_date_after = work_start_date_after
        self.work_start_date_before = work_start_date_before
        self.graduation_date_after = graduation_date_after
        self.graduation_date_before = graduation_date_before
        self.departure_date_after = departure_date_after
        self.departure_date_before = departure_date_before
        self.contract_start_date_after = contract_start_date_after
        self.contract_start_date_before = contract_start_date_before
        self.contract_end_date_after = contract_end_date_after
        self.contract_end_date_before = contract_end_date_before

    def to_filters(self) -> dict[str, Any]:
        """非空字段打包为 repository 筛选参数。"""
        return {k: v for k, v in self.__dict__.items() if v is not None}


@router.get("/employees", summary="员工列表")
async def list_employees(
    department: str | None = Query(None, description="部门筛选"),
    status: str | None = Query(None, description="状态筛选；不传时全量（与源表对齐，仅软删不计）"),
    keyword: str | None = Query(None, description="姓名或工号关键词"),
    include_uncategorized: bool = Query(False, description="是否纳入「未分类」人员（按实际部门归属）"),
    uncategorized_only: bool = Query(False, description="仅返回「未归类」人员（部门为空或不在部门表中）"),
    # 字段级筛选（档案筛选面板；精确匹配项的取值来源 /employees/filter-options）
    field_filters: EmployeeFieldFilterParams = Depends(),
    page_params: PageParams = Depends(),
    service: EmployeeService = Depends(get_employee_service),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
    has_sensitive: bool = Depends(check_sensitive_permission),
    session: AsyncSession = Depends(get_db),
) -> JSONResponse:
    employees, total = await service.list_employees_in_scope(
        hr_scope,
        department=department,
        status=status,
        keyword=keyword,
        page=page_params.page,
        page_size=page_params.page_size,
        include_uncategorized=include_uncategorized,
        uncategorized_only=uncategorized_only,
        filters=field_filters.to_filters() or None,
    )
    data = [
        mask_sensitive_fields(
            EmployeeResponse.model_validate(e).model_dump(mode="json"),
            has_sensitive,
        )
        for e in employees
    ]
    # 飞书头像：按工号对齐通讯录同步的账号表（见 feishu_identity），没对齐到的为空
    avatars = await feishu_identity.load_feishu_profiles(session, [e.employee_number for e in employees])
    for item, employee in zip(data, employees, strict=True):
        item["avatar_url"] = feishu_identity.avatar_url_of(avatars, employee.employee_number)
    return paginated_response(
        data=data,
        page=page_params.page,
        page_size=page_params.page_size,
        total=total,
    )


@router.get("/employees/filter-options", summary="员工筛选选项（各字段现有取值聚合）")
async def get_employee_filter_options(
    service: EmployeeService = Depends(get_employee_service),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    # 数据范围与员工列表一致：unrestricted 全量；多部门 IN 收敛；self_only 收敛到本人档案；
    # 授权带品种限定时与列表同口径再按可见工号集收窄；授权带「指定人员」时同样放行
    departments: set[str] | None = None
    employee_number: str | None = None
    if not hr_scope.is_unrestricted:
        if hr_scope.scoped_departments:
            departments = set(hr_scope.scoped_departments)
        else:
            employee_number = hr_scope.employee_number
    options = await service.list_filter_options(
        departments=departments, employee_number=employee_number,
        visible_employee_numbers=hr_scope.visible_employee_numbers,
        restricted_departments=frozenset(hr_scope.scoped_varieties),
        named_employee_numbers=hr_scope.named_employee_numbers,
    )
    return success_response(data=options)


@router.post("/employees", summary="创建员工")
async def create_employee(
    payload: EmployeeCreate,
    service: EmployeeService = Depends(get_employee_service),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
    has_sensitive: bool = Depends(check_sensitive_permission),
) -> JSONResponse:
    hr_scope.ensure_dept_writable([payload.department])
    employee = await service.create_employee(payload)
    return success_response(
        data=mask_sensitive_fields(
            EmployeeResponse.model_validate(employee).model_dump(mode="json"), has_sensitive
        ),
        message="员工创建成功",
        status_code=201,
    )


@router.get("/employees/by-number/{employee_number}", summary="根据工号查询员工")
async def get_employee_by_number(
    employee_number: str,
    service: EmployeeService = Depends(get_employee_service),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
    has_sensitive: bool = Depends(check_sensitive_permission),
) -> JSONResponse:
    employee = await service.get_employee_by_number(employee_number)
    hr_scope.ensure_can_access_employee(employee)
    await hr_scope.ensure_person_visible(service.repo.session, employee.employee_number)
    return success_response(
        data=mask_sensitive_fields(EmployeeResponse.model_validate(employee).model_dump(mode="json"), has_sensitive),
    )


@router.get("/employees/export", summary="导出员工档案（Excel）")
async def export_employees(
    department: str | None = Query(None, description="部门筛选（与员工列表同口径）"),
    status: str | None = Query(None, description="状态筛选（与员工列表同口径）"),
    keyword: str | None = Query(None, description="姓名或工号关键词"),
    uncategorized_only: bool = Query(False, description="仅导出「未归类」人员（与员工列表同口径）"),
    field_filters: EmployeeFieldFilterParams = Depends(),
    service: EmployeeService = Depends(get_employee_service),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> StreamingResponse:
    """导出员工档案为 Excel 文件（按数据范围限制），列头与导入模板一致（身份证已脱敏）。

    支持与员工列表相同的筛选参数：不传参数时导出全量（历史行为），
    传筛选参数时导出内容与列表当前筛选结果一致。
    """
    export_service = EmployeeExportService(service.repo.session)
    wb, filename = await export_service.export_employee_archive(
        hr_scope,
        department=department,
        status=status,
        keyword=keyword,
        uncategorized_only=uncategorized_only,
        filters=field_filters.to_filters() or None,
    )
    return _xlsx_response(wb, filename)


@router.get("/employees/{employee_id}", summary="员工详情")
async def get_employee(
    employee_id: UUID,
    service: EmployeeService = Depends(get_employee_service),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
    has_sensitive: bool = Depends(check_sensitive_permission),
    session: AsyncSession = Depends(get_db),
) -> JSONResponse:
    employee = await service.get_employee(employee_id)
    hr_scope.ensure_can_access_employee(employee)
    await hr_scope.ensure_person_visible(session, employee.employee_number)
    data = mask_sensitive_fields(
        EmployeeResponse.model_validate(employee).model_dump(mode="json"), has_sensitive,
    )
    data["avatar_url"] = feishu_identity.avatar_url_of(
        await feishu_identity.load_feishu_profiles(session, [employee.employee_number]),
        employee.employee_number,
    )
    return success_response(data=data)


@router.put("/employees/{employee_id}", summary="更新员工")
async def update_employee(
    employee_id: UUID,
    payload: EmployeeUpdate,
    service: EmployeeService = Depends(get_employee_service),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
    has_sensitive: bool = Depends(check_sensitive_permission),
) -> JSONResponse:
    employee = await service.get_employee(employee_id)
    hr_scope.ensure_can_access_employee(employee)
    await hr_scope.ensure_person_visible(service.repo.session, employee.employee_number)
    # 目标部门也必须在数据范围内（防止把员工移出/移入越权部门）
    if "department" in payload.model_fields_set and payload.department:
        hr_scope.ensure_dept_writable([payload.department])
    employee = await service.update_employee(employee_id, payload)
    return success_response(
        data=mask_sensitive_fields(
            EmployeeResponse.model_validate(employee).model_dump(mode="json"), has_sensitive
        ),
        message="员工更新成功",
    )


@router.delete("/employees/{employee_id}", summary="删除员工")
async def delete_employee(
    employee_id: UUID,
    service: EmployeeService = Depends(get_employee_service),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    employee = await service.get_employee(employee_id)
    hr_scope.ensure_can_access_employee(employee)
    await hr_scope.ensure_person_visible(service.repo.session, employee.employee_number)
    await service.delete_employee(employee_id)
    return success_response(message="员工删除成功")


@router.get("/employee-varieties", summary="获取部门品种列表（去重）")
async def list_employee_varieties(
    department: str = Query(...),
    session: AsyncSession = Depends(get_db),
) -> JSONResponse:
    """获取指定部门名单人员的品种列表（去重），用于签到表二级筛选。

    人员口径 = 培训人员名单（脱敏独立数据集），只认体现部门
    （与按部门带入人员的口径一致，兼任部门不参与）；
    「厂级」= 全厂培训，取写了真实体现部门的人（「未分类」不是体现部门、不算）。
    """
    service = EmployeeService(session)
    varieties = await service.list_employee_varieties(department)
    return success_response(data=varieties)
