import json
from datetime import date
from io import BytesIO
from typing import TYPE_CHECKING, Any
from urllib.parse import quote
from uuid import UUID, uuid4

from fastapi import Body, Depends, Form, HTTPException, Query, Response, UploadFile
from fastapi.responses import JSONResponse, StreamingResponse
from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.database import get_db
from app.core.exceptions import ForbiddenException
from app.core.response import paginated_response, success_response
from app.modules.hr import feishu_identity
from app.modules.hr.analysis_api import router as analysis_router
from app.modules.hr.candidate_routes import router as candidate_router
from app.modules.hr.department_manager_status import account_statuses
from app.modules.hr.headcount_routes import router as headcount_router
from app.modules.hr.deps import (
    HrAccessContext,
    check_sensitive_permission,
    get_hr_scope,
    require_hr_access,
    require_hr_basic,
)
from app.modules.hr.document_generator import generate_onboarding_training_record
from app.modules.hr.employee_sync.routes import router as employee_sync_router
from app.modules.hr.evaluation_document_generator import (
    TrainingEvaluationInput,
    generate_training_evaluation,
)
from app.modules.hr.interview_routes import router as interview_router
from app.modules.hr.resume_screening_routes import router as resume_screening_router
from app.modules.hr.job_requirement_routes import router as job_requirement_router
from app.modules.hr.recruitment_position_info_routes import router as recruitment_position_info_router
from app.modules.hr.employee_info_collection_routes import router as employee_info_collection_router
from app.modules.hr.employee_certificate_routes import router as employee_certificate_router
from app.modules.hr.labor_contract.archive_routes import router as labor_contract_archive_router
from app.modules.hr.labor_contract.departure_contract_routes import (
    router as departure_contract_router,
)
from app.modules.hr.labor_contract.routes import router as labor_contract_router
from app.modules.hr.offboarding.ledger.routes import router as departure_ledger_router
from app.modules.hr.offboarding.routes import router as offboarding_router
from app.modules.hr.probation_routes import router as probation_router
from app.modules.hr.reminder.routes import router as reminder_router
from app.modules.hr.notification_document_generator import (
    generate_training_notification,
)
from app.modules.hr.prejob_document_generator import generate_prejob_training_plan
from app.modules.hr.repository import PerformanceEvaluationRepository
from app.modules.hr.training_template_store import render_training_document
from app.modules.hr.training_department_order import (
    sort_training_departments,
    training_department_order_sql,
)
from app.modules.hr.schemas import (
    AnnualTrainingPlanCreate,
    AnnualTrainingPlanItemBatchUpdate,
    AnnualTrainingPlanItemResponse,
    AnnualTrainingPlanResponse,
    AnnualTrainingPlanUpdate,
    CategoryScoreBatchInput,
    DepartmentCreate,
    DepartmentResponse,
    DepartmentUpdate,
    DepartureRecordCreate,
    DepartureRecordResponse,
    DepartureRecordUpdate,
    DeptTrainingPersonnelResponse,
    EmployeeCreate,
    EmployeeResponse,
    EmployeeUpdate,
    NotificationLogBatchDelete,
    OffboardingRecordCreate,
    OffboardingRecordResponse,
    OffboardingRecordUpdate,
    OnboardingRecordResponse,
    PerformanceCategoryCreate,
    PerformanceCategoryUpdate,
    PerformanceEvaluationCreate,
    PerformanceEvaluationUpdate,
    PerformanceListParams,
    SopCatalogListResponse,
    SopCatalogResponse,
    TrainerListResponse,
    TrainerResponse,
    TrainingLedgerCreate,
    TrainingLedgerPageCreate,
    TrainingLedgerPageResponse,
    TrainingLedgerResponse,
    TrainingLedgerUpdate,
    TrainingNotificationInput,
    TrainingSignInSheetInput,
    TransferCreate,
    _mask_id_card,
    mask_sensitive_fields,
)
from app.modules.hr.service import (
    AnnualTrainingPlanItemService,
    AnnualTrainingPlanService,
    DepartmentService,
    DepartureRecordService,
    EmployeeService,
    OffboardingRecordService,
    OnboardingRecordService,
    PerformanceEvaluationService,
    TrainingLedgerPageService,
    TrainingLedgerService,
)
from app.modules.hr.signin_document_generator import generate_training_sign_in_sheet
from app.modules.hr.sop_training_routes import router as sop_training_router
from app.modules.hr.factory_training_routes import router as factory_training_router
from app.modules.hr.system_settings_routes import router as system_settings_router
from app.modules.hr.title_review.routes import router as title_review_router
from app.modules.hr.training_template_routes import router as training_template_router
from app.modules.hr.user_department_access_routes import router as uda_router
from app.platform.audit.service import record_audit_log
from app.shared.module_api import create_module_router
from app.shared.module_registry import MODULES_BY_CODE
from app.shared.schemas import PageParams

if TYPE_CHECKING:
    # 只作类型注解；运行时在函数里局部导入，和模块内其它取人调用点一致
    from app.modules.hr.training_person import TrainingPerson

router = create_module_router(
    MODULES_BY_CODE["hr"],
    dependencies=[Depends(require_hr_basic)],
)
router.include_router(system_settings_router)
router.include_router(uda_router)
router.include_router(candidate_router)
router.include_router(headcount_router)
router.include_router(interview_router)
router.include_router(resume_screening_router)
router.include_router(job_requirement_router)
router.include_router(recruitment_position_info_router)
router.include_router(employee_info_collection_router)
router.include_router(employee_certificate_router)
router.include_router(labor_contract_router)
router.include_router(labor_contract_archive_router)
router.include_router(departure_contract_router)
router.include_router(offboarding_router)
router.include_router(departure_ledger_router)
router.include_router(probation_router)
router.include_router(analysis_router)
router.include_router(sop_training_router)
router.include_router(training_template_router)
router.include_router(factory_training_router)
router.include_router(title_review_router)
router.include_router(employee_sync_router)
router.include_router(reminder_router)


def get_employee_service(session: AsyncSession = Depends(get_db)) -> EmployeeService:
    return EmployeeService(session)


def get_department_service(
    session: AsyncSession = Depends(get_db),
) -> DepartmentService:
    return DepartmentService(session)


def get_offboarding_service(
    session: AsyncSession = Depends(get_db),
) -> OffboardingRecordService:
    return OffboardingRecordService(session)


def get_onboarding_service(
    session: AsyncSession = Depends(get_db),
) -> OnboardingRecordService:
    return OnboardingRecordService(session)


def get_departure_service(
    session: AsyncSession = Depends(get_db),
) -> DepartureRecordService:
    return DepartureRecordService(session)


def get_training_ledger_service(
    session: AsyncSession = Depends(get_db),
) -> TrainingLedgerService:
    return TrainingLedgerService(session)


def get_training_ledger_page_service(
    session: AsyncSession = Depends(get_db),
) -> TrainingLedgerPageService:
    return TrainingLedgerPageService(session)


def get_annual_training_plan_service(
    session: AsyncSession = Depends(get_db),
) -> AnnualTrainingPlanService:
    return AnnualTrainingPlanService(session)


def get_annual_training_plan_item_service(
    session: AsyncSession = Depends(get_db),
) -> AnnualTrainingPlanItemService:
    return AnnualTrainingPlanItemService(session)


async def _ensure_annual_plan_in_scope(
    plan_id: UUID, hr_scope: HrAccessContext, session: AsyncSession, *,
    factory_access: str = "deny",
):
    """年度计划数据范围校验：受限用户仅可访问授权部门的计划，越界 403。

    厂级计划是全厂性质的培训，对培训管理员开放，按 factory_access（deny / read / write）放开：
    read = 看得到（详情 / 明细 / 导出，与列表接口「厂级培训所有部门可见」一致）；
    write = 还能增删改明细（培训管理员要能在厂级里加培训，2026-12-10），须解析得出部门。
    计划本身的修改、删除不放开。此前详情和明细没放开，列表里点得进、页面却 403 空白。
    """
    if hr_scope.is_unrestricted:
        return None
    row = (await session.execute(
        text("SELECT department FROM hr.annual_training_plans WHERE id = :id AND is_deleted = false"),
        {"id": plan_id},
    )).fetchone()
    if row is None:
        raise HTTPException(404, "年度培训计划不存在")
    if row[0] == "厂级" and factory_access != "deny" and (
        factory_access == "read" or hr_scope.scoped_departments
    ):
        return None
    if row[0] not in hr_scope.scoped_departments:
        raise HTTPException(403, f"数据范围限制：仅可操作授权部门的计划（{row[0]}）")
    return None


async def _ensure_ledger_employee_in_scope(
    session: AsyncSession, hr_scope: HrAccessContext, employee_number: str,
) -> None:
    """按工号校验培训名单行的数据范围（self_only 按本人工号），越界抛 403。

    人员口径 = 培训人员名单（体现/实际部门任一在授权范围内即可）。
    """
    if hr_scope.is_unrestricted:
        return
    if hr_scope.data_scope == "self_only":
        if employee_number != hr_scope.employee_number:
            raise ForbiddenException("数据范围限制：仅可访问本人记录")
        return
    if not hr_scope.scoped_departments:
        raise ForbiddenException("数据范围限制：仅可访问本人相关数据")
    from sqlalchemy import text as _text
    row = (await session.execute(
        _text(
            "SELECT department, actual_department FROM hr.training_roster_profiles "
            "WHERE employee_number = :no AND is_deleted = false LIMIT 1"
        ),
        {"no": employee_number},
    )).fetchone()
    if row is None:
        raise ForbiddenException("数据范围限制：无法确认该记录所属人员（不在培训名单中）")
    if not any(d and d in hr_scope.scoped_departments for d in (row[0], row[1])):
        raise ForbiddenException(f"数据范围限制：仅可操作授权部门记录（{row[0]}）")


async def _ensure_ledger_access(record, hr_scope: HrAccessContext, session: AsyncSession) -> None:
    await _ensure_ledger_employee_in_scope(session, hr_scope, record.employee_number)


def _normalize_qa_lines(full_score, excellent_line, pass_line) -> tuple[int, int]:
    """把优秀/合格线收敛到 [1, 满分] 且合格线 < 优秀线（实现在 qa_auto_scores，导出材料自动生成得分共用一份）。"""
    from app.modules.hr.qa_auto_scores import normalize_score_lines

    return normalize_score_lines(full_score, excellent_line, pass_line)


def _ensure_qa_assessment_access(hr_scope: HrAccessContext, department: str | None) -> None:
    """考核场次数据范围校验：受限用户仅可访问授权部门场次（self_only 无对应场次）。"""
    if hr_scope.is_unrestricted:
        return
    if not hr_scope.scoped_departments:
        raise ForbiddenException("数据范围限制：仅可访问本人相关数据")
    if department not in hr_scope.scoped_departments:
        raise ForbiddenException("数据范围限制：仅可访问本部门考核场次")


# ─── Employee Routes ───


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

    def to_filters(self) -> dict:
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
):
    # 数据范围限制：非全部权限时强制收敛，忽略前端传入的 department 参数
    scoped_departments: set[str] | None = None
    if not hr_scope.is_unrestricted:
        if hr_scope.scoped_departments:
            if len(hr_scope.scoped_departments) == 1:
                department = next(iter(hr_scope.scoped_departments))
            else:
                # 多部门：SQL 层过滤（先过滤后分页，页内容不再稀疏/为空）
                scoped_departments = set(hr_scope.scoped_departments)
        else:
            keyword = hr_scope.employee_number
    filters = field_filters.to_filters()
    employees, total = await service.list_employees(
        department=department,
        status=status,
        keyword=keyword,
        page=page_params.page,
        page_size=page_params.page_size,
        include_uncategorized=include_uncategorized,
        uncategorized_only=uncategorized_only,
        departments=scoped_departments,
        filters=filters or None,
    )
    if not hr_scope.is_unrestricted and not hr_scope.scoped_departments:
        # self_only：keyword 为前缀匹配，再按工号精确收敛到本人
        employees = [e for e in employees if e.employee_number == hr_scope.employee_number]
        total = len(employees)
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
):
    # 数据范围与员工列表一致：unrestricted 全量；多部门 IN 收敛；self_only 收敛到本人档案
    departments: set[str] | None = None
    employee_number: str | None = None
    if not hr_scope.is_unrestricted:
        if hr_scope.scoped_departments:
            departments = set(hr_scope.scoped_departments)
        else:
            employee_number = hr_scope.employee_number
    options = await service.list_filter_options(
        departments=departments, employee_number=employee_number
    )
    return success_response(data=options)


@router.post("/employees", summary="创建员工")
async def create_employee(
    payload: EmployeeCreate,
    service: EmployeeService = Depends(get_employee_service),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
    has_sensitive: bool = Depends(check_sensitive_permission),
):
    hr_scope.ensure_dept_writable([payload.department])
    employee = await service.create_employee(payload)
    return success_response(
        data=mask_sensitive_fields(
            EmployeeResponse.model_validate(employee).model_dump(mode="json"), has_sensitive
        ),
        message="员工创建成功",
        status_code=201,
    )


@router.get("/roster", summary="下载花名册")
async def download_roster(
    department: str | None = Query(None),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
):
    """按部门下载员工花名册（Word）。

    数据源是培训人员名单（脱敏表）：人员与体现部门都取名单，部门口径与培训
    通知/签到表一致（只认体现部门）。名单里没有性别，按工号回查员工档案补上。
    「备注」列写名单上的员工状态（在岗/产假/病假/事假）。
    """
    from app.modules.hr.roster_generator import generate_roster_sync
    from app.modules.hr.training_person import load_export_people

    people, department = await load_export_people(session, hr_scope, department)
    employees = [
        (
            p.name, p.department, p.gender,
            p.education or "", p.hire_date, p.work_status,
        )
        for p in people
    ]
    buffer = await render_training_document(
        session, "roster",
        lambda tb: generate_roster_sync(employees, department, template_bytes=tb),
    )
    filename = f"花名册_{department or '全部'}.docx"
    return StreamingResponse(
        iter([buffer.read()]),
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={"Content-Disposition": f"attachment; filename*=utf-8''{quote(filename)}"}
    )


@router.get("/training-registration", summary="下载个人培训登记表")
async def download_training_registration(
    department: str | None = Query(None),
    employee_number: str | None = Query(None, description="传了就只下载这个人的一页"),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
):
    """下载个人培训登记表（Word）：按部门整包，或只下载某一个人。

    按部门：整个部门合并为一个 docx 文件，每人一页；不选部门下载全部。
    传 employee_number：只下载名单上这个人的那一页（与 department 互斥）。
    数据源是培训人员名单：人员、体现部门、体现岗位、职称、学历、毕业时间、入职日期都取名单
    （与花名册、培训通知同口径）；性别 / 毕业院校 / 专业名单里没有，按工号回查员工档案补上。
    """
    from app.modules.hr.training_person import load_export_people
    from app.modules.hr.training_registration_generator import (
        generate_training_registration_sync,
    )

    if employee_number:
        if department:
            raise HTTPException(400, "「部门」和「工号」只能传一个：按部门整包下载，或只下载一个人")
        # 取人与数据范围校验同其它培训文档（不在名单 404、越权 403）；离职的人不出登记表，同按部门下载
        person = await _require_training_person(session, hr_scope, employee_number)
        if person.status == "离职":
            raise HTTPException(404, f"{person.name}（工号 {employee_number}）已离职，不出个人培训登记表")
        people = [person]
        file_label = "_".join(part for part in (person.name, employee_number) if part)
    else:
        people, department = await load_export_people(session, hr_scope, department)
        if not people:
            # 一个人都没有时模板的 {姓名}/{体现部门} 占位符会原样露出来：直接点名，不给一页空模板
            raise HTTPException(404, f"「{department or '全部'}」在培训人员名单中没有在职人员")
        file_label = department or "全部"
    records = [
        {
            "姓名": p.name or "",
            "性别": p.gender,
            "体现部门": p.department or "",
            "体现岗位": p.position or p.job_category or "未设置",
            "学历": p.education or "",
            "毕业院校": p.school or "",
            "专业": p.major or "",
            "证书": p.qualification_text,  # 模板这一栏的标题是「职 称」：取名单的职称／职业资格
            "毕业时间": str(p.graduation_date) if p.graduation_date else "",
            "入职日期": str(p.hire_date) if p.hire_date else "",
        }
        for p in people
    ]

    buffer = await render_training_document(
        session, "training_registration",
        lambda tb: generate_training_registration_sync(records, template_bytes=tb),
    )
    filename = f"个人培训登记表_{file_label}.docx"
    return StreamingResponse(
        iter([buffer.read()]),
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={"Content-Disposition": f"attachment; filename*=utf-8''{quote(filename)}"}
    )


@router.get("/employees/training-candidates", summary="待培训人员列表")
async def training_candidates(
    keyword: str | None = Query(None, description="姓名或工号关键词"),
    year: int | None = Query(None, ge=1900, le=2999, description="入职年份，不传则不限年份"),
    include_completed: bool = Query(False, description="是否包含已完成入职培训的员工"),
    service: OnboardingRecordService = Depends(get_onboarding_service),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
):
    """入职培训下拉候选：培训人员名单上的非离职人员（数据源是名单，体现部门也取名单）。

    已完成入职培训（培训台账存在入职培训记录表导出写入的记录）的人员默认不返回。
    转岗/晋升等职位变动后需重新培训：异动人员只有异动生效日期之后的完成记录
    才算完成，否则自动重新进入待培训名单；year 命中入职年份或最近异动年份。
    transfers 按生效日期降序，[0] 即最近一次异动。
    毕业院校名单里没有，按工号回查员工档案补上。
    """
    candidates, transfer_map = await service.list_training_candidates(
        hr_scope=hr_scope,
        keyword=keyword,
        year=year,
        include_completed=include_completed,
    )
    # 来源标签与入职台账列表同口径：按工号取入职台账记录的 source
    sources = await service.ledger_sources(
        [p.employee_number for p, _ in candidates if p.employee_number]
    )
    # 年份筛选的选项随候选人一起下发：同一批人、同一个数据范围。以前页面另调入职台账的
    # 筛选选项接口，那个接口要入职台账读权限——纯培训角色没有，年份下拉只剩今年
    years = await service.list_training_candidate_years(
        hr_scope=hr_scope, include_completed=include_completed,
    )
    return success_response(data=[
        {
            # 旧入口按员工档案主键导出，保留；档案里查不到时退回工号
            "id": str(p.id) if p.id else p.employee_number,
            "employee_number": p.employee_number,
            "name": p.name,
            "department": p.department,
            "position": p.position,
            "hire_date": str(p.hire_date) if p.hire_date else None,
            "education": p.education,
            "school": p.school,
            "graduation_date": str(p.graduation_date) if p.graduation_date else None,
            "source": sources.get(p.employee_number) or "新入职",
            "transfers": transfer_map.get(p.employee_number, []),
            "employee_id": str(p.id) if p.id else None,
            "prejob_completed": completed,
        }
        for p, completed in candidates
    ], meta={"years": years})


@router.get("/employees/by-number/{employee_number}", summary="根据工号查询员工")
async def get_employee_by_number(
    employee_number: str,
    service: EmployeeService = Depends(get_employee_service),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
    has_sensitive: bool = Depends(check_sensitive_permission),
):
    employee = await service.get_employee_by_number(employee_number)
    hr_scope.ensure_can_access_employee(employee)
    return success_response(
        data=mask_sensitive_fields(EmployeeResponse.model_validate(employee).model_dump(mode="json"), has_sensitive),
    )


def _build_export_columns() -> list[tuple[str, str]]:
    """按导入模板 _UPLOAD_COLUMN_MAP 的列头顺序构建导出列定义（去重取首个中文名）。

    每项为 (表头, 数据库字段名)。
    """
    from app.modules.hr.service import EmployeeService

    col_map = EmployeeService._UPLOAD_COLUMN_MAP
    seen: set[str] = set()
    columns: list[tuple[str, str]] = []

    # 去重：同一 DB 字段有多个中文别名时，取第一个；
    # feishu_open_id 是同步元数据（「员工账号」列），不进导出
    for header, field in col_map.items():
        if field in seen or field == "feishu_open_id":
            continue
        seen.add(field)
        columns.append((header, field))

    return columns


def _fmt_date(val) -> str:
    """日期 → YYYY-MM-DD 字符串，None → ""。"""
    if val is None:
        return ""
    if hasattr(val, "isoformat"):
        return val.isoformat()
    return str(val)


def _fmt_list(val) -> str:
    """list / JSON 数组 → 逗号拼接字符串。"""
    if val is None:
        return ""
    if isinstance(val, list):
        return ",".join(str(v) for v in val)
    return str(val)


async def _ensure_record_in_scope(hr_scope: HrAccessContext, record: Any) -> None:
    """离职记录数据范围校验：记录按部门归属，越界抛 403。"""
    if hr_scope.is_unrestricted:
        return
    hr_scope.ensure_dept_writable([getattr(record, "department", None)])


def _xlsx_response(wb, filename: str) -> StreamingResponse:
    """openpyxl 工作簿 → xlsx 下载响应（实现在 xlsx_utils，与 headcount 路由共用）。"""
    from app.modules.hr.xlsx_utils import xlsx_response

    return xlsx_response(wb, filename)


@router.get("/employees/export", summary="导出员工档案（Excel）")
async def export_employees(
    department: str | None = Query(None, description="部门筛选（与员工列表同口径）"),
    status: str | None = Query(None, description="状态筛选（与员工列表同口径）"),
    keyword: str | None = Query(None, description="姓名或工号关键词"),
    uncategorized_only: bool = Query(False, description="仅导出「未归类」人员（与员工列表同口径）"),
    field_filters: EmployeeFieldFilterParams = Depends(),
    service: EmployeeService = Depends(get_employee_service),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
):
    """导出员工档案为 Excel 文件（按数据范围限制），列头与导入模板一致（身份证已脱敏）。

    支持与员工列表相同的筛选参数：不传参数时导出全量（历史行为），
    传筛选参数时导出内容与列表当前筛选结果一致。
    """
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font

    # 数据范围收敛与员工列表一致：单部门收敛 department、self_only 按工号
    scoped_departments: set[str] | None = None
    if not hr_scope.is_unrestricted:
        if hr_scope.scoped_departments:
            if len(hr_scope.scoped_departments) == 1:
                department = next(iter(hr_scope.scoped_departments))
            else:
                scoped_departments = set(hr_scope.scoped_departments)
        else:
            keyword = hr_scope.employee_number

    # 复用列表查询的筛选实现（员工表数百行量级，一次取全即可）
    employees, _total = await service.list_employees(
        department=department,
        status=status,
        keyword=keyword,
        uncategorized_only=uncategorized_only,
        page=1,
        page_size=100_000,
        departments=scoped_departments,
        filters=field_filters.to_filters() or None,
    )
    if not hr_scope.is_unrestricted and not hr_scope.scoped_departments:
        # self_only：keyword 为前缀匹配，再按工号精确收敛到本人（同列表端点）
        employees = [e for e in employees if e.employee_number == hr_scope.employee_number]

    export_cols = _build_export_columns()

    wb = Workbook()
    ws = wb.active
    ws.title = "员工档案"

    # 写表头
    for col_idx, (header, _) in enumerate(export_cols, 1):
        cell = ws.cell(row=1, column=col_idx, value=header)
        cell.font = Font(bold=True)
        cell.alignment = Alignment(horizontal="center")

    # 写数据行
    for row_idx, emp in enumerate(employees, 2):
        for col_idx, (_, field_name) in enumerate(export_cols, 1):
            val = getattr(emp, field_name, None)

            # 特殊格式化
            if field_name == "id_card":
                val = _mask_id_card(val)
            elif field_name == "_birth_date":
                # 出生年月：用 birth_year/birth_month/birth_day 拼装
                year = getattr(emp, "birth_year", None)
                month = getattr(emp, "birth_month", None)
                day = getattr(emp, "birth_day", None)
                if year and month and day:
                    val = f"{year}-{month:02d}-{day:02d}"
                elif year and month:
                    val = f"{year}-{month:02d}"
                elif year:
                    val = str(year)
                else:
                    val = ""
            elif isinstance(val, date):
                val = _fmt_date(val)
            elif isinstance(val, list):
                val = _fmt_list(val)

            cell_val = str(val) if val is not None else ""
            ws.cell(row=row_idx, column=col_idx, value=cell_val)

    filename = f"employee_export_{date.today().isoformat()}.xlsx"
    return _xlsx_response(wb, filename)


@router.get("/dashboard/stats", summary="人事仪表盘统计数据")
async def get_dashboard_stats(
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
):
    """返回仪表盘所有统计数据：KPI汇总、学历分布、部门人数、入职统计、离职统计。"""
    from calendar import month_abbr

    from sqlalchemy import or_

    from app.modules.hr.models import DepartureRecord as DepModel
    from app.modules.hr.models import Employee as EmpModel

    def _scoped():
        """数据范围过滤（未分类按实际部门归属），unrestricted 返回 []。

        self_only：按工号过滤到本人（与 apply_list_scope 语义一致）。
        部门范围解析失败时 fail-closed 抛 403，而不是放开成全公司数据。
        """
        if hr_scope.is_unrestricted:
            return []
        if hr_scope.data_scope == "self_only":
            return [EmpModel.employee_number == hr_scope.employee_number]
        if not hr_scope.scoped_departments:
            raise ForbiddenException("数据范围限制：无法确定您的授权部门，请联系管理员")
        return [EmpModel.department.in_(hr_scope.scoped_departments)]

    def _dep_scope_conds():
        """离职记录数据范围：部门快照落在授权范围；unrestricted 返回 []。"""
        if hr_scope.is_unrestricted:
            return []
        if hr_scope.data_scope == "self_only":
            return [DepModel.name == ""]  # self_only 不看离职明细
        return [DepModel.department.in_(hr_scope.scoped_departments)]

    current_year = date.today().year
    current_month = date.today().month

    # 当前月份起止
    month_start = date(current_year, current_month, 1)
    if current_month == 12:
        month_end = date(current_year + 1, 1, 1)
    else:
        month_end = date(current_year, current_month + 1, 1)

    # ── KPI 汇总 ──
    total_employees = (await session.execute(
        select(func.count(EmpModel.id)).where(
            *_scoped(),
            EmpModel.is_deleted == False,  # noqa: E712
        )
    )).scalar() or 0

    # 本月/今日入职离职均直接查名单（KPI 悬停展示姓名+部门），计数取名单长度
    async def _emp_detail(conds: list) -> list[dict]:
        rows = (await session.execute(
            select(EmpModel.name, EmpModel.department).where(*conds)
            .order_by(EmpModel.department, EmpModel.name)
        )).all()
        return [{"name": r.name, "department": r.department or "未分类"} for r in rows]

    async def _dep_detail(conds: list) -> list[dict]:
        rows = (await session.execute(
            select(DepModel.name, DepModel.department).where(*conds)
            .order_by(DepModel.department, DepModel.name)
        )).all()
        return [{"name": r.name, "department": r.department or "未知部门"} for r in rows]

    new_hires_this_month_detail = await _emp_detail([
        *_scoped(),
        EmpModel.is_deleted == False,  # noqa: E712
        EmpModel.hire_date >= month_start,
        EmpModel.hire_date < month_end,
    ])
    new_hires_this_month = len(new_hires_this_month_detail)

    # 本月离职/今日离职：以离职台账（hr.departure_records，飞书离职人员管理表同步）
    # 为权威源——员工档案的 status/departure_date 更新滞后时两边口径不再分裂
    departures_this_month_detail = await _dep_detail([
        *_dep_scope_conds(),
        DepModel.is_deleted == False,  # noqa: E712
        DepModel.offboarding_date >= month_start,
        DepModel.offboarding_date < month_end,
    ])
    departures_this_month = len(departures_this_month_detail)

    # ── 今日入职 / 今日离职 ──
    today = date.today()

    today_hires_detail = await _emp_detail([
        *_scoped(),
        EmpModel.is_deleted == False,  # noqa: E712
        EmpModel.hire_date == today,
    ])
    today_hires = len(today_hires_detail)

    today_departures_detail = await _dep_detail([
        *_dep_scope_conds(),
        DepModel.is_deleted == False,  # noqa: E712
        DepModel.offboarding_date == today,
    ])
    today_departures = len(today_departures_detail)

    # ── 学历分布 ──
    edu_rows = (await session.execute(
        select(EmpModel.education, func.count(EmpModel.id))
        .where(*_scoped(), EmpModel.is_deleted == False)  # noqa: E712
        .group_by(EmpModel.education)
    )).all()
    education_distribution = [
        {"name": r[0] if r[0] else "未知", "value": r[1]}
        for r in edu_rows
    ]

    # ── 部门人数分布 ──
    dept_rows = (await session.execute(
        select(EmpModel.department, func.count(EmpModel.id))
        .where(*_scoped(), EmpModel.is_deleted == False)  # noqa: E712
        .group_by(EmpModel.department)
        .order_by(func.count(EmpModel.id).desc())
    )).all()
    department_distribution = [
        {"name": r[0], "value": r[1]} for r in dept_rows
    ]

    # ── 本年度入职各部门月度统计 ──
    year_start = date(current_year, 1, 1)
    next_year_start = date(current_year + 1, 1, 1)
    hires_by_dept_rows = (await session.execute(
        select(
            func.to_char(EmpModel.hire_date, "YYYY-MM").label("month"),
            EmpModel.department,
            func.count(EmpModel.id),
        )
        .where(
            *_scoped(),
            EmpModel.is_deleted == False,  # noqa: E712
            EmpModel.hire_date >= year_start,
            EmpModel.hire_date < next_year_start,
        )
        .group_by("month", EmpModel.department)
        .order_by("month")
    )).all()
    monthly_hires_by_dept = [
        {"month": r.month, "department": r.department, "value": r[2]}
        for r in hires_by_dept_rows
    ]

    # ── 按员工性质（status_category）分组的月度入职/离职统计（null 归"未填写"）──
    async def _monthly_by_category(date_col, status_cond) -> list[dict]:
        category_expr = func.coalesce(func.nullif(EmpModel.status_category, ""), "未填写")
        rows = (await session.execute(
            select(
                func.to_char(date_col, "YYYY-MM").label("month"),
                category_expr.label("category"),
                func.count(EmpModel.id),
            )
            .where(
                *_scoped(),
                EmpModel.is_deleted == False,  # noqa: E712
                date_col >= year_start,
                date_col < next_year_start,
                *status_cond,
            )
            .group_by("month", "category")
            .order_by("month")
        )).all()
        return [{"month": r.month, "category": r.category, "value": r[2]} for r in rows]

    monthly_hires_by_category = await _monthly_by_category(EmpModel.hire_date, [])

    # 按用工性质分组的月度离职：离职台账口径（employee_category=员工性质快照）
    dep_cat_rows = (await session.execute(
        select(
            func.to_char(DepModel.offboarding_date, "YYYY-MM").label("month"),
            func.coalesce(
                func.nullif(DepModel.employee_category, ""), "未填写",
            ).label("category"),
            func.count(DepModel.id),
        )
        .where(
            *_dep_scope_conds(),
            DepModel.is_deleted == False,  # noqa: E712
            DepModel.offboarding_date >= year_start,
            DepModel.offboarding_date < next_year_start,
        )
        .group_by("month", "category")
        .order_by("month")
    )).all()
    monthly_departures_by_category = [
        {"month": r.month, "category": r.category, "value": r[2]} for r in dep_cat_rows
    ]

    # ── 本年度入职各部门总量（与 monthly_hires_by_dept 同口径，不过滤当前状态）──
    hires_dept_year_rows = (await session.execute(
        select(
            EmpModel.department,
            func.count(EmpModel.id),
        )
        .where(
            *_scoped(),
            EmpModel.is_deleted == False,  # noqa: E712
            EmpModel.hire_date >= year_start,
            EmpModel.hire_date < next_year_start,
        )
        .group_by(EmpModel.department)
        .order_by(func.count(EmpModel.id).desc())
    )).all()
    hires_by_dept_year = [
        {"name": r[0], "value": r[1]} for r in hires_dept_year_rows
    ]

    # ── 本年度离职月度统计（离职台账口径） ──
    dep_rows = (await session.execute(
        select(
            func.to_char(DepModel.offboarding_date, "YYYY-MM").label("month"),
            func.count(DepModel.id),
        )
        .where(
            *_dep_scope_conds(),
            DepModel.is_deleted == False,  # noqa: E712
            DepModel.offboarding_date >= year_start,
            DepModel.offboarding_date < next_year_start,
        )
        .group_by("month")
        .order_by("month")
    )).all()
    monthly_departures = [
        {"month": r.month, "value": r[1]} for r in dep_rows
    ]

    # ── 离职月度对比（当年 vs 去年；统一离职台账口径。台账 2026 年建立，
    # 去年为 0 属事实——档案口径的历史离职同样缺失，且今年侧档案数据滞后严重） ──
    dep_cur_rows = (await session.execute(
        select(
            func.to_char(DepModel.offboarding_date, "MM").label("month_num"),
            func.count(DepModel.id),
        )
        .where(
            *_dep_scope_conds(),
            DepModel.is_deleted == False,  # noqa: E712
            DepModel.offboarding_date >= year_start,
            DepModel.offboarding_date < next_year_start,
        )
        .group_by("month_num")
        .order_by("month_num")
    )).all()

    last_year_start = date(current_year - 1, 1, 1)
    last_year_end = date(current_year, 1, 1)
    dep_last_rows = (await session.execute(
        select(
            func.to_char(DepModel.offboarding_date, "MM").label("month_num"),
            func.count(DepModel.id),
        )
        .where(
            *_dep_scope_conds(),
            DepModel.is_deleted == False,  # noqa: E712
            DepModel.offboarding_date >= last_year_start,
            DepModel.offboarding_date < last_year_end,
        )
        .group_by("month_num")
        .order_by("month_num")
    )).all()

    cur_map = {int(r.month_num): r[1] for r in dep_cur_rows}
    last_map = {int(r.month_num): r[1] for r in dep_last_rows}

    monthly_departure_comparison = []
    for m in range(1, 13):
        monthly_departure_comparison.append({
            "month": f"{m:02d}月",
            "label": month_abbr[m],
            "last_year": last_map.get(m, 0),
            "current_year": cur_map.get(m, 0),
        })

    # ── 通用分布查询辅助 ──
    async def _query_distribution(field_name: str) -> list[dict]:
        col = getattr(EmpModel, field_name)
        rows = (await session.execute(
            select(col, func.count(EmpModel.id))
            .where(*_scoped(), EmpModel.is_deleted == False)  # noqa: E712
            .group_by(col)
            .order_by(func.count(EmpModel.id).desc())
        )).all()
        return [{"name": r[0] if r[0] else "未知", "value": r[1]} for r in rows]

    # ── 年龄区间分布（从出生年份动态计算，4 段区间与看板设计稿对齐）──
    current_year = date.today().year
    dynamic_age = current_year - EmpModel.birth_year  # 近似年龄，用于区间统计
    age_ranges = [(0, 25, "18-25岁"), (25, 35, "26-35岁"), (35, 45, "36-45岁"), (45, 999, "46岁以上")]
    age_distribution = []
    for lo, hi, label in age_ranges:
        cnt = (await session.execute(
            select(func.count(EmpModel.id)).where(
                *_scoped(),
                EmpModel.is_deleted == False,  # noqa: E712
                EmpModel.birth_year > 0,
                dynamic_age >= lo,
                dynamic_age < hi,
            )
        )).scalar() or 0
        age_distribution.append({"name": label, "value": cnt})

    # ── 入职时长（司龄）分布 ──
    tenure_ranges = [
        (0, 1, "不足1年"), (1, 3, "1~3年"), (3, 5, "3~5年"),
        (5, 10, "5~10年"), (10, 15, "10~15年"), (15, 20, "15~20年"),
        (20, 999, "20年以上"),
    ]
    tenure_distribution = []
    for lo, hi, label in tenure_ranges:
        lo_date = date(current_year - hi + 1, 1, 1)
        hi_date = date(current_year - lo + 1, 1, 1)
        cnt = (await session.execute(
            select(func.count(EmpModel.id)).where(
                *_scoped(),
                EmpModel.is_deleted == False,  # noqa: E712
                EmpModel.hire_date > lo_date,
                EmpModel.hire_date <= hi_date,
            )
        )).scalar() or 0
        tenure_distribution.append({"name": label, "value": cnt})

    gender_distribution = await _query_distribution("gender")
    level_distribution = await _query_distribution("level")
    position_distribution = await _query_distribution("position")
    job_category_distribution = await _query_distribution("job_category")
    marital_status_distribution = await _query_distribution("marital_status")
    household_type_distribution = await _query_distribution("household_type")
    hr_analysis_distribution = await _query_distribution("hr_analysis")

    # ── 每月入职人数（总计，不分部门）──
    monthly_hires_rows = (await session.execute(
        select(
            func.to_char(EmpModel.hire_date, "YYYY-MM").label("month"),
            func.count(EmpModel.id),
        )
        .where(
            *_scoped(),
            EmpModel.is_deleted == False,  # noqa: E712
            EmpModel.hire_date >= year_start,
            EmpModel.hire_date < next_year_start,
        )
        .group_by("month")
        .order_by("month")
    )).all()
    monthly_hires = [
        {"month": r.month, "value": r[1]} for r in monthly_hires_rows
    ]

    # ── 2026年离职各部门统计（离职台账口径） ──
    dep_by_dept_rows = (await session.execute(
        select(
            DepModel.department,
            func.count(DepModel.id),
        )
        .where(
            *_dep_scope_conds(),
            DepModel.is_deleted == False,  # noqa: E712
            DepModel.offboarding_date >= year_start,
            DepModel.offboarding_date < next_year_start,
        )
        .group_by(DepModel.department)
        .order_by(func.count(DepModel.id).desc())
    )).all()
    departures_by_dept = [
        {"name": r[0], "value": r[1]} for r in dep_by_dept_rows
    ]

    # ── 扩展指标：试用期/司龄/合同预警/留存/离职深度分析 ──
    from datetime import timedelta as _td

    # 试用期人数
    probation_count = (await session.execute(
        select(func.count(EmpModel.id)).where(
            *_scoped(), EmpModel.is_deleted == False,  # noqa: E712
            EmpModel.status == "试用期",
        )
    )).scalar() or 0

    # 平均司龄（年，按入职日期动态计算）
    avg_tenure = 0.0
    hire_rows = (await session.execute(
        select(EmpModel.hire_date).where(
            *_scoped(), EmpModel.is_deleted == False,  # noqa: E712
            EmpModel.hire_date.is_not(None),
        )
    )).scalars().all()
    if hire_rows:
        avg_tenure = round(sum((today - h).days for h in hire_rows) / len(hire_rows) / 365, 1)

    # 本月净增
    net_growth = (new_hires_this_month or 0) - (departures_this_month or 0)

    # 编制维度：部门定编表（hr.headcount_plans，飞书定编数表同步）为权威源；
    # 未绑定定编表（空表，如生产未配置时）回退旧的岗位级 positions.headcount 合计。
    # 达成率分子用在编（status != 离职），与编制管理页口径一致——总人数 KPI
    # 仍按用户拍板的全量镜像口径（含离职），两者语义不同互不影响。
    from app.modules.hr.models import HeadcountPlan, HrPosition

    plan_q = select(HeadcountPlan.department, HeadcountPlan.department_quota).where(
        HeadcountPlan.is_deleted == False,  # noqa: E712
    )
    if not hr_scope.is_unrestricted and hr_scope.data_scope != "self_only":
        plan_q = plan_q.where(HeadcountPlan.department.in_(hr_scope.scoped_departments))
    plan_rows = (await session.execute(plan_q)).all()

    active_counts: dict[str, int] = {}
    if plan_rows:
        active_rows = (await session.execute(
            select(EmpModel.department, func.count(EmpModel.id))
            .where(
                *_scoped(),
                EmpModel.is_deleted == False,  # noqa: E712
                EmpModel.status != "离职",
            )
            .group_by(EmpModel.department)
        )).all()
        active_counts = {dept: int(cnt) for dept, cnt in active_rows}

    if plan_rows:
        quota_total = sum(int(q or 0) for _, q in plan_rows)
        total_active = sum(
            active_counts.get(dept, 0) for dept, _q in plan_rows
        )
        headcount_by_dept = [
            {
                "name": dept,
                "quota": int(q or 0),
                "actual": active_counts.get(dept, 0),
            }
            for dept, q in plan_rows
        ]
        headcount_by_dept.sort(key=lambda r: r["quota"], reverse=True)
    else:
        quota_q = select(func.coalesce(func.sum(HrPosition.headcount), 0)).where(
            HrPosition.is_deleted == False, HrPosition.headcount.is_not(None)
        )
        if not hr_scope.is_unrestricted and hr_scope.data_scope != "self_only":
            quota_q = quota_q.where(HrPosition.department.in_(hr_scope.scoped_departments))
        quota_total = int((await session.execute(quota_q)).scalar() or 0)
        total_active = total_employees
        headcount_by_dept = []
    quota_rate = round(total_active / quota_total * 100, 1) if quota_total else 0.0

    # 工伤/劳动纠纷年度计数
    from app.modules.hr.models import HrIncidentRecord

    async def _async_incident_count(i_type: str) -> int:
        q = select(func.count(HrIncidentRecord.id)).where(
            HrIncidentRecord.is_deleted == False,
            HrIncidentRecord.incident_type == i_type,
            HrIncidentRecord.occurred_date.like(f"{current_year}%"),
        )
        if not hr_scope.is_unrestricted and hr_scope.data_scope != "self_only":
            q = q.where(HrIncidentRecord.department.in_(hr_scope.scoped_departments))
        return int((await session.execute(q)).scalar() or 0)

    work_injury_count = await _async_incident_count("work_injury")
    labor_dispute_count = await _async_incident_count("labor_dispute")

    # 绩效等级分布（按部门月度评估 final_score：优秀≥90/佳≥80/尚可≥70/差<70）
    from app.modules.hr.models import MonthlyPerformanceEvaluation as PerfEval

    perf_q = select(PerfEval.final_score, PerfEval.department).where(
        PerfEval.is_deleted == False, PerfEval.final_score.is_not(None)
    )
    if not hr_scope.is_unrestricted and hr_scope.data_scope != "self_only":
        perf_q = perf_q.where(PerfEval.department.in_(hr_scope.scoped_departments))
    perf_rows = (await session.execute(perf_q)).all()
    perf_grades = {"优秀(≥90)": 0, "佳(≥80)": 0, "尚可(≥70)": 0, "差(<70)": 0}
    for score, _dept in perf_rows:
        s = float(score or 0)
        if s >= 90:
            perf_grades["优秀(≥90)"] += 1
        elif s >= 80:
            perf_grades["佳(≥80)"] += 1
        elif s >= 70:
            perf_grades["尚可(≥70)"] += 1
        else:
            perf_grades["差(<70)"] += 1
    performance_grade_distribution = [{"name": k, "value": v} for k, v in perf_grades.items()]
    underperforming_count = perf_grades["差(<70)"]

    # 已完成绩效评估的部门数（有 final_score 的评估数，去重按评估记录计）
    performance_submitted_count = len(perf_rows)

    # 合同到期预警（30/60/90 天三档）
    contract_expiry = []
    for days, label in [(30, "30天内"), (60, "31-60天"), (90, "61-90天")]:
        lo = today + _td(days=(0 if days == 30 else (30 if days == 60 else 61)))
        hi = today + _td(days=days)
        cnt = (await session.execute(
            select(func.count(EmpModel.id)).where(
                *_scoped(), EmpModel.is_deleted == False,  # noqa: E712
                EmpModel.contract_end_date >= lo,
                EmpModel.contract_end_date <= hi,
            )
        )).scalar() or 0
        contract_expiry.append({"name": label, "value": cnt})

    # 离职类型分布（offboarding_type）
    dep_type_rows = (await session.execute(
        select(DepModel.offboarding_type, func.count(DepModel.id))
        .where(*_dep_scope_conds(), DepModel.is_deleted == False)  # noqa: E712
        .group_by(DepModel.offboarding_type)
    )).all()
    departure_type_distribution = [
        {"name": r[0] or "未填写", "value": r[1]} for r in dep_type_rows
    ]
    # 主动/被动口径：主动 = 员工个人意愿离职（辞职/个人原因）；
    # 被动/其他 = 辞退/合同到期/退休/退休返聘到期等（飞书源表离职原因选项）
    _ACTIVE_TYPES = {"辞职", "个人原因"}
    active_departures = sum(r[1] for r in dep_type_rows if r[0] and r[0] in _ACTIVE_TYPES)
    passive_departures = sum(r[1] for r in dep_type_rows if r[0] and r[0] not in _ACTIVE_TYPES)
    dep_total = active_departures + passive_departures
    active_departure_rate = round(active_departures / dep_total * 100, 1) if dep_total else 0.0
    passive_departure_rate = round(passive_departures / dep_total * 100, 1) if dep_total else 0.0

    # 离职原因分布（JSON 列需投影为文本才能 GROUP BY；归一化 null/"null"/空 → 未填写）
    from sqlalchemy import Text as SAText

    reason_expr = func.cast(DepModel.offboarding_reason, SAText)
    dep_reason_rows = (await session.execute(
        select(reason_expr, func.count(DepModel.id))
        .where(*_dep_scope_conds(), DepModel.is_deleted == False)  # noqa: E712
        .group_by(reason_expr)
    )).all()
    reason_map: dict[str, int] = {}
    for raw, cnt in dep_reason_rows:
        text = str(raw) if raw is not None else ""
        text = text.strip().strip('"')
        if text in ("", "null", "None"):
            text = "未填写"
        reason_map[text] = reason_map.get(text, 0) + int(cnt)
    departure_reason_distribution = [
        {"name": k, "value": v} for k, v in sorted(reason_map.items(), key=lambda x: -x[1])
    ]

    # 离职司龄分布（工作起始→离职日期，年）
    dep_tenure_rows = (await session.execute(
        select(DepModel.work_start_date, DepModel.offboarding_date)
        .where(*_dep_scope_conds(), DepModel.is_deleted == False,  # noqa: E712
               DepModel.work_start_date.is_not(None), DepModel.offboarding_date.is_not(None))
    )).all()
    tenure_buckets = [("1年以内", 0, 1), ("1-3年", 1, 3), ("3-5年", 3, 5), ("5-10年", 5, 10), ("10年以上", 10, 99)]
    tenure_counts = {label: 0 for label, _, _ in tenure_buckets}
    for ws, off in dep_tenure_rows:
        years = (off - ws).days / 365
        for label, lo, hi in tenure_buckets:
            if lo <= years < hi:
                tenure_counts[label] += 1
                break
    departure_tenure_distribution = [{"name": k, "value": v} for k, v in tenure_counts.items()]

    # 岗位离职 TOP10
    dep_pos_rows = (await session.execute(
        select(DepModel.position, func.count(DepModel.id))
        .where(*_dep_scope_conds(), DepModel.is_deleted == False)  # noqa: E712
        .group_by(DepModel.position)
        .order_by(func.count(DepModel.id).desc())
        .limit(10)
    )).all()
    position_departure_top = [{"name": r[0] or "未填写", "value": r[1]} for r in dep_pos_rows]

    # 各部门离职率（2026 离职人数 / 当前部门人数，%；分母为全体未软删人员，口径与总人数一致）
    dept_headcount_rows = (await session.execute(
        select(EmpModel.department, func.count(EmpModel.id))
        .where(*_scoped(), EmpModel.is_deleted == False)  # noqa: E712
        .group_by(EmpModel.department)
    )).all()
    dept_headcount = {r[0]: r[1] for r in dept_headcount_rows}
    dept_dep_rate_rows = (await session.execute(
        select(DepModel.department, func.count(DepModel.id))
        .where(*_dep_scope_conds(), DepModel.is_deleted == False,  # noqa: E712
               DepModel.offboarding_date >= date(current_year, 1, 1))
        .group_by(DepModel.department)
    )).all()
    dept_departure_rate = []
    for dept, cnt in dept_dep_rate_rows:
        headcount = dept_headcount.get(dept, 0)
        rate = round(cnt / headcount * 100, 1) if headcount else 0.0
        dept_departure_rate.append({"name": dept or "未填写", "value": rate})

    # 月度离职率（2026 每月离职 / 当前在职总数，%）
    monthly_dep_rate = []
    for m in range(1, 13):
        lo = date(current_year, m, 1)
        hi = date(current_year, m + 1, 1) if m < 12 else date(current_year + 1, 1, 1)
        cnt = (await session.execute(
            select(func.count(DepModel.id)).where(
                *_dep_scope_conds(), DepModel.is_deleted == False,  # noqa: E712
                DepModel.offboarding_date >= lo, DepModel.offboarding_date < hi,
            )
        )).scalar() or 0
        monthly_dep_rate.append({
            "month": f"{m}月",
            "value": round(cnt / total_employees * 100, 2) if total_employees else 0.0,
        })

    # 新员工 3/6 个月留存率（入职满 N 个月仍在职 / 入职满 N 个月总数）
    async def _retention(months: int) -> float:
        boundary = today - _td(days=months * 30)
        hired_rows = (await session.execute(
            select(EmpModel.hire_date, EmpModel.departure_date).where(
                *_scoped(), EmpModel.is_deleted == False,  # noqa: E712
                EmpModel.hire_date.is_not(None), EmpModel.hire_date <= boundary,
            )
        )).all()
        if not hired_rows:
            return 0.0
        retained = sum(
            1 for h, d in hired_rows
            if d is None or (d - h).days >= months * 30
        )
        return round(retained / len(hired_rows) * 100, 1)

    retention_distribution = [
        {"name": "3个月留存率(%)", "value": await _retention(3)},
        {"name": "6个月留存率(%)", "value": await _retention(6)},
    ]

    # ── 在职员工平均年龄（从出生年份动态计算）──
    age_avg_result = (await session.execute(
        select(func.avg(current_year - EmpModel.birth_year)).where(
            *_scoped(),
            EmpModel.is_deleted == False,  # noqa: E712
            EmpModel.birth_year > 0,
        )
    )).scalar()
    age_avg = round(float(age_avg_result), 1) if age_avg_result else 0.0

    # 面试统计：今日/本周（周一至周日）未取消面试场数（招聘漏斗参考）
    from datetime import timedelta as _td

    from app.modules.hr.models import Interview as IvModel
    _today = date.today()
    _week_end = _today + _td(days=(6 - _today.weekday()))
    interviews_today = (await session.execute(
        select(func.count(IvModel.id)).where(
            IvModel.is_deleted == False,  # noqa: E712
            IvModel.interview_date == _today,
            IvModel.status != "已取消",
        )
    )).scalar() or 0
    interviews_this_week = (await session.execute(
        select(func.count(IvModel.id)).where(
            IvModel.is_deleted == False,  # noqa: E712
            IvModel.interview_date >= _today,
            IvModel.interview_date <= _week_end,
            IvModel.status != "已取消",
        )
    )).scalar() or 0

    return success_response(data={
        "summary": {
            "interviews_today": interviews_today,
            "interviews_this_week": interviews_this_week,
            "total_employees": total_employees,
            "new_hires_this_month": new_hires_this_month,
            "new_hires_this_month_detail": new_hires_this_month_detail,
            "departures_this_month": departures_this_month,
            "departures_this_month_detail": departures_this_month_detail,
            "today_hires": today_hires,
            "today_hires_detail": today_hires_detail,
            "today_departures": today_departures,
            "today_departures_detail": today_departures_detail,
            "age_avg": age_avg,
            "probation_count": probation_count,
            "avg_tenure": avg_tenure,
            "net_growth_this_month": net_growth,
            "passive_departures": passive_departures,
            "contract_expiry_90": sum(x["value"] for x in contract_expiry),
            "quota_total": quota_total,
            "quota_rate": quota_rate,
            "work_injury_count": work_injury_count,
            "labor_dispute_count": labor_dispute_count,
            "underperforming_count": underperforming_count,
            "performance_submitted_count": performance_submitted_count,
            "active_departure_rate": active_departure_rate,
            "passive_departure_rate": passive_departure_rate,
        },
        "education_distribution": education_distribution,
        "department_distribution": department_distribution,
        "monthly_hires_by_dept": monthly_hires_by_dept,
        "monthly_hires_by_category": monthly_hires_by_category,
        "monthly_departures_by_category": monthly_departures_by_category,
        "hires_by_dept_year": hires_by_dept_year,
        "monthly_hires": monthly_hires,
        "monthly_departures": monthly_departures,
        "monthly_departure_comparison": monthly_departure_comparison,
        "departures_by_dept": departures_by_dept,
        # 各部门编制 vs 在编（部门定编表同步后；空=未绑定定编表）
        "headcount_by_dept": headcount_by_dept,
        "distributions": {
            "gender": gender_distribution,
            "age": age_distribution,
            "level": level_distribution,
            "position": position_distribution,
            "job_category": job_category_distribution,
            "marital_status": marital_status_distribution,
            "household_type": household_type_distribution,
            "hr_analysis": hr_analysis_distribution,
            "tenure": tenure_distribution,
            "departure_type": departure_type_distribution,
            "departure_reason": departure_reason_distribution,
            "departure_tenure": departure_tenure_distribution,
            "dept_departure_rate": dept_departure_rate,
            "retention": retention_distribution,
            "performance_grade": performance_grade_distribution,
        },
        "position_departure_top": position_departure_top,
        "monthly_departure_rate": monthly_dep_rate,
        "contract_expiry": contract_expiry,
    })


@router.get("/employees/{employee_id}", summary="员工详情")
async def get_employee(
    employee_id: UUID,
    service: EmployeeService = Depends(get_employee_service),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
    has_sensitive: bool = Depends(check_sensitive_permission),
    session: AsyncSession = Depends(get_db),
):
    employee = await service.get_employee(employee_id)
    hr_scope.ensure_can_access_employee(employee)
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
):
    employee = await service.get_employee(employee_id)
    hr_scope.ensure_can_access_employee(employee)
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
):
    employee = await service.get_employee(employee_id)
    hr_scope.ensure_can_access_employee(employee)
    await service.delete_employee(employee_id)
    return success_response(message="员工删除成功")


async def _require_training_person(
    session: AsyncSession, hr_scope: HrAccessContext, employee_number: str,
) -> "TrainingPerson":
    """培训文档的取人：培训人员名单上没有这个工号 = 培训数据里没有这个人（不回落员工档案）。"""
    from app.modules.hr.training_person import (
        ensure_training_person_in_scope,
        load_training_person,
    )

    person = await load_training_person(session, employee_number)
    if person is None:
        raise HTTPException(status_code=404, detail=f"培训人员名单里没有工号 {employee_number}")
    ensure_training_person_in_scope(hr_scope, person)
    return person


@router.get(
    "/employees/{employee_number}/onboarding-training-record",
    summary="导出员工入职培训记录",
)
async def export_onboarding_training_record(
    employee_number: str,
    hr_scope: HrAccessContext = Depends(get_hr_scope),
    session: AsyncSession = Depends(get_db),
):
    """根据工号自动生成并下载入职培训记录 Word 文档（人员信息取自培训人员名单）。"""
    person = await _require_training_person(session, hr_scope, employee_number)
    try:
        buffer: BytesIO = await render_training_document(
            session, "training_record",
            lambda tb: generate_onboarding_training_record(person, template_bytes=tb),
        )
    except FileNotFoundError as e:
        raise HTTPException(status_code=400, detail=str(e))

    def _iterfile():
        buffer.seek(0)
        yield buffer.read()

    filename = f"onboarding_training_record_{person.employee_number}.docx"
    return StreamingResponse(
        _iterfile(),
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


class TrainingItem(BaseModel):
    sop_number: str = ""
    file_name: str = ""
    content: str = ""
    method: str = ""
    trainer: str = ""
    plan_date: str = ""


class TrainingExportRequest(BaseModel):
    training_items: list[TrainingItem] = []
    # 培训岗位：传入时文档里的「体现岗位」写它，而不是员工实际岗位
    training_position: str | None = None


@router.post(
    "/employees/{employee_number}/onboarding-training-record",
    summary="导出员工入职培训记录（带培训项）",
)
async def export_onboarding_training_record_with_items(
    employee_number: str,
    body: TrainingExportRequest,
    hr_scope: HrAccessContext = Depends(get_hr_scope),
    session: AsyncSession = Depends(get_db),
):
    """根据工号和前端选中的培训项，生成入职培训记录 Word 文档（人员信息取自培训人员名单）。"""
    person = await _require_training_person(session, hr_scope, employee_number)
    items = [it.model_dump() for it in body.training_items]
    try:
        buffer: BytesIO = await render_training_document(
            session, "training_record",
            lambda tb: generate_onboarding_training_record(person, training_items=items, template_bytes=tb),
        )
    except FileNotFoundError as e:
        raise HTTPException(status_code=400, detail=str(e))

    def _iterfile():
        buffer.seek(0)
        yield buffer.read()

    filename = f"onboarding_training_record_{person.employee_number}.docx"
    return StreamingResponse(
        _iterfile(),
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.post(
    "/employees/{employee_number}/training-record",
    summary="导出新员工培训记录",
)
async def export_training_record(
    employee_number: str,
    body: TrainingExportRequest,
    hr_scope: HrAccessContext = Depends(get_hr_scope),
    session: AsyncSession = Depends(get_db),
):
    """根据工号和培训项，生成新员工培训记录 Word 文档（人员信息取自培训人员名单）。"""
    from app.modules.hr.training_record_generator import generate_training_record


    person = await _require_training_person(session, hr_scope, employee_number)
    items = [it.model_dump() for it in body.training_items]
    # 转岗/晋升员工按最近一次异动的目标部门/岗位出文档（HR 显式选的培训岗位优先）
    eff_dept, eff_pos = await _effective_position_fields(session, person)
    try:
        buffer: BytesIO = await render_training_document(
            session, "training_record",
            lambda tb: generate_training_record(
                person, training_items=items,
                training_position=body.training_position or eff_pos,
                department=eff_dept,
                template_bytes=tb,
            ),
        )
    except FileNotFoundError as e:
        raise HTTPException(status_code=400, detail=str(e))

    def _iterfile():
        buffer.seek(0)
        yield buffer.read()

    filename = f"training_record_{person.employee_number}.docx"
    return StreamingResponse(
        _iterfile(),
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.post(
    "/employees/{employee_number}/work-permit",
    summary="导出员工上岗证",
)
async def export_work_permit(
    employee_number: str,
    body: TrainingExportRequest,
    hr_scope: HrAccessContext = Depends(get_hr_scope),
    session: AsyncSession = Depends(get_db),
):
    """根据工号和培训项，生成上岗证 Word 文档（人员信息取自培训人员名单）。"""
    from app.modules.hr.work_permit_generator import generate_work_permit

    person = await _require_training_person(session, hr_scope, employee_number)
    items = [it.model_dump() for it in body.training_items]
    # 转岗/晋升员工上岗证的「体现部门」按最近一次异动的目标部门
    eff_dept, _ = await _effective_position_fields(session, person)
    try:
        buffer: BytesIO = await render_training_document(
            session, "work_permit",
            lambda tb: generate_work_permit(
                person, training_items=items, department=eff_dept, template_bytes=tb,
            ),
        )
    except FileNotFoundError as e:
        raise HTTPException(status_code=400, detail=str(e))

    def _iterfile():
        buffer.seek(0)
        yield buffer.read()

    filename = f"work_permit_{person.employee_number}.docx"
    return StreamingResponse(
        _iterfile(),
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


class PrejobTrainingItems(BaseModel):
    training_items: list[dict] = []
    # 培训岗位：传入时文档里的「体现岗位」写它，而不是员工实际岗位
    training_position: str | None = None


async def _latest_transfer(session: AsyncSession, employee):
    """员工最近一次异动记录（晋升/转岗/产假复岗，按生效日期取最新）；无则 None。"""
    from app.modules.hr.models import TransferRecord
    return (await session.execute(
        select(TransferRecord).where(
            TransferRecord.employee_id == employee.id,
            TransferRecord.is_deleted == False,  # noqa: E712
        ).order_by(TransferRecord.effective_date.desc()).limit(1)
    )).scalar_one_or_none()


async def _effective_position_fields(
    session: AsyncSession, employee,
) -> tuple[str | None, str | None]:
    """转岗/晋升员工的「有效部门/岗位」：最近一次异动的目标部门/岗位优先。

    异动记录只落历史、不回写档案（档案部门靠飞书同步/手工更新），同步跟进前
    培训内容与导出文档应按异动后的岗位口径取值。无异动记录返回 (None, None)。
    """
    t = await _latest_transfer(session, employee)
    if not t:
        return None, None
    return t.to_department or None, t.to_position or None


async def _sync_prejob_plan_to_ledger(
    session: AsyncSession, emp_no: str, training_items: list[dict]
) -> int:
    """岗前培训计划导出时同步到培训台账。

    幂等：同员工 + 同课程 + 来源 prejob 只建一条（重复导出不重复建）。
    计划日期不可解析时用当天。
    """
    synced = 0
    for item in training_items:
        subject = str(item.get("training_category") or "").strip()
        if not subject:
            continue
        exist = (await session.execute(
            text(
                "SELECT 1 FROM hr.training_ledgers "
                "WHERE employee_number = :en AND training_subject = :sub "
                "AND source_type = 'prejob' AND is_deleted = false LIMIT 1"
            ),
            {"en": emp_no, "sub": subject},
        )).first()
        if exist:
            continue
        plan_date_raw = str(item.get("plan_date") or "").strip()
        try:
            train_date = date.fromisoformat(plan_date_raw[:10])
        except ValueError:
            train_date = date.today()
        await session.execute(
            text(
                "INSERT INTO hr.training_ledgers "
                "(id, employee_number, training_date, training_subject, training_method, trainer, source_type) "
                "VALUES (gen_random_uuid(), :en, :d, :sub, :method, :trainer, 'prejob')"
            ),
            {
                "en": emp_no,
                "d": train_date,
                "sub": subject,
                "method": str(item.get("training_method") or "") or None,
                "trainer": str(item.get("trainer") or "") or None,
            },
        )
        synced += 1
    if synced:
        await session.commit()
    return synced


@router.post(
    "/employees/{employee_id}/prejob-training-plan",
    summary="导出员工岗前培训计划",
)
async def export_prejob_training_plan(
    employee_id: str,
    payload: PrejobTrainingItems | None = None,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
):
    """生成并下载岗前培训计划 Word 文档。

    人员信息（姓名 / 体现部门 / 岗位 / 入职日期 / 学历 / 毕业时间）取自培训人员名单；
    「证书」栏（人员分类）优先取入职台账记录，没有再取员工档案。
    支持 POST 传入前端填写的培训项（含计划完成日期、培训师、培训方式）。
    """
    from dataclasses import replace

    from app.modules.hr.models import Employee, OnboardingRecord, PositionTraining
    from app.modules.hr.training_person import (
        ensure_training_person_in_scope,
        load_training_person,
    )

    # 兼容 UUID（旧入口，员工档案主键）与工号（培训名单选人）：统一解析成工号
    employee_number = employee_id
    try:
        emp_uuid = UUID(employee_id)
    except (TypeError, ValueError):
        emp_uuid = None
    if emp_uuid is not None:
        looked_up = (await session.execute(
            select(Employee.employee_number).where(
                Employee.id == emp_uuid, Employee.is_deleted == False,  # noqa: E712
            )
        )).scalar_one_or_none()
        if not looked_up:
            raise HTTPException(404, f"员工不存在：{employee_id}")
        employee_number = looked_up
    person = await load_training_person(session, employee_number)
    if person is None:
        raise HTTPException(404, f"培训人员名单里没有工号：{employee_number}")
    ensure_training_person_in_scope(hr_scope, person)

    # 「证书」栏写人员分类：入职台账记录优先，没有入职台账行时取员工档案
    record = (await session.execute(
        select(OnboardingRecord).where(
            OnboardingRecord.employee_number == person.employee_number,
            OnboardingRecord.is_deleted == False,  # noqa: E712
        )
    )).scalar_one_or_none()
    if record is not None and record.classification:
        person = replace(
            person, archive=replace(person.archive, classification=record.classification),
        )
    emp_no = person.employee_number
    dept = person.department
    pos = person.position

    # 转岗/晋升员工按最近一次异动的目标部门/岗位（异动记录不回写档案，
    # 档案/入职台账同步跟进前按异动口径取培训内容与文档字段）；
    # 类别同步用异动类型（如 转岗/产假复岗），不再写「新员工」
    latest_t = await _latest_transfer(session, person)
    eff_dept = latest_t.to_department if latest_t else None
    eff_pos = latest_t.to_position if latest_t else None
    transfer_category = latest_t.transfer_type if latest_t else None
    dept = eff_dept or dept
    pos = eff_pos or pos

    # 指定了培训岗位时，后面按培训岗位查关联培训内容
    if payload and payload.training_position:
        pos = payload.training_position

    # 前端传了培训项则优先用，否则查数据库
    if payload and payload.training_items:
        training_items = [
            {
                "training_category": item.get("content", "") or item.get("file_name", ""),
                "trainer": item.get("trainer", ""),
                "training_method": item.get("method", ""),
                "plan_date": item.get("plan_date", ""),
            }
            for item in payload.training_items
        ]
    else:
        # 查询岗位培训内容（精确匹配优先，无结果时模糊匹配）
        training_rows = (await session.execute(
            select(PositionTraining).where(
                PositionTraining.department == dept,
                PositionTraining.position_name == pos,
                PositionTraining.is_deleted == False,
            ).order_by(PositionTraining.sort_order)
        )).scalars().all()

        if not training_rows:
            training_rows = (await session.execute(
                select(PositionTraining).where(
                    PositionTraining.department == dept,
                    PositionTraining.position_name.ilike(f"%{pos}%"),
                    PositionTraining.is_deleted == False,
                ).order_by(PositionTraining.sort_order)
            )).scalars().all()

        training_items = [
            {
                "training_category": t.training_category or "",
                "trainer": t.trainer or "",
                "training_method": t.training_method or "",
                "plan_date": "",
            }
            for t in training_rows
        ]

    try:
        buffer: BytesIO = await render_training_document(
            session, "prejob_plan",
            lambda tb: generate_prejob_training_plan(
                person, training_items, pos,
                department=dept, transfer_type=transfer_category,
                template_bytes=tb,
            ),
        )
    except FileNotFoundError as e:
        raise HTTPException(status_code=400, detail=str(e))

    # 导出时自动同步培训台账（幂等：同员工同课程同来源只建一条）
    synced = await _sync_prejob_plan_to_ledger(
        session, emp_no, training_items
    )

    def _iterfile():
        buffer.seek(0)
        yield buffer.read()

    filename = f"prejob_training_plan_{emp_no}.docx"
    return StreamingResponse(
        _iterfile(),
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "X-Synced-Count": str(synced),
        },
    )




@router.get("/employee-varieties", summary="获取部门品种列表（去重）")
async def list_employee_varieties(
    department: str = Query(...),
    session: AsyncSession = Depends(get_db),
):
    """获取指定部门名单人员的品种列表（去重），用于签到表二级筛选。

    人员口径 = 培训人员名单（脱敏独立数据集），只认体现部门
    （与按部门带入人员的口径一致，兼任部门不参与）；
    「厂级」= 全厂培训，取写了真实体现部门的人（「未分类」不是体现部门、不算）。
    """
    from app.modules.hr.models import TrainingRosterProfile
    conditions = [
        TrainingRosterProfile.is_deleted == False,
        TrainingRosterProfile.status == '在职',
    ]
    if department == "厂级":
        conditions += [
            TrainingRosterProfile.department.isnot(None),
            TrainingRosterProfile.department != "",
            TrainingRosterProfile.department != "未分类",
        ]
    else:
        conditions.append(TrainingRosterProfile.department == department)
    rows = (await session.execute(
        select(TrainingRosterProfile.variety, TrainingRosterProfile.concurrent_variety)
        .where(*conditions)
    )).all()
    varieties: list[str] = []
    for variety, concurrent in rows:
        for raw in (variety, concurrent):
            if not raw:
                continue
            for v in str(raw).split("、"):
                v = v.strip()
                if v and v != "——" and v not in varieties:
                    varieties.append(v)
    return success_response(data=sorted(varieties))


async def _query_leave_counts(
    session: AsyncSession,
    department: str,
    employee_numbers: list[str] | None = None,
) -> tuple[int, int]:
    """统计部门病假/产假人数（无则 0），供通知/签到表人数栏展示。

    人员口径 = 培训人员名单（脱敏独立数据集），只认体现部门；
    「厂级」= 全厂培训，取写了真实体现部门的人（「未分类」不是体现部门、不算）。
    employee_numbers 提供时只统计名单内的人——厂级一级培训的应出席名单是
    合成名单（勾选部门全员+三角色），按全厂统计口径不再适用。
    """
    sick = maternity = 0
    try:
        if employee_numbers:
            from app.modules.hr.models import TrainingRosterProfile

            result = await session.execute(
                select(TrainingRosterProfile.status, func.count())
                .where(
                    TrainingRosterProfile.is_deleted == False,  # noqa: E712
                    TrainingRosterProfile.employee_number.in_(employee_numbers),
                    TrainingRosterProfile.status.in_(("病假", "产假")),
                )
                .group_by(TrainingRosterProfile.status)
            )
        else:
            result = await session.execute(
                text(
                    "SELECT status, count(*) FROM hr.training_roster_profiles "
                    "WHERE ((:dept = '厂级' AND department IS NOT NULL "
                    "AND department NOT IN ('', '未分类')) OR department = :dept) "
                    "AND is_deleted = false "
                    "AND status IN ('病假', '产假') GROUP BY status"
                ),
                {"dept": department},
            )
        for row in result.fetchall():
            if row[0] == "病假":
                sick = row[1]
            elif row[0] == "产假":
                maternity = row[1]
    except Exception:
        pass
    return sick, maternity


@router.post("/training-sign-in-sheet", summary="生成培训签到表")
async def export_training_sign_in_sheet(
    payload: TrainingSignInSheetInput,
    session: AsyncSession = Depends(get_db),
):
    """根据填写的培训信息自动生成培训签到表 Word 文档。

    超过一页时表格自动续页（表头行每页重复），全部人在同一个 docx 里。
    """
    sick, maternity = await _query_leave_counts(
        session, payload.department, employee_numbers=payload.employee_numbers or None
    )
    payload.sick_count = sick
    payload.maternity_count = maternity
    safe_date = str(payload.training_date).replace("-", "")
    try:
        buffer: BytesIO = await render_training_document(
            session, "training_signin_sheet",
            lambda tb: generate_training_sign_in_sheet(payload, template_bytes=tb),
        )
    except FileNotFoundError as e:
        raise HTTPException(status_code=400, detail=str(e))

    def _iterfile():
        buffer.seek(0)
        yield buffer.read()

    safe_filename = f"training_sign_in_sheet_{safe_date}.docx"

    return StreamingResponse(
        _iterfile(),
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={
            "Content-Disposition": f"attachment; filename=\"{safe_filename}\"; filename*=utf-8''{quote('培训签到表_' + safe_date + '.docx')}"
        },
    )


class AssessmentScoreInput(BaseModel):
    training_content: str = ""
    training_date: str = ""
    department: str = ""
    scores: list[dict] = []


@router.post("/training-assessment-scores/export", summary="导出实操考核成绩单")
async def export_assessment_scores(payload: AssessmentScoreInput):
    """根据填写的培训信息和员工成绩，生成实操考核成绩单 Word 文档。"""
    from app.modules.hr.assessment_score_generator import (
        generate_assessment_score_sheet,
    )

    buf = generate_assessment_score_sheet(
        training_content=payload.training_content,
        training_date=payload.training_date,
        department=payload.department,
        scores=payload.scores,
    )
    safe_date = payload.training_date.replace("-", "") if payload.training_date else "nodate"

    return StreamingResponse(
        iter([buf.read()]),
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={
            "Content-Disposition": f"attachment; filename*=utf-8''{quote(f'考核成绩单_{safe_date}.docx')}"
        },
    )


@router.post("/training-notification", summary="生成培训通知")
async def export_training_notification(
    payload: TrainingNotificationInput,
    service: TrainingLedgerService = Depends(get_training_ledger_service),
    session: AsyncSession = Depends(get_db),
):
    """根据填写的培训信息生成培训通知 Word 文档。培训台账需通过「添加到培训台账」按钮手动录入。"""
    sick, maternity = await _query_leave_counts(
        session, payload.department, employee_numbers=payload.employee_numbers or None
    )
    payload.sick_count = sick
    payload.maternity_count = maternity
    try:
        buffer: BytesIO = await render_training_document(
            session, "training_notification",
            lambda tb: generate_training_notification(payload, template_bytes=tb),
        )
    except FileNotFoundError as e:
        raise HTTPException(status_code=400, detail=str(e))

    def _iterfile():
        buffer.seek(0)
        yield buffer.read()

    safe_date = str(payload.training_date).replace("-", "")
    filename = f"training_notification_{safe_date}.docx"
    return StreamingResponse(
        _iterfile(),
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.post("/training-notification/generate-assessment", summary="AI生成考核题目（仅笔试）")
async def generate_assessment_questions(
    file: UploadFile,
    assessment_method: str = Form("笔试"),
    subject: str = Form(""),
    session: AsyncSession = Depends(get_db),
):
    """上传培训材料文件，AI 自动生成笔试试卷（结果同步入共享题库）。问答考核不再 AI 出题，改从题库选题。"""
    if not file.filename:
        raise HTTPException(400, "请上传文件")
    if assessment_method != "笔试":
        raise HTTPException(400, "问答考核已停用 AI 出题，请从题库选题")
    try:
        content = await file.read()
        # 尝试解码文件内容（入平台文件统一 .docx；旧版 .doc 不处理，提示另存）
        text = ""
        if file.filename.endswith(".txt"):
            text = content.decode("utf-8")
        elif file.filename.endswith(".docx"):
            from io import BytesIO

            from docx import Document
            doc = Document(BytesIO(content))
            text = "\n".join(p.text for p in doc.paragraphs if p.text.strip())
        elif file.filename.endswith(".doc"):
            raise HTTPException(400, "暂不支持旧版 .doc：请用 Word 另存为 .docx（或 .txt）后上传")
        else:
            text = content.decode("utf-8", errors="ignore")

        if not text.strip():
            raise HTTPException(400, "无法提取文件内容，请确认文件不为空")

        # 截断过长文本
        text = text[:8000]

        # 使用 AI 生成题目
        from app.modules.hr.ai_service import AiChatService
        from app.modules.hr.config import HR_AI_API_KEY, HR_AI_MODEL
        api_key = HR_AI_API_KEY
        model = HR_AI_MODEL or "deepseek-chat"

        if api_key:
            service = AiChatService(api_key=api_key, model=model)
            prompt = f"""你是一个药厂培训考核出题人。根据以下培训材料生成4道选择题，参考题库风格：

风格要求（非常重要）：
1. 题目简短精炼，10-20字以内，直接问操作要点或关键知识
2. 答案简洁明了，15字以内，一句话说清
3. 参考示例：问"调平依据什么工具？"答"使用水平尺"、问"拿取砝码需佩戴什么？"答"佩戴手套操作"
4. 每题10分，总计40分
5. 题目必须基于材料内容，不要编造

请以JSON格式返回：
{{
  "title": "考核标题",
  "total_score": 40,
  "questions": [
    {{"type": "问答", "question": "简短题目", "answer": "简短答案", "score": 10}}
  ]
}}

培训主题：{subject}
培训材料：
{text}"""

            messages = [{"role": "user", "content": prompt}]
            full_response = ""
            async for chunk in service.stream_chat(messages):
                if chunk.get("type") == "content":
                    full_response += chunk["text"]

            import json
            json_start = full_response.find("{")
            json_end = full_response.rfind("}") + 1
            if json_start >= 0 and json_end > json_start:
                result = json.loads(full_response[json_start:json_end])
            else:
                raise ValueError("AI 返回格式无法解析")
        else:
            raise HTTPException(400, "服务端未配置 HR_AI_API_KEY，无法生成笔试试卷")

        # 生成结果同步入共享题库（AI生成来源），考核矩阵/题库选题可复用；
        # 题库写入失败不连累生成结果
        from app.modules.hr.ai_exam_service import save_questions_to_bank

        questions = result.get("questions") or []
        try:
            bank_inserted = await save_questions_to_bank(
                session, questions, subject or "培训考核", subject=subject or ""
            )
        except Exception:
            import logging
            logging.getLogger(__name__).warning("题库写入失败，不影响生成结果", exc_info=True)
            await session.rollback()
            bank_inserted = 0
        return success_response(data={**result, "bank_inserted": bank_inserted}, message=f"生成成功，{bank_inserted} 题已入题库")
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(500, f"生成失败: {str(e)}")


@router.post("/training-evaluations/export-admin", summary="导出培训效果评估表（台账管理端）")
async def export_training_evaluation_admin(
    department: str = Form(""),
    training_subject: str = Form(""),
    training_date: str = Form(""),
    training_method: str = Form(""),
    trainer_name: str = Form(""),
    assessment_method: str = Form(""),
    expected_count: int = Form(0),
    actual_count: int = Form(0),
    exam_count: int = Form(0),
    excellent_count: int = Form(0),
    qualified_count: int = Form(0),
    unqualified_count: int = Form(0),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
):
    """导出培训效果评估表，自动关联年度计划和台账成绩。"""
    # 导出会带出员工姓名/成绩，按数据范围收敛部门参数
    department = hr_scope.resolve_export_department(department or None) or ""
    from app.modules.hr.evaluation_document_generator import (
        TrainingEvaluationInput,
        generate_training_evaluation,
    )

    training_date_val = date.fromisoformat(training_date) if training_date else None
    plan_expected = expected_count
    plan_method = training_method or None
    plan_trainer = trainer_name or None
    plan_assessment = assessment_method or None
    plan_duration = None

    # 从年度计划补全空缺数据
    plan_target = None
    if department and training_subject:
        for subj_pat in (training_subject, f"%{training_subject}%", "%"):
            plan_row = (await session.execute(
                text("SELECT pi.trainee_count, pi.assessment_method, pi.training_method, pi.duration_hours, pi.content_and_textbook, pi.target_audience FROM hr.annual_training_plan_items pi JOIN hr.annual_training_plans p ON pi.plan_id = p.id WHERE p.department = :dept AND pi.content_and_textbook ILIKE :subj AND pi.is_deleted = false AND p.is_deleted = false LIMIT 1"),
                {"dept": department, "subj": subj_pat},
            )).fetchone()
            if plan_row:
                if not plan_expected and plan_row[0]:
                    plan_expected = int(plan_row[0])
                plan_assessment = plan_assessment or plan_row[1]
                plan_method = plan_method or plan_row[2]
                plan_duration = plan_duration or plan_row[3]
                plan_target = plan_row[5]  # target_audience
                break

    # 从台账统计成绩（混合文字+数字）
    scores: list = []
    if department and training_subject:
        if department and training_subject:
            scores_result = await session.execute(
                text("SELECT tl.assessment_result FROM hr.training_ledgers tl JOIN hr.training_roster_profiles p ON tl.employee_number = p.employee_number AND p.is_deleted = false WHERE tl.is_deleted = false AND p.department = :dept AND tl.training_subject ILIKE :subj AND tl.assessment_result IS NOT NULL AND tl.assessment_result != ''"),
                {"dept": department, "subj": f"%{training_subject}%"},
            )
            scores = [row[0] for row in scores_result.fetchall() if row[0]]
            if scores:
                exam_count = len(scores)
                excellent = qualified = unqualified = 0
                for s in scores:
                    try:
                        n = float(s)
                        if n >= 90: excellent += 1
                        elif n >= 80: qualified += 1
                        else: unqualified += 1
                    except ValueError:
                        if s in ("不合格", "unqualified", "fail"): unqualified += 1
                        elif s in ("合格", "qualified", "pass"): qualified += 1
                        elif s in ("优秀", "优", "excellent"): excellent += 1
                excellent_count = excellent
                qualified_count = qualified
                unqualified_count = unqualified

    # 从台账查培训对象（学员姓名列表），无则从年度计划取 target_audience
    trainee_names: list[str] = []
    if department and training_subject:
        names_result = await session.execute(
            text("SELECT p.name FROM hr.training_ledgers tl JOIN hr.training_roster_profiles p ON tl.employee_number = p.employee_number AND p.is_deleted = false WHERE tl.is_deleted = false AND p.department = :dept AND tl.training_subject ILIKE :subj"),
            {"dept": department, "subj": f"%{training_subject}%"},
        )
        trainee_names = list(dict.fromkeys(row[0] for row in names_result.fetchall() if row[0]))
    if not trainee_names and plan_target:
        trainee_names = [plan_target]

    # 应到人数：部门在职员工数，排除病假/产假
    sick_count = maternity_count = 0
    if department:
        emp_count = (await session.execute(
            text("SELECT count(*) FROM hr.training_roster_profiles "
                 "WHERE department = :dept "
                 "AND is_deleted = false AND status = '在职'"),
            {"dept": department},
        )).scalar()
        sick_count, maternity_count = await _query_leave_counts(session, department)
        if not emp_count:
            emp_count = (await session.execute(
                text("SELECT count(*) FROM hr.onboarding_records WHERE department = :dept AND is_deleted = false AND is_employed = '是'"),
                {"dept": department},
            )).scalar()
        plan_expected = emp_count or 0

    # 实到人数 = 有成绩的人数（参加考核才算实到）
    actual_count = exam_count

    # 计算参与率和合格率
    participation_rate = None
    pass_rate = None
    if plan_expected and plan_expected > 0:
        participation_rate = f"{round(actual_count / plan_expected * 100)}%"
    if exam_count and exam_count > 0:
        pass_count = (excellent_count or 0) + (qualified_count or 0)
        pass_rate = f"{round(pass_count / exam_count * 100)}%"

    payload = TrainingEvaluationInput(
        subject=training_subject or "培训",
        training_date=training_date_val,
        training_method=plan_method,
        trainer=plan_trainer,
        assessment_method=plan_assessment,
        duration_hours=plan_duration,
        expected_count=plan_expected or None,
        actual_count=actual_count or None,
        # 台账有成绩时统计如实呈现（0 也写 0）；无成绩时统计区留空
        exam_count=exam_count if scores else None,
        excellent_count=excellent_count if scores else None,
        qualified_count=qualified_count if scores else None,
        unqualified_count=unqualified_count if scores else None,
        trainee_names=trainee_names,
        participation_rate=participation_rate,
        pass_rate=pass_rate,
        department=department or None,
        # 没有病假/产假时自动填 0；未按部门统计时才留空
        sick_leave=sick_count if department else None,
        maternity_leave=maternity_count if department else None,
    )
    buffer: BytesIO = await render_training_document(
        session, "training_evaluation",
        lambda tb: generate_training_evaluation(payload, template_bytes=tb),
    )
    safe_date = training_date.replace("-", "") if training_date else "nodate"
    filename = f"training_evaluation_{safe_date}.docx"
    return StreamingResponse(
        iter([buffer.read()]),
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={"Content-Disposition": f"attachment; filename*=utf-8''{quote(filename)}"},
    )


@router.post("/training-evaluation", summary="生成培训效果评估表")
async def export_training_evaluation(
    payload: TrainingEvaluationInput,
    session: AsyncSession = Depends(get_db),
):
    """根据填写的培训信息自动生成培训效果评估表 Word 文档。"""
    buffer: BytesIO = await render_training_document(
        session, "training_evaluation",
        lambda tb: generate_training_evaluation(payload, template_bytes=tb),
    )

    def _iterfile():
        buffer.seek(0)
        yield buffer.read()

    safe_date = str(payload.training_date).replace("-", "") if payload.training_date else "nodate"
    safe_filename = f"training_evaluation_{safe_date}.docx"
    return StreamingResponse(
        _iterfile(),
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={
            "Content-Disposition": f"attachment; filename=\"{safe_filename}\"; filename*=utf-8''{quote('培训效果评估表_' + safe_date + '.docx')}"
        },
    )


# ─── Department Routes ───

@router.get("/departments", summary="部门列表")
async def list_departments(
    keyword: str | None = Query(None, description="部门名称或编码关键词"),
    page_params: PageParams = Depends(),
    service: DepartmentService = Depends(get_department_service),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
    session: AsyncSession = Depends(get_db),
):
    # 数据范围限制：只返回授权部门
    if hr_scope.scoped_departments:
        if len(hr_scope.scoped_departments) == 1:
            keyword = next(iter(hr_scope.scoped_departments))
            departments, total = await service.list_departments(
                keyword=keyword, page=page_params.page, page_size=page_params.page_size,
            )
        else:
            # 多部门：全量拉取 + 过滤 + 内存分页
            all_deps, _ = await service.list_departments(
                keyword=None, page=1, page_size=1000,
            )
            filtered = [d for d in all_deps if d.name in hr_scope.scoped_departments]
            total = len(filtered)
            start = (page_params.page - 1) * page_params.page_size
            departments = filtered[start:start + page_params.page_size]
    else:
        departments, total = await service.list_departments(
            keyword=keyword, page=page_params.page, page_size=page_params.page_size,
        )
    # 负责人 / 分管领导的账号就绪状态：列表上提示 HR 谁收不到提醒和审批（未登录 / 同名 / 已离职）
    statuses = await account_statuses(session, [
        name
        for department in departments
        for name in (department.department_manager_name, department.supervising_leader_name)
    ])
    data = [
        {
            **DepartmentResponse.model_validate(department).model_dump(mode="json"),
            "manager_account_status": statuses.get(department.department_manager_name or "", ""),
            "leader_account_status": statuses.get(department.supervising_leader_name or "", ""),
        }
        for department in departments
    ]
    return paginated_response(
        data=data,
        page=page_params.page,
        page_size=page_params.page_size,
        total=total,
    )


@router.post("/departments", summary="创建部门")
async def create_department(
    payload: DepartmentCreate,
    service: DepartmentService = Depends(get_department_service),
):
    department = await service.create_department(payload)
    return success_response(
        data=DepartmentResponse.model_validate(department).model_dump(mode="json"),
        message="部门创建成功",
        status_code=201,
    )


@router.get("/departments/{department_id}", summary="部门详情")
async def get_department(
    department_id: UUID,
    service: DepartmentService = Depends(get_department_service),
):
    department = await service.get_department(department_id)
    return success_response(
        data=DepartmentResponse.model_validate(department).model_dump(mode="json"),
    )


@router.put("/departments/{department_id}", summary="更新部门")
async def update_department(
    department_id: UUID,
    payload: DepartmentUpdate,
    service: DepartmentService = Depends(get_department_service),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
):
    existing = await service.get_department(department_id)
    target_name = payload.name or existing.name
    hr_scope.ensure_dept_writable([existing.name, target_name])
    department = await service.update_department(department_id, payload)
    return success_response(
        data=DepartmentResponse.model_validate(department).model_dump(mode="json"),
        message="部门更新成功",
    )


@router.delete("/departments/{department_id}", summary="删除部门")
async def delete_department(
    department_id: UUID,
    service: DepartmentService = Depends(get_department_service),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
):
    existing = await service.get_department(department_id)
    hr_scope.ensure_dept_writable([existing.name])
    await service.delete_department(department_id)
    return success_response(message="部门删除成功")


# ─── Position Routes ───

@router.get("/positions", summary="职位列表（按部门筛选）")
async def list_positions(
    department: str | None = Query(None, description="部门名称筛选"),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
):
    """返回职位列表，可按部门筛选，包含关联的培训大类（受限用户仅见授权部门）。"""
    from app.modules.hr.models import HrPosition, PositionTraining

    q = select(HrPosition).where(HrPosition.is_deleted.is_(False))
    if department:
        q = q.where(HrPosition.department == department)
    elif not hr_scope.is_unrestricted:
        # 数据范围收敛：受限用户只看到授权部门的岗位（否则岗位管理页
        # 能浏览全公司岗位/编制，写操作却被 403）
        if hr_scope.scoped_departments:
            q = q.where(HrPosition.department.in_(hr_scope.scoped_departments))
        elif hr_scope.department:
            q = q.where(HrPosition.department == hr_scope.department)
        else:
            q = q.where(HrPosition.id.is_(None))  # self_only 等无部门口径：空列表
    q = q.order_by(HrPosition.sort_order)

    result = await session.execute(q)
    rows = result.scalars().all()

    # 批量查询所有岗位关联的培训大类
    dept_pos_keys = {(r.department, r.name) for r in rows}
    pt_map: dict[tuple[str, str], list[str]] = {}
    if dept_pos_keys:
        pt_q = select(PositionTraining).where(
            PositionTraining.is_deleted == False,
            PositionTraining.training_category != "",
        )
        pt_rows = (await session.execute(pt_q)).scalars().all()
        for pt in pt_rows:
            key = (pt.department, pt.position_name)
            if key in dept_pos_keys:
                pt_map.setdefault(key, []).append(pt.training_category)

    data = [
        {
            "id": str(r.id),
            "department": r.department,
            "name": r.name,
            "headcount": r.headcount,
            "categories": list(dict.fromkeys(pt_map.get((r.department, r.name), []))),
        }
        for r in rows
    ]
    return success_response(data=data)


class PositionCreate(BaseModel):
    department: str
    name: str
    headcount: int | None = None


class PositionHeadcountUpdate(BaseModel):
    headcount: int | None = None


@router.post("/positions", summary="新建职位")
async def create_position(
    payload: PositionCreate,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
):
    """手动新建一个职位，写入 hr.positions 表。"""
    hr_scope.ensure_dept_writable([payload.department])
    from app.modules.hr.models import HrPosition

    # 服务端唯一性校验：客户端校验基于过期列表，两个管理员并发/删除后重建
    # 都可能产生第二行活跃同名岗位，按名删除/改编制会 MultipleResultsFound
    existing = (await session.execute(
        select(HrPosition).where(
            HrPosition.department == payload.department,
            HrPosition.name == payload.name,
            HrPosition.is_deleted == False,  # noqa: E712
        )
    )).scalars().first()
    if existing:
        raise HTTPException(409, "该部门下已存在同名职位")

    pos = HrPosition(department=payload.department, name=payload.name, headcount=payload.headcount)
    session.add(pos)
    await session.flush()
    return success_response(
        data={"id": str(pos.id), "department": pos.department, "name": pos.name, "headcount": pos.headcount},
        message="职位创建成功",
        status_code=201,
    )


@router.put("/positions/by-name/{position_name}", summary="维护职位编制人数")
async def update_position_headcount(
    position_name: str,
    payload: PositionHeadcountUpdate,
    department: str = Query(..., description="部门名称"),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
):
    """更新职位编制人数（人力看板编制达成率数据源）。"""
    hr_scope.ensure_dept_writable([department])
    from app.modules.hr.models import HrPosition

    # 历史数据可能存在重复活跃行：全部行统一更新（只改任意一行会让
    # 岗位管理页按 id 分行展示的重复行出现「改了 A 行刷新看 B 行变了」）
    positions = (await session.execute(
        select(HrPosition).where(
            HrPosition.department == department,
            HrPosition.name == position_name,
            HrPosition.is_deleted == False,  # noqa: E712  # noqa: E712
        )
    )).scalars().all()
    if not positions:
        raise HTTPException(404, "职位不存在")
    for pos in positions:
        pos.headcount = payload.headcount
    await session.flush()
    first = positions[0]
    return success_response(
        data={"department": first.department, "name": first.name, "headcount": first.headcount},
        message="编制人数已更新",
    )


@router.delete("/positions/by-name/{position_name}", summary="按名称删除职位")
async def delete_position_by_name(
    position_name: str,
    department: str = Query(..., description="部门名称"),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
):
    """删除指定部门和名称的职位，同时清除关联的 SOP 目录条目。"""
    hr_scope.ensure_dept_writable([department])
    from app.modules.hr.models import HrPosition

    # 历史数据可能存在重复活跃行：全部软删（关联清理本来就是按名全量），
    # 不用 scalar_one_or_none 以免 MultipleResultsFound 500
    positions = (await session.execute(
        select(HrPosition).where(
            HrPosition.department == department,
            HrPosition.name == position_name,
            HrPosition.is_deleted == False,  # noqa: E712
        )
    )).scalars().all()
    if not positions:
        raise HTTPException(404, "职位不存在")
    # 软删除职位及关联培训内容（不做物理删除，保留历史可恢复）
    await session.execute(
        text("UPDATE hr.position_trainings SET is_deleted = true WHERE department = :d AND position_name = :p AND is_deleted = false"),
        {"d": department, "p": position_name},
    )
    await session.execute(
        text("UPDATE hr.sop_catalog SET is_deleted = true WHERE department = :d AND position_name = :p AND is_deleted = false"),
        {"d": department, "p": position_name},
    )
    for pos in positions:
        pos.is_deleted = True
    await session.flush()
    return success_response(message="删除成功")


@router.get("/positions/departments", summary="职位表中所有部门")
async def list_position_departments(
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
):
    from app.modules.hr.models import HrPosition
    depts = {row[0] for row in (await session.execute(select(HrPosition.department).where(HrPosition.is_deleted == False).distinct().order_by(HrPosition.department))).all()}
    if hr_scope.scoped_departments:
        depts = depts & hr_scope.scoped_departments
    return success_response(data=sorted(depts))


# ─── Position Training Routes ───

@router.get("/position-trainings", summary="岗位培训内容列表")
async def list_position_trainings(
    department: str | None = Query(None, description="部门筛选"),
    position_name: str | None = Query(None, description="岗位名称筛选"),
    session: AsyncSession = Depends(get_db),
):
    """按部门和岗位查询关联的培训内容（SOP/文件）。"""
    from app.modules.hr.models import PositionTraining

    q = select(PositionTraining).where(PositionTraining.is_deleted == False)
    if department:
        q = q.where(PositionTraining.department == department)
    if position_name:
        q = q.where(or_(
            PositionTraining.position_name == position_name,
            PositionTraining.position_name.endswith(position_name),
        ))
    q = q.order_by(PositionTraining.department, PositionTraining.position_name, PositionTraining.sort_order)

    result = await session.execute(q)
    rows = result.scalars().all()
    data = [
        {
            "id": str(r.id),
            "position_name": r.position_name,
            "department": r.department,
            "variety": r.variety,
            "training_category": r.training_category,
            "trainer": r.trainer,
            "training_method": r.training_method,
            "sop_number": r.sop_number,
            "file_name": r.file_name,
        }
        for r in rows
    ]
    return success_response(data=data)


@router.get("/position-trainings/by-department", summary="按部门列培训岗位及培训内容")
async def list_position_trainings_by_department(
    department: str = Query(..., min_length=1, description="部门名称"),
    service: EmployeeService = Depends(get_employee_service),
):
    """入职培训页选择培训岗位用：部门下配置过培训内容的岗位及各自的培训大类。"""
    return success_response(data=await service.list_training_positions(department))


class PositionTrainingCreate(BaseModel):
    department: str
    position_name: str
    training_category: str
    sop_number: str | None = None
    file_name: str


@router.post("/position-trainings", summary="新建岗位培训内容")
async def create_position_training(
    payload: PositionTrainingCreate,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
):
    """手动新建一条岗位培训关联记录。"""
    hr_scope.ensure_dept_writable([payload.department])
    from app.modules.hr.models import PositionTraining, SopCatalog

    pt = PositionTraining(
        department=payload.department,
        position_name=payload.position_name,
        training_category=payload.training_category,
        sop_number=payload.sop_number,
        file_name=payload.file_name,
    )
    session.add(pt)

    # 同步写入 SOP 目录
    sc = SopCatalog(
        department=payload.department,
        category=payload.training_category,
        sop_number=payload.sop_number,
        file_name=payload.file_name,
        position_name=payload.position_name,
    )
    session.add(sc)

    await session.flush()
    return success_response(data={"id": str(pt.id)}, message="创建成功", status_code=201)


@router.get("/position-trainings/departments", summary="岗位培训内容中的部门列表")
async def list_pt_departments(
    session: AsyncSession = Depends(get_db),
):
    from app.modules.hr.models import PositionTraining

    result = await session.execute(
        select(PositionTraining.department)
        .where(PositionTraining.is_deleted == False)
        .distinct()
        .order_by(PositionTraining.department)
    )
    return success_response(data=sort_training_departments(row[0] for row in result.all()))


# ─── OffboardingRecord Routes ───

@router.get("/offboarding-records", summary="离职记录列表")
async def list_offboarding_records(
    employee_id: UUID | None = Query(None, description="员工ID筛选"),
    keyword: str | None = Query(None, description="姓名或工号关键词"),
    page_params: PageParams = Depends(),
    service: OffboardingRecordService = Depends(get_offboarding_service),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
):
    if hr_scope.is_unrestricted:
        records, total = await service.list_records(
            employee_id=employee_id,
            keyword=keyword,
            page=page_params.page,
            page_size=page_params.page_size,
        )
    else:
        # 数据范围受限：离职记录无部门字段，join 员工表强制收敛到本部门/本人
        from app.modules.hr.models import Employee, OffboardingRecord
        stmt = (
            select(OffboardingRecord)
            .where(OffboardingRecord.is_deleted == False)
            .options(selectinload(OffboardingRecord.employee))
            .join(Employee, OffboardingRecord.employee_id == Employee.id)
        )
        if employee_id: stmt = stmt.where(OffboardingRecord.employee_id == employee_id)
        if keyword: stmt = stmt.where(Employee.name.ilike(f"%{keyword}%") | Employee.employee_number.ilike(f"%{keyword}%"))
        stmt = hr_scope.apply_list_scope(stmt, Employee)
        total = (await session.execute(select(func.count()).select_from(stmt.subquery()))).scalar() or 0
        records = list((await session.execute(
            stmt.order_by(OffboardingRecord.created_at.desc())
            .offset((page_params.page - 1) * page_params.page_size)
            .limit(page_params.page_size)
        )).scalars().all())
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
):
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
):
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
):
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
):
    record = await service.get_record(record_id)
    await _ensure_record_in_scope(hr_scope, record)
    await service.delete_record(record_id)
    return success_response(message="离职记录删除成功")


# ─── OnboardingRecord Routes ───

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
):
    if not hr_scope.is_unrestricted:
        if hr_scope.scoped_departments:
            if len(hr_scope.scoped_departments) == 1:
                department = next(iter(hr_scope.scoped_departments))
            # 多部门：department 保持 None，service 不过滤，由下方 post-filter 处理
        else:
            keyword = hr_scope.employee_number
    records, total = await service.list_records(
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
    if not hr_scope.is_unrestricted:
        if not hr_scope.scoped_departments:
            # self_only：keyword 为前缀匹配，再按工号精确收敛到本人
            records = [r for r in records if r.employee_number == hr_scope.employee_number]
            total = len(records)
        elif len(hr_scope.scoped_departments) > 1:
            # 多部门：按授权部门集合过滤
            records = [r for r in records if r.department in hr_scope.scoped_departments]
            total = len(records)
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
):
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
):
    """导出入职台账为 Excel：筛选/数据范围与列表端点完全同口径（导出 = 列表当前筛选结果全量）。"""
    from openpyxl import Workbook

    from app.modules.hr.xlsx_utils import write_sheet

    # 数据范围收敛与列表端点一致
    if not hr_scope.is_unrestricted:
        if hr_scope.scoped_departments:
            if len(hr_scope.scoped_departments) == 1:
                department = next(iter(hr_scope.scoped_departments))
        else:
            keyword = hr_scope.employee_number
    records, _total = await service.list_records(
        department=department, position=position, is_employed=is_employed,
        year=year, keyword=keyword, sort_by=sort_by, sort_order=sort_order,
        page=1, page_size=100_000,
    )
    if not hr_scope.is_unrestricted:
        if not hr_scope.scoped_departments:
            records = [r for r in records if r.employee_number == hr_scope.employee_number]
        elif len(hr_scope.scoped_departments) > 1:
            records = [r for r in records if r.department in hr_scope.scoped_departments]
    sources = await service.ledger_sources([r.employee_number for r in records if r.employee_number])

    rows = [[
        r.employee_number, r.name, r.department, r.position,
        _fmt_date(r.hire_date), r.education, r.school, r.major, r.phone,
        "否" if r.status == "离职" else "是",
        sources.get(r.employee_number),
    ] for r in records]

    wb = Workbook()
    ws = wb.active
    ws.title = "入职台账"
    write_sheet(
        ws,
        ["工号", "姓名", "部门", "岗位", "入职日期", "学历", "毕业院校", "专业", "手机", "是否在职", "来源"],
        rows,
    )
    return _xlsx_response(wb, f"入职台账_{date.today().isoformat()}.xlsx")


@router.get("/onboarding-records/{record_id}", summary="入职记录详情")
async def get_onboarding_record(
    record_id: UUID,
    service: OnboardingRecordService = Depends(get_onboarding_service),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
):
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
):
    record = await service.get_record(record_id)
    hr_scope.ensure_can_access_department(record.department)
    await service.delete_record(record_id)
    return success_response(message="删除成功")


# ─── DepartureRecord Routes ───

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
):
    if not hr_scope.is_unrestricted:
        if not hr_scope.scoped_departments:
            # 离职台账无工号字段，self_only 无法定位本人记录
            raise ForbiddenException("数据范围限制：仅可访问本人相关数据")
        if len(hr_scope.scoped_departments) == 1:
            department = next(iter(hr_scope.scoped_departments))
        else:
            # 多部门：SQL 层过滤（先过滤后分页，页内容不再稀疏/为空）
            scoped_departments = set(hr_scope.scoped_departments)
    records, total = await service.list_records(
        department=department,
        departments=scoped_departments if len(hr_scope.scoped_departments) > 1 else None,
        offboarding_type=offboarding_type,
        keyword=keyword,
        sort_by=sort_by,
        sort_order=sort_order,
        page=page_params.page,
        page_size=page_params.page_size,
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
):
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
):
    """导出离职台账为 Excel：筛选/数据范围与列表端点同口径（self_only 403、部门收敛）；身份证脱敏。"""
    from openpyxl import Workbook

    from app.modules.hr.xlsx_utils import write_sheet

    scoped_departments: set[str] | None = None
    if not hr_scope.is_unrestricted:
        if not hr_scope.scoped_departments:
            # 离职台账无工号字段，self_only 无法定位本人记录（与列表一致）
            raise ForbiddenException("数据范围限制：仅可访问本人相关数据")
        if len(hr_scope.scoped_departments) == 1:
            department = next(iter(hr_scope.scoped_departments))
        else:
            scoped_departments = set(hr_scope.scoped_departments)
    records, _total = await service.list_records(
        department=department, departments=scoped_departments,
        offboarding_type=offboarding_type, keyword=keyword,
        sort_by=sort_by, sort_order=sort_order,
        page=1, page_size=100_000,
    )

    rows = [[
        r.name, r.employee_number, r.department, r.team, r.position,
        _fmt_date(r.livo_entry_date), _fmt_date(r.factory_entry_date), _fmt_date(r.work_start_date),
        _fmt_date(r.offboarding_date), r.company_tenure_at_leave,
        r.offboarding_type, _fmt_list(r.offboarding_reason),
        r.education, r.school, r.phone, _mask_id_card(r.id_card),
    ] for r in records]

    wb = Workbook()
    ws = wb.active
    ws.title = "离职台账"
    write_sheet(
        ws,
        ["姓名", "工号", "部门", "班组", "职位", "入丽珠时间", "进厂时间", "参加工作时间",
         "离职日期", "离职时司龄", "离职类型", "离职原因", "学历", "毕业院校", "手机", "身份证号"],
        rows,
    )
    return _xlsx_response(wb, f"离职台账_{date.today().isoformat()}.xlsx")


@router.post("/departure-records", summary="创建离职台账记录")
async def create_departure_record(
    payload: DepartureRecordCreate,
    service: DepartureRecordService = Depends(get_departure_service),
    has_sensitive: bool = Depends(check_sensitive_permission),
):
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
):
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
):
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
):
    record = await service.get_record(record_id)
    if not hr_scope.is_unrestricted:
        hr_scope.ensure_dept_writable([record.department])
    await service.delete_record(record_id)
    return success_response(message="离职台账记录删除成功")


@router.post("/departure-records/{record_id}/preview-certificate", summary="预览离职证明")
async def preview_departure_certificate(
    record_id: UUID,
    service: DepartureRecordService = Depends(get_departure_service),
):
    from fastapi.responses import HTMLResponse

    from app.modules.hr.termination_certificate_generator import (
        generate_termination_certificate_html,
    )
    record = await service.get_record(record_id)

    # 兜底：离职台账缺少的字段从员工档案补（同名多人时不做猜测，避免错打他人证件号）
    id_number = record.id_card or ""
    entry_date = record.livo_entry_date or record.factory_entry_date or None
    if (not id_number or not entry_date) and record.name:
        from app.modules.hr.models import Employee
        emp_rows = list((await service.repo.session.execute(
            select(Employee).where(Employee.name == record.name, Employee.is_deleted == False)
        )).scalars().all())
        emp_row = emp_rows[0] if len(emp_rows) == 1 else None
        if emp_row:
            if not id_number:
                id_number = emp_row.id_card or ""
            if not entry_date:
                entry_date = emp_row.hire_date

    html = generate_termination_certificate_html(
        name=record.name or "", id_number=id_number or "",
        department=record.department or "", position=record.position or "",
        entry_date=entry_date or "",
        leave_date=record.offboarding_date or "",
        leave_reason=record.offboarding_type or "个人原因",
    )
    return HTMLResponse(content=html)


@router.post("/departure-records/{record_id}/send-certificate", summary="发送离职证明邮件")
async def send_departure_certificate(
    record_id: UUID, employee_email: str = Form(...),
    service: DepartureRecordService = Depends(get_departure_service),
    session: AsyncSession = Depends(get_db),
):
    from app.modules.hr.mail_service import send_email
    from app.modules.hr.models import EmailLog
    from app.modules.hr.termination_certificate_generator import (
        generate_termination_certificate_pdf,
    )
    record = await service.get_record(record_id)
    name = record.name or "员工"

    # 兜底：离职台账缺少的字段从员工档案补（同名多人时不做猜测，避免错打他人证件号）
    id_number = record.id_card or ""
    entry_date = record.livo_entry_date or record.factory_entry_date or None
    if (not id_number or not entry_date) and record.name:
        from app.modules.hr.models import Employee
        emp_rows = list((await service.repo.session.execute(
            select(Employee).where(Employee.name == record.name, Employee.is_deleted == False)
        )).scalars().all())
        emp_row = emp_rows[0] if len(emp_rows) == 1 else None
        if emp_row:
            if not id_number:
                id_number = emp_row.id_card or ""
            if not entry_date:
                entry_date = emp_row.hire_date

    pdf_buf = generate_termination_certificate_pdf(
        name=name, id_number=id_number or "",
        department=record.department or "", position=record.position or "",
        entry_date=entry_date or "",
        leave_date=record.offboarding_date or "",
        leave_reason=record.offboarding_type or "个人原因",
    )
    filename = f"解除劳动关系证明_{name}.pdf"
    subj = "解除劳动关系证明"
    html = f"<html><body style=\"font-family:sans-serif;padding:20px;\"><h2>解除劳动关系证明</h2><p>{name}，您好！</p><p>附件是您的解除劳动关系证明，请查收。</p></body></html>"
    try:
        await send_email(to=employee_email, subject=subj, html_body=html, attachments=[(filename, pdf_buf.read())], session=session); st, err = "sent", None
    except Exception as e:
        st, err = "failed", str(e)
    session.add(EmailLog(email_type="departure_cert", employee_name=name, recipient=employee_email, subject=subj, status=st, error_message=err))
    await session.commit()
    if st == "failed": raise HTTPException(500, f"发送失败: {err}")
    return success_response(message="离职证明已发送")


# ─── TrainingLedger Routes ───

@router.get("/training-ledgers", summary="培训台账列表")
async def list_training_ledgers(
    employee_number: str | None = Query(None, description="工号筛选"),
    date_from: date | None = Query(None, description="培训日期起"),
    date_to: date | None = Query(None, description="培训日期止"),
    page_params: PageParams = Depends(),
    service: TrainingLedgerService = Depends(get_training_ledger_service),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
):
    if hr_scope.is_unrestricted:
        records, total = await service.list_records(
            employee_number=employee_number,
            date_from=date_from,
            date_to=date_to,
            page=page_params.page,
            page_size=page_params.page_size,
            sort_by="training_date",
            sort_order="asc",
        )
    else:
        # 数据范围受限：join 培训名单强制收敛到本部门/本人，查别部门工号返回空
        from app.modules.hr.models import (
            OnboardingRecord,
            TrainingLedger,
            TrainingRosterProfile,
        )
        departed_subq = select(OnboardingRecord.employee_number).where(
            OnboardingRecord.is_deleted == False, OnboardingRecord.is_employed == "否")
        stmt = (select(TrainingLedger)
            .join(TrainingRosterProfile, TrainingLedger.employee_number == TrainingRosterProfile.employee_number)
            .where(TrainingLedger.is_deleted == False, TrainingRosterProfile.is_deleted == False,
                   TrainingLedger.employee_number.not_in(departed_subq)))
        if employee_number: stmt = stmt.where(TrainingLedger.employee_number == employee_number)
        if date_from: stmt = stmt.where(TrainingLedger.training_date >= date_from)
        if date_to: stmt = stmt.where(TrainingLedger.training_date <= date_to)
        stmt = hr_scope.apply_list_scope(stmt, TrainingRosterProfile)
        total = (await session.execute(select(func.count()).select_from(stmt.subquery()))).scalar() or 0
        records = list((await session.execute(
            stmt.order_by(TrainingLedger.training_date.asc())
            .offset((page_params.page - 1) * page_params.page_size)
            .limit(page_params.page_size)
        )).scalars().all())
    data = [
        TrainingLedgerResponse.model_validate(r).model_dump(mode="json")
        for r in records
    ]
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
):
    await _ensure_ledger_employee_in_scope(session, hr_scope, payload.employee_number)
    record = await service.create_record(payload)
    return success_response(
        data=TrainingLedgerResponse.model_validate(record).model_dump(mode="json"),
        message="培训台账记录创建成功",
        status_code=201,
    )


class BatchScoreUpdate(BaseModel):
    id: str
    assessment_result: str


class BatchScoreRequest(BaseModel):
    records: list[BatchScoreUpdate]


@router.post("/training-ledgers/batch-scores", summary="批量保存培训成绩")
async def batch_update_scores(
    body: BatchScoreRequest,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
):
    """批量更新培训台账中的考核成绩字段（受限用户仅可更新授权范围内记录）。"""
    updated = 0
    for rec in body.records:
        if not hr_scope.is_unrestricted:
            row = (await session.execute(
                text("SELECT employee_number FROM hr.training_ledgers WHERE id = :id AND is_deleted = false"),
                {"id": rec.id},
            )).fetchone()
            if not row:
                continue
            await _ensure_ledger_employee_in_scope(session, hr_scope, row[0])
        result = await session.execute(
            text("UPDATE hr.training_ledgers SET assessment_result = :r, updated_at = now() WHERE id = :id AND is_deleted = false"),
            {"r": rec.assessment_result, "id": rec.id},
        )
        updated += result.rowcount
    await session.commit()
    return success_response(data={"updated": updated}, message=f"已更新 {updated} 条")


# ─── TrainingLedgerPage Routes (must be before /{record_id}) ───

@router.get("/training-ledgers/pages", summary="已创建的培训台账页面列表")
async def list_training_ledger_pages(
    service: TrainingLedgerPageService = Depends(get_training_ledger_page_service),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
):
    pages_with_dept = await service.list_pages_with_department()
    # 数据范围受限时只保留授权部门/本人的台账页面
    if not hr_scope.is_unrestricted:
        if hr_scope.scoped_departments:
            pages_with_dept = [(p, d) for p, d in pages_with_dept if d in hr_scope.scoped_departments]
        else:
            pages_with_dept = [(p, d) for p, d in pages_with_dept if p.employee_number == hr_scope.employee_number]
    data = [
        {
            "id": str(page.id),
            "employee_number": page.employee_number,
            "employee_name": page.employee_name,
            "department": dept or "未知部门",
            "created_at": page.created_at.isoformat() if page.created_at else None,
            "updated_at": page.updated_at.isoformat() if page.updated_at else None,
        }
        for page, dept in pages_with_dept
    ]
    return success_response(data=data)


@router.post("/training-ledgers/pages", summary="创建培训台账页面")
async def create_training_ledger_page(
    payload: TrainingLedgerPageCreate,
    service: TrainingLedgerPageService = Depends(get_training_ledger_page_service),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
):
    await _ensure_ledger_employee_in_scope(session, hr_scope, payload.employee_number)
    page = await service.create_page(payload)
    return success_response(
        data=TrainingLedgerPageResponse(
            id=page.id,
            employee_number=page.employee_number,
            employee_name=page.employee_name,
            department=None,
            created_at=page.created_at,
            updated_at=page.updated_at,
        ).model_dump(mode="json"),
        message="培训台账页面创建成功",
        status_code=201,
    )


def _generate_training_ledger_excel(employee: dict, records: list[dict]) -> BytesIO:
    """Generate training ledger Excel based on employee training ledger format."""
    wb = Workbook()
    ws = wb.active
    ws.title = "员工培训台账"

    thin_border = Border(
        left=Side(style="thin"), right=Side(style="thin"),
        top=Side(style="thin"), bottom=Side(style="thin"),
    )
    center_align = Alignment(horizontal="center", vertical="center", wrap_text=True)
    left_align = Alignment(horizontal="left", vertical="center", wrap_text=True)
    bold_font = Font(bold=True, size=11)
    title_font = Font(bold=True, size=16)

    ws.column_dimensions["A"].width = 12
    ws.column_dimensions["B"].width = 32
    ws.column_dimensions["C"].width = 12
    ws.column_dimensions["D"].width = 12
    ws.column_dimensions["E"].width = 24
    ws.column_dimensions["F"].width = 12
    ws.column_dimensions["G"].width = 12

    ws.merge_cells("A1:G1")
    ws["A1"] = "丽珠集团福州福兴医药有限公司"
    ws["A1"].font = title_font
    ws["A1"].alignment = center_align
    ws.row_dimensions[1].height = 28

    ws.merge_cells("A2:G2")
    ws["A2"] = "员工培训台账"
    ws["A2"].font = bold_font
    ws["A2"].alignment = center_align
    ws.row_dimensions[2].height = 24

    ws["A3"] = "姓名"
    ws["A3"].font = bold_font
    ws["A3"].alignment = center_align
    ws["A3"].border = thin_border
    ws["B3"] = employee.get("name", "")
    ws["B3"].border = thin_border
    ws["C3"] = "性别"
    ws["C3"].font = bold_font
    ws["C3"].alignment = center_align
    ws["C3"].border = thin_border
    ws["D3"] = employee.get("gender", "")
    ws["D3"].border = thin_border
    ws["E3"] = "工作卡号"
    ws["E3"].font = bold_font
    ws["E3"].alignment = center_align
    ws["E3"].border = thin_border
    ws.merge_cells("F3:G3")
    ws["F3"] = employee.get("employee_number", "")
    ws["F3"].border = thin_border
    ws["G3"].border = thin_border

    ws["A4"] = "部门"
    ws["A4"].font = bold_font
    ws["A4"].alignment = center_align
    ws["A4"].border = thin_border
    ws["B4"] = employee.get("department", "")
    ws["B4"].border = thin_border
    ws["C4"] = "岗位/职务"
    ws["C4"].font = bold_font
    ws["C4"].alignment = center_align
    ws["C4"].border = thin_border
    ws["D4"] = employee.get("position", "")
    ws["D4"].border = thin_border
    ws["E4"] = "入厂时间"
    ws["E4"].font = bold_font
    ws["E4"].alignment = center_align
    ws["E4"].border = thin_border
    ws.merge_cells("F4:G4")
    ws["F4"] = employee.get("factory_entry_date") or employee.get("hire_date", "")
    ws["F4"].border = thin_border
    ws["G4"].border = thin_border

    ws["A5"] = "岗位变动"
    ws["A5"].font = bold_font
    ws["A5"].alignment = center_align
    ws["A5"].border = thin_border
    ws.merge_cells("B5:G5")
    ws["B5"] = employee.get("transfer_history", "无")
    ws["B5"].border = thin_border
    for c in range(3, 8):
        ws.cell(row=5, column=c).border = thin_border

    ws["A6"] = "记录"
    ws["A6"].font = bold_font
    ws["A6"].alignment = center_align
    ws["A6"].border = thin_border
    ws.merge_cells("B6:G6")
    ws["B6"] = ""
    ws["B6"].border = thin_border
    for c in range(3, 8):
        ws.cell(row=6, column=c).border = thin_border

    headers = ["年月日", "培训课程", "培训方式", "课时", "培训单位/培训师", "考核成绩", "备注"]
    for col, header in enumerate(headers, 1):
        cell = ws.cell(row=7, column=col, value=header)
        cell.font = bold_font
        cell.border = thin_border
        cell.alignment = center_align
    ws.row_dimensions[7].height = 24

    for idx, record in enumerate(records, 8):
        values = [
            record.get("training_date", ""),
            record.get("training_subject", ""),
            record.get("training_method", ""),
            record.get("duration_hours", ""),
            record.get("trainer", ""),
            record.get("assessment_result", ""),
            record.get("remarks", ""),
        ]
        for col, val in enumerate(values, 1):
            cell = ws.cell(row=idx, column=col, value=val)
            cell.border = thin_border
            cell.alignment = center_align if col in (1, 3, 4, 6, 7) else left_align

    while len(records) < 12:
        row = 8 + len(records)
        for col in range(1, 8):
            ws.cell(row=row, column=col, value="").border = thin_border
        records.append({})

    footer_row = 8 + len(records)
    ws.merge_cells(f"A{footer_row}:G{footer_row}")
    ws.cell(row=footer_row, column=1, value="备注：笔试考核设置为满分100分，考试合格线为80分。")
    ws.cell(row=footer_row, column=1).alignment = left_align
    ws.cell(row=footer_row, column=1).border = thin_border
    for c in range(2, 8):
        ws.cell(row=footer_row, column=c).border = thin_border

    buffer = BytesIO()
    wb.save(buffer)
    buffer.seek(0)
    return buffer


async def _training_ledger_header(
    session: AsyncSession, hr_scope: HrAccessContext, employee_number: str,
) -> dict[str, Any]:
    """员工培训台账的表头（页面预览与 Excel 导出共用一份）：人员信息取自培训人员名单。

    性别、岗位变动名单里没有，按工号回查员工档案补上；日期写成 ISO 字符串。
    """
    person = await _require_training_person(session, hr_scope, employee_number)
    return {
        "employee_number": person.employee_number,
        "name": person.name,
        "gender": person.gender,
        "department": person.department,
        "position": person.position,
        "hire_date": person.hire_date.isoformat() if person.hire_date else None,
        "factory_entry_date": (
            person.factory_entry_date.isoformat() if person.factory_entry_date else None
        ),
        "transfer_history": person.transfer_history,
    }


@router.get("/training-ledgers/person", summary="培训台账表头的人员信息")
async def training_ledger_person(
    employee_number: str = Query(..., description="员工工号"),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    """个人培训台账页的表头：与 Excel 导出同一份数据（培训人员名单），预览即所得。"""
    return success_response(data=await _training_ledger_header(session, hr_scope, employee_number))


@router.get("/training-ledgers/export", summary="导出培训台账Excel")
async def export_training_ledger(
    employee_number: str = Query(..., description="员工工号"),
    ledger_service: TrainingLedgerService = Depends(get_training_ledger_service),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
):
    """根据员工数据生成并导出培训台账 Excel 文件（表头与页面预览同一份数据）。"""
    employee_dict = await _training_ledger_header(session, hr_scope, employee_number)
    records, _ = await ledger_service.list_records(
        employee_number=employee_number,
        page=1,
        page_size=1000,
        sort_by="training_date",
        sort_order="asc",
    )
    record_dicts = [
        TrainingLedgerResponse.model_validate(r).model_dump(mode="json")
        for r in records
    ]

    buffer = _generate_training_ledger_excel(employee_dict, record_dicts)
    buffer.seek(0)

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
async def ledger_admin(department: str | None = Query(None), training_subject: str | None = Query(None), date_from: date | None = Query(None), date_to: date | None = Query(None), page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=200), session: AsyncSession = Depends(get_db), hr_scope: HrAccessContext = Depends(get_hr_scope)):
    from app.modules.hr.models import TrainingLedger, TrainingRosterProfile
    cols = (TrainingLedger.id, TrainingLedger.employee_number, TrainingRosterProfile.name.label("employee_name"), TrainingLedger.training_subject, TrainingLedger.training_date, TrainingLedger.training_method, TrainingLedger.trainer, TrainingLedger.assessment_result, TrainingRosterProfile.department)
    stmt = select(*cols).join(TrainingRosterProfile, TrainingLedger.employee_number == TrainingRosterProfile.employee_number).where(TrainingLedger.is_deleted == False, TrainingRosterProfile.is_deleted == False)
    if hr_scope.is_unrestricted and department: stmt = stmt.where(TrainingRosterProfile.department == department)
    stmt = hr_scope.apply_list_scope(stmt, TrainingRosterProfile)
    if training_subject: stmt = stmt.where(TrainingLedger.training_subject.ilike(f"%{training_subject}%"))
    if date_from: stmt = stmt.where(TrainingLedger.training_date >= date_from)
    if date_to: stmt = stmt.where(TrainingLedger.training_date <= date_to)
    total = (await session.execute(select(func.count()).select_from(stmt.subquery()))).scalar() or 0
    rows = (await session.execute(stmt.order_by(TrainingLedger.training_date.desc()).offset((page-1)*page_size).limit(page_size))).all()
    return paginated_response(data=[{"id":str(r[0]),"employee_number":r[1],"employee_name":r[2],"training_subject":r[3],"training_date":str(r[4]) if r[4] else None,"training_method":r[5],"trainer":r[6],"assessment_result":r[7],"department":r[8]} for r in rows], page=page, page_size=page_size, total=total)


@router.get("/training-ledgers/admin/departments", summary="台账中的部门列表")
async def ledger_admin_departments(session: AsyncSession = Depends(get_db), hr_scope: HrAccessContext = Depends(get_hr_scope)):
    from app.modules.hr.models import TrainingLedger, TrainingRosterProfile
    stmt = (select(TrainingRosterProfile.department).select_from(TrainingLedger)
        .join(TrainingRosterProfile, TrainingLedger.employee_number == TrainingRosterProfile.employee_number)
        .where(TrainingLedger.is_deleted == False, TrainingRosterProfile.is_deleted == False))
    # 数据范围受限角色的下拉框只给本部门/本人
    stmt = hr_scope.apply_list_scope(stmt, TrainingRosterProfile)
    r = (await session.execute(stmt.distinct().order_by(TrainingRosterProfile.department))).all()
    # 下拉顺序用培训系统的部门顺序
    return success_response(data=sort_training_departments(d[0] for d in r))


@router.get("/training-ledgers/admin/subjects", summary="台账中的培训内容列表")
async def ledger_admin_subjects(department: str | None = Query(None), session: AsyncSession = Depends(get_db), hr_scope: HrAccessContext = Depends(get_hr_scope)):
    from app.modules.hr.models import TrainingLedger, TrainingRosterProfile
    stmt = (select(TrainingLedger.training_subject).select_from(TrainingLedger)
        .join(TrainingRosterProfile, TrainingLedger.employee_number == TrainingRosterProfile.employee_number)
        .where(TrainingLedger.is_deleted == False, TrainingRosterProfile.is_deleted == False))
    if hr_scope.is_unrestricted and department: stmt = stmt.where(TrainingRosterProfile.department == department)
    stmt = hr_scope.apply_list_scope(stmt, TrainingRosterProfile)
    r = (await session.execute(stmt.distinct().order_by(TrainingLedger.training_subject))).all()
    return success_response(data=[s[0] for s in r if s[0]])


@router.get("/training-ledgers/admin/stats", summary="培训台账统计")
async def ledger_admin_stats(department: str | None = Query(None), training_subject: str | None = Query(None), date_from: date | None = Query(None), date_to: date | None = Query(None), session: AsyncSession = Depends(get_db), hr_scope: HrAccessContext = Depends(get_hr_scope)):
    from app.modules.hr.models import TrainingLedger, TrainingRosterProfile
    base = select(TrainingLedger.assessment_result).select_from(TrainingLedger).join(TrainingRosterProfile, TrainingLedger.employee_number == TrainingRosterProfile.employee_number).where(TrainingLedger.is_deleted == False, TrainingRosterProfile.is_deleted == False)
    if hr_scope.is_unrestricted and department: base = base.where(TrainingRosterProfile.department == department)
    base = hr_scope.apply_list_scope(base, TrainingRosterProfile)
    if training_subject: base = base.where(TrainingLedger.training_subject == training_subject)
    if date_from: base = base.where(TrainingLedger.training_date >= date_from)
    if date_to: base = base.where(TrainingLedger.training_date <= date_to)
    rows = (await session.execute(base)).all()
    total = len(rows)
    qualified = sum(1 for r in rows if r[0] and _parse_score(r[0]) >= 80)
    return success_response(data={"total": total, "qualified": qualified, "pass_rate": f"{qualified/max(total,1)*100:.0f}%" if total else "0%"})

def _parse_score(v: str | None) -> int:
    if not v: return 0
    text = str(v).strip()
    # 台账成绩是自由文本，等级文字与数字统一口径
    if text in ("优秀", "优", "excellent"): return 90
    if text in ("合格", "qualified", "pass"): return 80
    if text in ("不合格", "unqualified", "fail"): return 0
    try: return int(float(text))
    except (ValueError, TypeError): return 0


@router.get("/training-ledgers/check-existing", summary="添加到台账前查重：已有同日期同主题记录的工号")
async def check_existing_training_ledgers(
    training_date: date = Query(..., description="培训日期"),
    training_subject: str = Query(..., description="培训主题（精确匹配）"),
    employee_numbers: str = Query(..., description="工号列表，逗号分隔"),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
):
    """「添加到培训台账」事前查重（只读）。

    返回入参工号中，库里已有「同工号 + 同培训日期 + 同培训主题」未删除记录的那些工号；
    前端据此在确认框里提示并跳过这些人，不再对其发创建请求。
    数据范围与创建接口同口径（_ensure_ledger_employee_in_scope）：受限用户只拿到其可写人员的查重结果。
    """
    from app.modules.hr.models import TrainingLedger

    numbers = list(dict.fromkeys(n.strip() for n in employee_numbers.split(",") if n.strip()))
    if not numbers:
        return success_response(data={"employee_numbers": []})
    found = (await session.execute(
        select(TrainingLedger.employee_number).where(
            TrainingLedger.is_deleted == False,  # noqa: E712
            TrainingLedger.employee_number.in_(numbers),
            TrainingLedger.training_date == training_date,
            TrainingLedger.training_subject == training_subject,
        ).distinct()
    )).scalars().all()
    existing = list(found)
    if not hr_scope.is_unrestricted:
        existing = []
        for no in found:
            try:
                await _ensure_ledger_employee_in_scope(session, hr_scope, no)
            except ForbiddenException:
                continue
            existing.append(no)
    return success_response(data={"employee_numbers": existing})


class AddQuestionItems(BaseModel):
    items: list[dict]
    source: str = "手工录入"


@router.post("/question-bank", summary="添加题目")
async def add_question_bank_items(
    payload: AddQuestionItems,
    session: AsyncSession = Depends(get_db),
):
    """手动添加题目到题库。"""
    inserted = 0
    for q in payload.items:
        if not q.get("question"):
            continue
        await session.execute(
            text("INSERT INTO hr.question_bank (id, file_no, question, answer, score, source) VALUES (gen_random_uuid(), :fn, :q, :a, :s, :src)"),
            {"fn": q.get("file_no"), "q": q["question"], "a": q.get("answer"), "s": q.get("score", 10), "src": payload.source},
        )
        inserted += 1
    await session.commit()
    return success_response(data={"inserted": inserted}, message=f"已添加 {inserted} 题")


@router.get("/question-bank", summary="题库检索")
async def qbank_search(file_no: str | None = Query(None), keyword: str | None = Query(None), page: int = Query(1, ge=1), page_size: int = Query(200, ge=1, le=500), session: AsyncSession = Depends(get_db)):
    where = "WHERE is_deleted = false"
    params: dict = {"lim": page_size, "off": (page - 1) * page_size}
    if file_no: where += " AND file_no ILIKE :fn"; params["fn"] = f"%{file_no}%"
    if keyword: where += " AND (question ILIKE :kw OR subject ILIKE :kw)"; params["kw"] = f"%{keyword}%"
    r = await session.execute(text(f"SELECT id, file_no, question, answer, score, source, usage_count FROM hr.question_bank {where} ORDER BY usage_count DESC LIMIT :lim OFFSET :off"), params)
    total = (await session.execute(
        text(f"SELECT COUNT(*) FROM hr.question_bank {where}"),
        {k: v for k, v in params.items() if k != "lim" and k != "off"},
    )).scalar() or 0
    return success_response(
        data=[{"id":str(row[0]),"file_no":row[1],"question":row[2],"answer":row[3],"score":row[4],"source":row[5],"usage_count":row[6]} for row in r],
        meta={"total": total, "page": page, "page_size": page_size},
    )


@router.get("/question-bank/counts", summary="按文件编号批量统计题库题数")
async def qbank_counts(
    file_nos: str = Query("", description="逗号分隔的文件编号（精确匹配，同材料打包口径）"),
    session: AsyncSession = Depends(get_db),
):
    """SOP 培训总表/登记表单展示「题库已有几题」用；编号无题也返回 0，不跳过。"""
    nos = list(dict.fromkeys(s.strip() for s in file_nos.split(",") if s.strip()))
    counts = {n: 0 for n in nos}
    if nos:
        rows = (await session.execute(
            text(
                "SELECT file_no, COUNT(*) FROM hr.question_bank "
                "WHERE is_deleted = false AND file_no = ANY(:nos) GROUP BY file_no"
            ),
            {"nos": nos},
        )).all()
        for file_no, cnt in rows:
            if file_no in counts:
                counts[file_no] = int(cnt)
    return success_response(data={"counts": counts})


@router.delete("/question-bank/{item_id}", summary="删除题目")
async def delete_question_bank_item(
    item_id: UUID,
    session: AsyncSession = Depends(get_db),
):
    from app.modules.hr.models import QuestionBank
    q = (await session.execute(
        select(QuestionBank).where(QuestionBank.id == item_id, QuestionBank.is_deleted == False)
    )).scalar_one_or_none()
    if not q:
        raise HTTPException(404, "题目不存在")
    q.is_deleted = True
    await session.flush()
    return success_response(message="已删除")


@router.post("/question-bank/import-docx", summary="从培训记录/问答题库 docx 导入题库")
async def qbank_import_docx(
    file: UploadFile,
    session: AsyncSession = Depends(get_db),
):
    """上传 .docx（培训记录表或段落式问答题库），自动提取问答题目并导入题库。"""
    if not file.filename or not file.filename.endswith(".docx"):
        raise HTTPException(400, "仅支持 .docx 格式")
    try:
        content = await file.read()
    except Exception:
        raise HTTPException(400, "读取文件失败")

    from app.modules.hr.qa_docx_importer import parse_qbank_docx

    try:
        subject, questions = parse_qbank_docx(content, file.filename or "")
    except Exception as e:
        raise HTTPException(400, f"解析文档失败: {e}")

    if not questions:
        raise HTTPException(400, "未从文档中提取到问答题目，请确认文件为培训记录表或问答题库格式")

    imported = 0
    for q in questions:
        # 检查去重：同 file_no + question（file_no 为空时用 IS NOT DISTINCT FROM 匹配 NULL）
        existing = (await session.execute(
            text("SELECT 1 FROM hr.question_bank WHERE file_no IS NOT DISTINCT FROM :fn AND question = :q AND is_deleted = false"),
            {"fn": q["file_no"], "q": q["question"]},
        )).first()
        if existing:
            continue
        await session.execute(
            text("INSERT INTO hr.question_bank (id, file_no, question, answer, score, subject, source) VALUES (gen_random_uuid(), :fn, :q, :a, :s, :subj, :src)"),
            {"fn": q["file_no"], "q": q["question"], "a": q["answer"], "s": q["score"], "subj": q.get("subject"), "src": "docx_import"},
        )
        imported += 1

    await session.flush()
    return success_response(
        data={"subject": subject, "total": len(questions), "imported": imported, "skipped": len(questions) - imported},
        message=f"导入完成：新增 {imported} 题，跳过 {len(questions) - imported} 题（重复）",
        status_code=201,
    )


# ─── QA Assessments ───

class QaAssessmentCreateBody(BaseModel):
    subject: str
    department: str | None = None
    training_date: str | None = None
    training_method: str | None = None
    assessment_method: str | None = "问答"
    trainer: str | None = None
    questions: list[dict] | None = None
    question_count: int = 0
    full_score: int = 100
    excellent_line: int = 90
    pass_line: int = 80
    trainee_names: list[str] = []
    # 培训对象全文：厂级一级培训建场次时记下，之后导出问答记录表/评估表照这句写（四份材料同一句）
    trainee_target: str | None = Field(None, max_length=512)


@router.post("/qa-assessments", summary="创建考核场次")
async def create_qa_assessment(
    payload: QaAssessmentCreateBody,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
):
    """创建问答考核场次，含选题快照和受训人员名单（受限用户仅可建授权部门场次）。"""
    import json

    _ensure_qa_assessment_access(hr_scope, payload.department)

    total_score = sum((q.get("score", 10) or 10) for q in (payload.questions or []))
    if total_score == 0 and payload.full_score:
        total_score = payload.full_score
    excellent_line, pass_line = _normalize_qa_lines(
        total_score, payload.excellent_line, payload.pass_line,
    )

    def _date(v: str | None):
        if not v:
            return None
        try:
            return date.fromisoformat(v)
        except (ValueError, TypeError):
            return None

    result = await session.execute(
        text("""INSERT INTO hr.qa_assessments
            (subject, department, training_date, training_method, assessment_method, trainer,
             questions, question_count, full_score, excellent_line, pass_line, trainee_names,
             trainee_target)
            VALUES (:s, :d, :td, :tm, :am, :t, :q, :qc, :fs, :el, :pl, :tn, :tt)
            RETURNING id"""),
        {
            "s": payload.subject, "d": payload.department,
            "td": _date(payload.training_date), "tm": payload.training_method,
            "am": payload.assessment_method, "t": payload.trainer,
            "q": json.dumps(payload.questions, ensure_ascii=False) if payload.questions else None,
            "qc": payload.question_count,
            "fs": total_score, "el": excellent_line, "pl": pass_line,
            "tn": json.dumps(payload.trainee_names, ensure_ascii=False),
            "tt": (payload.trainee_target or "").strip() or None,
        },
    )
    assessment_id = result.scalar_one()
    await session.flush()
    return success_response(data={"id": str(assessment_id)}, message="考核场次创建成功", status_code=201)


@router.get("/qa-assessments", summary="考核场次列表")
async def list_qa_assessments(
    department: str | None = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(10, ge=1, le=100),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
):
    """按部门查询考核场次列表。"""
    if not hr_scope.is_unrestricted:
        if not hr_scope.scoped_departments:
            # self_only 用户对考核场次无意义
            raise ForbiddenException("数据范围限制：仅可访问本人相关数据")
        # 数据范围受限角色强制只看授权部门，忽略前端传入的 department 参数
        department = next(iter(hr_scope.scoped_departments)) if len(hr_scope.scoped_departments) == 1 else None
    where = "WHERE is_deleted = false"
    params: dict = {"lim": page_size, "off": (page - 1) * page_size}
    if department:
        where += " AND department = :dept"
        params["dept"] = department
    elif not hr_scope.is_unrestricted and hr_scope.scoped_departments and len(hr_scope.scoped_departments) > 1:
        placeholders = ", ".join(f":dept_{i}" for i in range(len(hr_scope.scoped_departments)))
        where += f" AND department IN ({placeholders})"
        for i, d in enumerate(hr_scope.scoped_departments):
            params[f"dept_{i}"] = d
    total = (await session.execute(
        text(f"SELECT count(*) FROM hr.qa_assessments {where}"),
        {k: v for k, v in params.items() if k != "lim" and k != "off"},
    )).scalar() or 0
    rows = (await session.execute(
        text(f"SELECT id, subject, department, training_date, training_method, assessment_method, trainer, question_count, created_at FROM hr.qa_assessments {where} ORDER BY created_at DESC LIMIT :lim OFFSET :off"),
        params,
    )).fetchall()
    data = [
        {
            "id": str(r[0]), "subject": r[1], "department": r[2],
            "training_date": str(r[3]) if r[3] else None,
            "training_method": r[4], "assessment_method": r[5], "trainer": r[6],
            "question_count": r[7], "created_at": str(r[8]) if r[8] else None,
        }
        for r in rows
    ]
    return paginated_response(data=data, page=page, page_size=page_size, total=total)


class QaScoreSaveBody(BaseModel):
    assessed_date: str | None = None
    scores: list[dict] = []


@router.get("/qa-assessments/{assessment_id}", summary="考核场次详情")
async def get_qa_assessment(
    assessment_id: UUID,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
):
    """获取考核详情，含题目和成绩。"""
    import json as _json
    row = (await session.execute(
        text("SELECT id, subject, department, training_date, training_method, assessment_method, trainer, questions, question_count, full_score, excellent_line, pass_line, trainee_names, created_at FROM hr.qa_assessments WHERE id = :id AND is_deleted = false"),
        {"id": assessment_id},
    )).fetchone()
    if not row:
        raise HTTPException(404, "考核场次不存在")
    _ensure_qa_assessment_access(hr_scope, row[2])

    scores = (await session.execute(
        text("SELECT id, employee_name, employee_number, wrong_questions, total_score, grade, result_text, assessed_date FROM hr.qa_assessment_scores WHERE assessment_id = :aid AND is_deleted = false"),
        {"aid": assessment_id},
    )).fetchall()

    return success_response(data={
        "assessment": {
            "id": str(row[0]), "subject": row[1], "department": row[2],
            "training_date": str(row[3]) if row[3] else None,
            "training_method": row[4], "assessment_method": row[5], "trainer": row[6],
            "questions": (row[7] if isinstance(row[7], list) else _json.loads(row[7])) if row[7] else [],
            "question_count": row[8], "full_score": row[9],
            "excellent_line": row[10], "pass_line": row[11],
            "trainee_names": (row[12] if isinstance(row[12], list) else _json.loads(row[12])) if row[12] else [],
            "created_at": str(row[13]) if row[13] else None,
        },
        "scores": [
            {
                "id": str(s[0]), "employee_name": s[1], "employee_number": s[2],
                "wrong_questions": (s[3] if isinstance(s[3], list) else (_json.loads(s[3]) if s[3] else [])), "total_score": s[4],
                "grade": s[5], "result_text": s[6],
                "assessed_date": str(s[7]) if s[7] else None,
            }
            for s in scores
        ],
    })


@router.put("/qa-assessments/{assessment_id}/scores", summary="保存考核成绩")
async def save_qa_scores(
    assessment_id: UUID,
    payload: QaScoreSaveBody,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
):
    """保存或更新考核成绩。"""
    import json as _json
    from datetime import date as _date

    score_emp_nos = [str(s.get("employee_number") or "").strip() for s in payload.scores]
    score_emp_nos = [no for no in score_emp_nos if no]

    # 受限用户：一次查询校验所有工号的名单部门（防向其他部门人员插台账）
    if not hr_scope.is_unrestricted:
        if hr_scope.data_scope == "self_only":
            if any(no != hr_scope.employee_number for no in score_emp_nos):
                raise HTTPException(403, "数据范围限制：仅可访问本人记录")
        else:
            if not hr_scope.scoped_departments:
                raise HTTPException(403, "数据范围限制：仅可访问本人相关数据")
            if score_emp_nos:
                roster_rows = (await session.execute(
                    text("SELECT employee_number, department, actual_department "
                         "FROM hr.training_roster_profiles "
                         "WHERE employee_number = ANY(:nos) AND is_deleted = false"),
                    {"nos": score_emp_nos},
                )).fetchall()
                roster_map = {r[0]: (r[1], r[2]) for r in roster_rows}
                for no in score_emp_nos:
                    dept_row = roster_map.get(no)
                    if dept_row is None:
                        raise HTTPException(400, f"工号 {no} 不在培训人员名单中，无法保存成绩")
                    if not any(d and d in hr_scope.scoped_departments for d in dept_row):
                        raise HTTPException(403, f"数据范围限制：工号 {no}（{dept_row[0]}）不在授权部门内")

    def _d(v: str | None):
        if not v:
            return None
        try:
            return _date.fromisoformat(v)
        except (ValueError, TypeError):
            return None

    # 获取考核场次题目信息用于准确计分
    assess_row = (await session.execute(
        text("SELECT questions, full_score, excellent_line, pass_line, department FROM hr.qa_assessments WHERE id = :id AND is_deleted = false"),
        {"id": assessment_id},
    )).fetchone()
    if not assess_row:
        raise HTTPException(404, "考核场次不存在或已删除")
    _ensure_qa_assessment_access(hr_scope, assess_row[4])
    questions_data: list[dict] = []
    full_score_val = 100
    if assess_row:
        qs = assess_row[0]
        questions_data = qs if isinstance(qs, list) else (_json.loads(qs) if isinstance(qs, str) else [])
        full_score_val = assess_row[1] or 100

    # 更新考核日期
    if payload.assessed_date:
        await session.execute(
            text("UPDATE hr.qa_assessments SET training_date = :d WHERE id = :id"),
            {"d": _d(payload.assessed_date), "id": assessment_id},
        )

    el, pl = _normalize_qa_lines(full_score_val, assess_row[2] or 90, assess_row[3] or 80)
    score_date = _d(payload.assessed_date)

    # 一次载入已有成绩：有工号按工号匹配（同名不同人互不覆盖），无工号才按姓名
    existing_rows = (await session.execute(
        text("SELECT id, employee_number, employee_name FROM hr.qa_assessment_scores "
             "WHERE assessment_id = :aid AND is_deleted = false"),
        {"aid": assessment_id},
    )).fetchall()
    by_emp = {r[1]: r[0] for r in existing_rows if r[1]}
    by_name: dict[str, list[tuple]] = {}
    for r in existing_rows:
        by_name.setdefault(r[2], []).append((r[0], r[1]))

    score_updates: list[dict] = []
    score_inserts: list[dict] = []
    scored_rows: list[tuple[str, str, int]] = []
    for s in payload.scores:
        name = str(s.get("employee_name") or "").strip()
        if not name:
            continue
        emp_no = str(s.get("employee_number") or "").strip()
        wrong = [i for i in (s.get("wrong_questions") or []) if isinstance(i, int)]
        # 根据实际题目分值计算总分
        if questions_data:
            deduction = sum(
                (questions_data[i - 1].get("score", 10) if isinstance(questions_data[i - 1], dict) else 10)
                for i in wrong if 1 <= i <= len(questions_data)
            )
            score = max(0, full_score_val - deduction)
        else:
            per_q = full_score_val / max(len(questions_data) or 10, 1)
            score = max(0, full_score_val - len(wrong) * int(per_q))

        grade = "优秀" if score >= el else ("合格" if score >= pl else "不合格")
        result_text = f"第{'、'.join(str(i) for i in sorted(wrong))}题错误" if wrong else "全对"
        existing_id = by_emp.get(emp_no) if emp_no else None
        if existing_id is None:
            name_only = [rid for rid, en in by_name.get(name, []) if not en]
            if len(name_only) == 1:
                existing_id = name_only[0]
        params = {
            "en": emp_no, "wq": _json.dumps(wrong), "ts": score,
            "g": grade, "rt": result_text, "ad": score_date, "nm": name,
        }
        if existing_id:
            params.pop("nm", None)
            params["id"] = existing_id
            score_updates.append(params)
        else:
            sid = uuid4()
            params.update({"sid": sid, "aid": assessment_id})
            score_inserts.append(params)
            if emp_no:
                by_emp[emp_no] = sid
        scored_rows.append((name, emp_no, score))

    if score_updates:
        await session.execute(
            text("UPDATE hr.qa_assessment_scores SET wrong_questions=:wq, total_score=:ts, "
                 "assessed_date=:ad, grade=:g, result_text=:rt, "
                 "employee_number=COALESCE(NULLIF(:en,''), employee_number) WHERE id=:id"),
            score_updates,
        )
    if score_inserts:
        await session.execute(
            text("INSERT INTO hr.qa_assessment_scores "
                 "(id, assessment_id, employee_name, employee_number, wrong_questions, "
                 " total_score, grade, result_text, assessed_date) "
                 "VALUES (:sid, :aid, :nm, :en, :wq, :ts, :g, :rt, :ad)"),
            score_inserts,
        )

    await session.flush()

    # 同步写入培训台账（批量预载 + executemany，避免逐人往返）
    assessment = (await session.execute(
        text("SELECT subject, training_date, training_method, trainer FROM hr.qa_assessments WHERE id = :id"),
        {"id": assessment_id},
    )).fetchone()
    if assessment:
        subj, train_date, method, trainer = assessment
        ledger_date = score_date or train_date or _date.today()
        missing_names = sorted({name for name, no, _ in scored_rows if not no})
        name_to_no: dict[str, str] = {}
        if missing_names:
            roster_rows = (await session.execute(
                text("SELECT name, employee_number FROM hr.training_roster_profiles "
                     "WHERE name = ANY(:names) AND is_deleted = false "
                     "AND (CAST(:dept AS VARCHAR) IS NULL OR department = :dept OR actual_department = :dept) "
                     "ORDER BY CASE WHEN status = '在职' THEN 0 ELSE 1 END, employee_number"),
                {"names": missing_names, "dept": assess_row[4] or None},
            )).fetchall()
            grouped: dict[str, list[str]] = {}
            for nm, no in roster_rows:
                if no:
                    grouped.setdefault(nm, []).append(no)
            # 同名多人时不做猜测，跳过该行
            name_to_no = {nm: nos[0] for nm, nos in grouped.items() if len(nos) == 1}
        resolved: dict[str, int] = {}
        for name, emp_no, score in scored_rows:
            emp_no = emp_no or name_to_no.get(name, "")
            if emp_no:
                resolved[emp_no] = score

        existing_ledger: dict[str, object] = {}
        if resolved:
            ledger_rows = (await session.execute(
                text("SELECT id, employee_number FROM hr.training_ledgers "
                     "WHERE employee_number = ANY(:nos) AND training_date = :td "
                     "AND training_subject = :ts AND is_deleted = false"),
                {"nos": list(resolved), "td": ledger_date, "ts": subj},
            )).fetchall()
            existing_ledger = {r[1]: r[0] for r in ledger_rows}

        ledger_updates: list[dict] = []
        ledger_inserts: list[dict] = []
        for emp_no, score in resolved.items():
            if emp_no in existing_ledger:
                ledger_updates.append({
                    "ar": str(score), "tm": method, "t": trainer, "id": existing_ledger[emp_no],
                })
            else:
                ledger_inserts.append({
                    "en": emp_no, "td": ledger_date, "ts": subj,
                    "tm": method, "t": trainer, "ar": str(score),
                })
        if ledger_updates:
            await session.execute(
                text("UPDATE hr.training_ledgers SET assessment_result = :ar, training_method = :tm, "
                     "trainer = :t, updated_at = now() WHERE id = :id"),
                ledger_updates,
            )
        if ledger_inserts:
            await session.execute(
                text("INSERT INTO hr.training_ledgers (id, employee_number, training_date, training_subject, "
                     "training_method, trainer, assessment_result, source_type) "
                     "VALUES (gen_random_uuid(), :en, :td, :ts, :tm, :t, :ar, 'qa_assessment')"),
                ledger_inserts,
            )

    await session.commit()
    return success_response(message="成绩保存成功，已同步培训台账")


@router.post("/qa-assessments/{assessment_id}/random-scores", summary="随机生成考核成绩")
async def random_qa_scores(
    assessment_id: UUID,
    excellent_ratio: float = Query(0.3, ge=0, le=1, description="优秀比例，默认30%"),
    pass_ratio: float | None = Query(None, ge=0, le=1, description="合格比例（缺省余量全为合格）"),
    excellent_line: int | None = Query(None, description="优秀线，缺省取场次配置"),
    pass_line: int | None = Query(None, description="合格线，缺省取场次配置"),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
):
    """按优秀/合格比例随机赋分。

    优秀率+合格率由人员自行填写，余量自动为不合格（分数落在合格线以下）。
    """
    import random as _random
    asmt = (await session.execute(
        text("SELECT id, full_score, excellent_line, pass_line, trainee_names, questions, department FROM hr.qa_assessments WHERE id = :id AND is_deleted = false"),
        {"id": assessment_id},
    )).fetchone()
    if not asmt:
        raise HTTPException(404, "考核场次不存在")
    _ensure_qa_assessment_access(hr_scope, asmt[6])
    full_score_val = asmt[1] or 100
    el = excellent_line if excellent_line is not None else (asmt[2] or 90)
    pl = pass_line if pass_line is not None else (asmt[3] or 80)
    questions_raw = asmt[5]
    questions = questions_raw if isinstance(questions_raw, list) else (json.loads(questions_raw) if questions_raw else [])
    trainee_raw = asmt[4]
    all_names = trainee_raw if isinstance(trainee_raw, list) else (json.loads(trainee_raw) if trainee_raw else [])

    # 去重 + 保证顺序
    unique_names = list(dict.fromkeys(str(n).strip() for n in all_names if str(n).strip()))
    total = len(unique_names)
    if total == 0:
        raise HTTPException(400, "没有受训人员")
    if pass_ratio is not None and excellent_ratio + pass_ratio > 1:
        raise HTTPException(400, "优秀率与合格率之和不能超过 1")
    # 历史场次可能仍是 90/80 而满分不足 90，收敛后再生成
    el, pl = _normalize_qa_lines(full_score_val, el, pl)
    # 一次载入姓名→工号（限定本场次部门；同名多人不猜测）
    roster_rows = (await session.execute(
        text("SELECT name, employee_number FROM hr.training_roster_profiles "
             "WHERE name = ANY(:names) AND is_deleted = false "
             "AND (CAST(:dept AS VARCHAR) IS NULL OR department = :dept OR actual_department = :dept) "
             "ORDER BY CASE WHEN status = '在职' THEN 0 ELSE 1 END, employee_number"),
        {"names": unique_names, "dept": asmt[6] or None},
    )).fetchall()
    grouped: dict[str, list[str]] = {}
    for nm, no in roster_rows:
        if no:
            grouped.setdefault(nm, []).append(no)
    name_to_no = {nm: nos[0] for nm, nos in grouped.items() if len(nos) == 1}
    # 四舍五入分配人数：默认 0.3/0.7 在 7 人场次应为 2 优 5 合格，
    # 截断会把余量静默打成不合格
    excellent_count = int(total * excellent_ratio + 0.5)
    pass_count = int(total * (pass_ratio or 0) + 0.5)
    indices = list(range(total))
    _random.shuffle(indices)
    excellent_set = set(indices[:excellent_count])
    pass_set: set[int] = set()
    if pass_ratio is not None:
        pass_set = set(indices[excellent_count:excellent_count + pass_count])

    scores = []
    q_scores = [q.get("score", 10) if isinstance(q, dict) else 10 for q in questions]
    total_q = len(q_scores)
    today = date.today()

    for i, name in enumerate(unique_names):
        is_excellent = i in excellent_set
        is_fail = pass_ratio is not None and i not in excellent_set and i not in pass_set
        # 目标区间：优秀 [el, 满分]，合格 [pl, el-1]，不合格 [0, pl-1]
        if is_fail:
            min_target, max_target = 0, pl - 1
        elif is_excellent:
            min_target, max_target = el, full_score_val
        else:
            min_target, max_target = pl, el - 1
        # 随机选择错题直到分数落到目标区间；
        # 题目分值较粗导致无组合落入区间时（如 4 题×25 分目标 [80,89]），
        # 取距区间最近的兜底组合，避免目标合格的学员直接得满分（优秀）
        wrong = []
        deduction = 0
        fallback_wrong: list[int] = []
        fallback_deduction = 0
        found_fallback = False
        available = list(range(total_q))
        _random.shuffle(available)
        for qi in available:
            potential = deduction + q_scores[qi]
            score_after = full_score_val - potential
            if score_after < min_target:
                # 低于区间下限：第一次越界即「最接近区间」的兜底组合
                if not found_fallback and score_after >= 0:
                    fallback_wrong = wrong + [qi + 1]
                    fallback_deduction = potential
                    found_fallback = True
                continue
            deduction = potential
            wrong.append(qi + 1)  # 1-indexed
            if score_after <= max_target:
                break
        score = max(0, full_score_val - deduction)
        if score > max_target and found_fallback:
            # 无组合落入区间：比较「区间上方的最近分数」与「下方的最近分数」取更近者
            dist_above = score - max_target
            dist_below = min_target - (full_score_val - fallback_deduction)
            if dist_below < dist_above:
                wrong = fallback_wrong
                deduction = fallback_deduction
                score = max(0, full_score_val - deduction)
        emp_no = name_to_no.get(name, "")
        wrong.sort()
        result_text = f"第{'、'.join(str(i) for i in wrong)}题错误" if wrong else "全对"
        scores.append({
            "employee_name": name,
            "employee_number": emp_no,
            "wrong_questions": wrong,
            "total_score": score,
            "grade": "优秀" if score >= el else ("合格" if score >= pl else "不合格"),
            "result_text": result_text,
            "assessed_date": today,
        })

    # 批量写入数据库（有工号按工号匹配，无工号才按姓名）
    existing_rows = (await session.execute(
        text("SELECT id, employee_number, employee_name FROM hr.qa_assessment_scores "
             "WHERE assessment_id = :aid AND is_deleted = false"),
        {"aid": assessment_id},
    )).fetchall()
    by_emp = {r[1]: r[0] for r in existing_rows if r[1]}
    by_name: dict[str, list[tuple]] = {}
    for r in existing_rows:
        by_name.setdefault(r[2], []).append((r[0], r[1]))
    updates: list[dict] = []
    inserts: list[dict] = []
    for s in scores:
        emp_no = s["employee_number"]
        existing_id = by_emp.get(emp_no) if emp_no else None
        if existing_id is None:
            name_only = [rid for rid, en in by_name.get(s["employee_name"], []) if not en]
            if len(name_only) == 1:
                existing_id = name_only[0]
        params = {
            "en": emp_no, "wq": json.dumps(s["wrong_questions"]),
            "ts": s["total_score"], "g": s["grade"], "rt": s["result_text"],
            "ad": s["assessed_date"], "nm": s["employee_name"],
        }
        if existing_id:
            params.pop("nm", None)
            params["id"] = existing_id
            updates.append(params)
        else:
            sid = uuid4()
            params.update({"sid": sid, "aid": assessment_id})
            inserts.append(params)
            if emp_no:
                by_emp[emp_no] = sid
    if updates:
        await session.execute(
            text("UPDATE hr.qa_assessment_scores SET wrong_questions=:wq, total_score=:ts, "
                 "employee_number=:en, assessed_date=:ad, grade=:g, result_text=:rt WHERE id=:id"),
            updates,
        )
    if inserts:
        await session.execute(
            text("INSERT INTO hr.qa_assessment_scores "
                 "(id, assessment_id, employee_name, employee_number, wrong_questions, "
                 " total_score, grade, result_text, assessed_date) "
                 "VALUES (:sid, :aid, :nm, :en, :wq, :ts, :g, :rt, :ad)"),
            inserts,
        )
    await session.commit()
    return success_response(data={"generated": len(scores), "scores": scores}, message=f"已随机生成 {len(scores)} 人成绩")


@router.post("/qa-assessments/{assessment_id}/sync-ledger", summary="同步成绩到培训台账")
async def sync_qa_to_ledger(
    assessment_id: UUID,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
):
    """将考核场次的成绩批量同步到培训台账。"""
    from datetime import date as _date

    # 获取考核场次
    assess = (await session.execute(
        text("SELECT subject, training_date, training_method, trainer, department FROM hr.qa_assessments WHERE id = :id AND is_deleted = false"),
        {"id": assessment_id},
    )).fetchone()
    if not assess:
        raise HTTPException(404, "考核场次不存在")
    _ensure_qa_assessment_access(hr_scope, assess[4])

    subj, train_date, method, trainer = assess[0], assess[1], assess[2], assess[3]
    td = train_date or _date.today()

    # 获取所有成绩
    scores = (await session.execute(
        text("SELECT employee_name, employee_number, total_score FROM hr.qa_assessment_scores WHERE assessment_id = :aid AND is_deleted = false"),
        {"aid": assessment_id},
    )).fetchall()

    if not scores:
        raise HTTPException(400, "该考核场次还没有成绩记录，请先保存成绩")

    synced = 0
    updated = 0
    no_emp = 0
    no_emp_names: list[str] = []

    missing_names = sorted({name for name, emp_no, _ in scores if not emp_no and name})
    name_to_no: dict[str, str] = {}
    if missing_names:
        roster_rows = (await session.execute(
            text("SELECT name, employee_number FROM hr.training_roster_profiles "
                 "WHERE name = ANY(:names) AND is_deleted = false "
                 "AND (CAST(:dept AS VARCHAR) IS NULL OR department = :dept OR actual_department = :dept) "
                 "ORDER BY CASE WHEN status = '在职' THEN 0 ELSE 1 END, employee_number"),
            {"names": missing_names, "dept": assess[4] or None},
        )).fetchall()
        grouped: dict[str, list[str]] = {}
        for nm, no in roster_rows:
            if no:
                grouped.setdefault(nm, []).append(no)
        # 同名多人时不做猜测
        name_to_no = {nm: nos[0] for nm, nos in grouped.items() if len(nos) == 1}

    resolved: dict[str, int] = {}
    for name, emp_no, score in scores:
        emp_no = emp_no or name_to_no.get(name, "")
        if not emp_no:
            no_emp += 1
            no_emp_names.append(name or "?")
            continue
        resolved[emp_no] = score or 0

    existing_ledger: dict[str, object] = {}
    if resolved:
        ledger_rows = (await session.execute(
            text("SELECT id, employee_number FROM hr.training_ledgers "
                 "WHERE employee_number = ANY(:nos) AND training_date = :td "
                 "AND training_subject = :ts AND is_deleted = false"),
            {"nos": list(resolved), "td": td, "ts": subj},
        )).fetchall()
        existing_ledger = {r[1]: r[0] for r in ledger_rows}

    ledger_updates: list[dict] = []
    ledger_inserts: list[dict] = []
    for emp_no, score in resolved.items():
        if emp_no in existing_ledger:
            ledger_updates.append({
                "ar": str(score), "tm": method or "", "t": trainer or "",
                "id": existing_ledger[emp_no],
            })
        else:
            ledger_inserts.append({
                "en": emp_no, "td": td, "ts": subj,
                "tm": method or "", "t": trainer or "", "ar": str(score),
            })
    if ledger_updates:
        await session.execute(
            text("UPDATE hr.training_ledgers SET assessment_result = :ar, "
                 "training_method = :tm, trainer = :t, updated_at = now() WHERE id = :id"),
            ledger_updates,
        )
        updated = len(ledger_updates)
    if ledger_inserts:
        await session.execute(
            text("INSERT INTO hr.training_ledgers (id, employee_number, training_date, "
                 "training_subject, training_method, trainer, assessment_result, source_type) "
                 "VALUES (gen_random_uuid(), :en, :td, :ts, :tm, :t, :ar, 'qa_assessment')"),
            ledger_inserts,
        )
        synced = len(ledger_inserts)

    await session.commit()

    msg = f"已同步 {synced} 人到培训台账"
    if updated:
        msg += f"，更新 {updated} 人已有成绩"
    if no_emp:
        msg += f"，{no_emp} 人缺工号未同步"
        if no_emp_names:
            msg += f"（{'、'.join(no_emp_names[:5])}{'...' if len(no_emp_names) > 5 else ''}）"

    return success_response(
        data={"synced": synced, "updated": updated, "skipped": 0, "no_emp": no_emp},
        message=msg,
    )


@router.delete("/qa-assessments/{assessment_id}", summary="删除考核场次")
async def delete_qa_assessment(
    assessment_id: UUID,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
):
    """软删除考核场次及关联成绩（受限用户仅可删除授权部门场次）。"""
    row = (await session.execute(
        text("SELECT department FROM hr.qa_assessments WHERE id = :id AND is_deleted = false"),
        {"id": assessment_id},
    )).fetchone()
    if not row:
        raise HTTPException(404, "考核场次不存在")
    _ensure_qa_assessment_access(hr_scope, row[0])
    await session.execute(text("UPDATE hr.qa_assessments SET is_deleted = true WHERE id = :id"), {"id": assessment_id})
    await session.execute(text("UPDATE hr.qa_assessment_scores SET is_deleted = true WHERE assessment_id = :id"), {"id": assessment_id})
    await session.flush()
    return success_response(message="考核场次已删除")


class QaRecordExportRequest(BaseModel):
    training_content: str = ""
    training_date: str = ""
    training_method: str = ""
    training_department: str = ""
    questions_json: str = "[]"
    trainee_names_json: str = "[]"
    scores_json: str = "[]"
    trainer_name: str = ""
    # 培训对象全文：厂级一级培训写「发起部门、勾选部门全体员工，及其余部门带出的角色」，四份材料同一句
    trainee_target: str = ""


@router.post("/training-notification/export-qa-record-with-scores", summary="导出含错题的完整实操记录表")
async def export_training_qa_record_with_scores(
    body: QaRecordExportRequest,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
):
    """导出含学员错题记录和评分的完整问答实操记录表。"""
    import json as _json

    _ensure_qa_assessment_access(hr_scope, body.training_department or None)

    from app.modules.hr.qa_record_generator import generate_qa_record

    questions = _json.loads(body.questions_json) if body.questions_json else []
    trainee_names = _json.loads(body.trainee_names_json) if body.trainee_names_json else []
    scores_raw = _json.loads(body.scores_json) if body.scores_json else []
    training_date_val = date.fromisoformat(body.training_date) if body.training_date else None

    # 构建带错题描述的 score entries
    score_entries = []
    for s in scores_raw:
        wrong_indices = s.get("wrong_questions", []) or []
        total_q = len(questions)
        if wrong_indices and total_q:
            # wrong_questions 约定为 1 基序号（与保存路径一致）
            wrong_nums = "、".join(str(i) for i in wrong_indices if isinstance(i, int) and 1 <= i <= total_q)
            result_text = f"第{wrong_nums}题错误，其他题目正确"
        else:
            result_text = "全对，所有题目回答正确"
        score_entries.append({
            "name": s.get("name", ""),
            "employee_number": "",
            "total_score": str(s.get("total_score", "")),
            "assessed_date": str(training_date_val) if training_date_val else "",
            "result_text": result_text,
        })

    # 尝试保存考核记录到数据库（失败不影响导出；同场次幂等，不重复插入）
    try:
        import uuid as _uuid
        # 同科目+部门+日期按最新场次复用（历史重复场次取最近一条，避免错题对不上题集）
        existing_row = (await session.execute(
            text(
                "SELECT id, excellent_line, pass_line FROM hr.qa_assessments "
                "WHERE subject = :s AND department = :d AND training_date = :date AND is_deleted = false "
                "ORDER BY created_at DESC LIMIT 1"
            ),
            {"s": body.training_content or "问答考核", "d": body.training_department, "date": training_date_val},
        )).fetchone()
        if existing_row:
            assessment_id = existing_row[0]
            el = existing_row[1] or 90
            pl = existing_row[2] or 80
            # 复用已有场次时同样把本次成绩写入（幂等：按姓名 upsert，不静默丢成绩）
            for s in scores_raw:
                name = s.get("name", "")
                if not name:
                    continue
                score = s.get("total_score", 0)
                wrong = _json.dumps(s.get("wrong_questions", []) or [])
                grade = "优秀" if score >= el else ("合格" if score >= pl else "不合格")
                prev = (await session.execute(
                    text("SELECT id FROM hr.qa_assessment_scores WHERE assessment_id = :aid AND employee_name = :nm AND is_deleted = false"),
                    {"aid": str(assessment_id), "nm": name},
                )).fetchone()
                if prev:
                    await session.execute(
                        text("UPDATE hr.qa_assessment_scores SET wrong_questions = :wrong, total_score = :score, assessed_date = :date, grade = :g WHERE id = :id"),
                        {"wrong": wrong, "score": score, "date": training_date_val, "g": grade, "id": prev[0]},
                    )
                else:
                    await session.execute(
                        text("INSERT INTO hr.qa_assessment_scores (id, assessment_id, employee_name, wrong_questions, total_score, assessed_date) VALUES (gen_random_uuid(), :aid, :name, :wrong, :score, :date)"),
                        {"aid": assessment_id, "name": name, "wrong": _json.dumps(s.get("wrong_questions", [])), "score": s.get("total_score", 0), "date": training_date_val},
                    )
        else:
            assessment_id = _uuid.uuid4()
            await session.execute(
                text("INSERT INTO hr.qa_assessments (id, subject, department, training_date, training_method, trainer, questions, trainee_names, trainee_target) VALUES (:id, :subject, :dept, :date, :method, :trainer, :questions, :trainees, :target)"),
                {"id": assessment_id, "subject": body.training_content or "问答考核", "dept": body.training_department, "date": training_date_val, "method": body.training_method, "trainer": body.trainer_name, "questions": _json.dumps(questions), "trainees": _json.dumps(trainee_names), "target": body.trainee_target.strip() or None},
            )
            for s in scores_raw:
                name = s.get("name", "")
                if not name:
                    continue
                score = s.get("total_score", 0)
                grade = "优秀" if score >= 90 else ("合格" if score >= 80 else "不合格")
                await session.execute(
                    text("INSERT INTO hr.qa_assessment_scores (id, assessment_id, employee_name, wrong_questions, total_score, grade, assessed_date) VALUES (gen_random_uuid(), :aid, :name, :wrong, :score, :g, :date)"),
                    {"aid": assessment_id, "name": name, "wrong": _json.dumps(s.get("wrong_questions", [])), "score": score, "g": grade, "date": training_date_val},
                )
        await session.commit()
    except Exception:
        import logging
        logging.getLogger(__name__).warning(
            "问答记录落库失败，已回滚（文档仍返回）", exc_info=True,
        )
        await session.rollback()

    buffer = generate_qa_record(
        training_content=body.training_content,
        training_date=training_date_val,
        training_method=body.training_method,
        training_department=body.training_department,
        questions=questions,
        trainee_names=trainee_names,
        scores=score_entries,
        trainer_name=body.trainer_name,
        trainee_target=body.trainee_target or None,
    )
    filename = f"问答实操记录表_{body.training_date}.docx"
    return StreamingResponse(
        iter([buffer.read()]),
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={"Content-Disposition": f"attachment; filename*=utf-8''{quote(filename)}"},
    )


@router.post("/training-notification/export-score-report", summary="导出成绩单")
async def export_score_report(
    body: QaRecordExportRequest,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
):
    """导出考核成绩单，同时自动录入培训台账。"""
    import json as _json

    # 自动写台账属于跨部门写操作，按部门授权校验
    _ensure_qa_assessment_access(hr_scope, body.training_department or None)

    from app.modules.hr.score_report_generator import generate_score_report

    scores_raw = _json.loads(body.scores_json) if body.scores_json else []
    training_date_val = date.fromisoformat(body.training_date) if body.training_date else None
    scores = [{"name": s.get("name", ""), "department": body.training_department, "total_score": s.get("total_score", 0)} for s in scores_raw]

    # 自动将成绩写入培训台账（批量预载；日期为空时跳过落库，保证文档仍可导出）
    if training_date_val is not None:
        missing_names = sorted({
            s.get("name", "") for s in scores_raw
            if s.get("name") and not s.get("employee_number")
        })
        name_to_no: dict[str, str] = {}
        if missing_names:
            roster_rows = (await session.execute(
                text("SELECT name, employee_number FROM hr.training_roster_profiles "
                     "WHERE name = ANY(:names) AND is_deleted = false "
                     "AND (CAST(:dept AS VARCHAR) IS NULL OR department = :dept OR actual_department = :dept) "
                     "ORDER BY CASE WHEN status = '在职' THEN 0 ELSE 1 END, employee_number"),
                {"names": missing_names, "dept": body.training_department or None},
            )).fetchall()
            grouped: dict[str, list[str]] = {}
            for nm, no in roster_rows:
                if no:
                    grouped.setdefault(nm, []).append(no)
            name_to_no = {nm: nos[0] for nm, nos in grouped.items() if len(nos) == 1}

        resolved: dict[str, str] = {}
        for s in scores_raw:
            name = s.get("name", "")
            if not name:
                continue
            emp_no = str(s.get("employee_number") or "").strip() or name_to_no.get(name, "")
            if emp_no:
                resolved[emp_no] = str(s.get("total_score", 0))

        if resolved:
            ledger_rows = (await session.execute(
                text("SELECT id, employee_number FROM hr.training_ledgers "
                     "WHERE employee_number = ANY(:nos) AND training_subject = :subj "
                     "AND training_date = :date AND is_deleted = false"),
                {"nos": list(resolved), "subj": body.training_content, "date": training_date_val},
            )).fetchall()
            existing_ledger = {r[1]: r[0] for r in ledger_rows}
            ledger_updates, ledger_inserts = [], []
            for emp_no, score in resolved.items():
                if emp_no in existing_ledger:
                    ledger_updates.append({"r": score, "id": existing_ledger[emp_no]})
                else:
                    ledger_inserts.append({
                        "en": emp_no, "subj": body.training_content,
                        "date": training_date_val, "r": score,
                    })
            if ledger_updates:
                await session.execute(
                    text("UPDATE hr.training_ledgers SET assessment_result = :r, "
                         "updated_at = now() WHERE id = :id"),
                    ledger_updates,
                )
            if ledger_inserts:
                await session.execute(
                    text("INSERT INTO hr.training_ledgers (id, employee_number, training_subject, "
                         "training_date, assessment_result, source_type) "
                         "VALUES (gen_random_uuid(), :en, :subj, :date, :r, 'manual')"),
                    ledger_inserts,
                )
    await session.commit()

    buffer = await render_training_document(
        session, "score_report",
        lambda tb: generate_score_report(
            training_content=body.training_content, training_date=body.training_date,
            department=body.training_department, scores=scores, template_bytes=tb,
        ),
    )
    filename = f"成绩单_{body.training_date}.docx"
    return StreamingResponse(
        iter([buffer.read()]),
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={"Content-Disposition": f"attachment; filename*=utf-8''{quote(filename)}"},
    )


@router.post("/training-notification/export-qa-record", summary="导出问答实操记录表")
async def export_training_qa_record(
    training_content: str = Form("", description="培训内容"),
    training_purpose: str = Form("", description="培训目的"),
    training_date: str = Form("", description="培训日期"),
    training_method: str = Form("", description="培训方式"),
    training_department: str = Form("", description="受训部门"),
    questions_json: str = Form("[]", description="题目JSON"),
    trainee_names_json: str = Form("[]", description="学员姓名JSON"),
    trainee_target: str = Form("", description="培训对象全文（厂级一级培训：发起部门、勾选部门全体员工，及其余部门带出的角色）"),
    session: AsyncSession = Depends(get_db),
):
    """从培训通知页直接导出问答实操记录表（有题目时得分情况自动随机生成，见 qa_auto_scores）。"""
    import json as _json

    from app.modules.hr.qa_record_generator import generate_qa_record

    questions = _json.loads(questions_json) if questions_json else []
    trainee_names = _json.loads(trainee_names_json) if trainee_names_json else []
    training_date_val = date.fromisoformat(training_date) if training_date else None

    buffer = await render_training_document(
        session, "qa_record",
        lambda tb: generate_qa_record(
            training_content=training_content,
            training_purpose=training_purpose,
            training_date=training_date_val,
            training_method=training_method,
            training_department=training_department,
            questions=questions,
            trainee_names=trainee_names,
            auto_fill_scores=True,
            trainee_target=trainee_target or None,
            template_bytes=tb,
        ),
    )
    filename = f"问答实操记录表_{training_date}.docx"
    return StreamingResponse(
        iter([buffer.read()]),
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={"Content-Disposition": f"attachment; filename*=utf-8''{quote(filename)}"},
    )


@router.get("/qa-assessments/{assessment_id}/export-record", summary="导出问答记录表")
async def export_qa_record(
    assessment_id: UUID,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
):
    """导出问答实操记录表 docx。"""
    import json as _json

    from app.modules.hr.qa_record_generator import generate_qa_record

    row = (await session.execute(
        text("SELECT subject, department, training_date, training_method, trainer, questions, trainee_names, trainee_target FROM hr.qa_assessments WHERE id = :id AND is_deleted = false"),
        {"id": assessment_id},
    )).fetchone()
    if not row:
        raise HTTPException(404, "考核场次不存在")
    _ensure_qa_assessment_access(hr_scope, row[1])

    scores = (await session.execute(
        text("SELECT employee_name, employee_number, wrong_questions, total_score, assessed_date FROM hr.qa_assessment_scores WHERE assessment_id = :aid AND is_deleted = false"),
        {"aid": assessment_id},
    )).fetchall()

    questions = row[5] if isinstance(row[5], list) else (_json.loads(row[5]) if row[5] else [])
    trainee_names = row[6] if isinstance(row[6], list) else (_json.loads(row[6]) if row[6] else [])
    # 建场次时存过的培训对象全文（厂级一级培训）照那句写；没存过的按部门口径
    trainee_target = (row[7] or "").strip() or None

    score_entries = []
    for s in scores:
        wrong = s[2] if isinstance(s[2], list) else (_json.loads(s[2]) if s[2] else [])
        wrong_set = set(wrong)
        total_q = len(questions)
        # wrong_questions 存储为 1 基序号，渲染需用 1 基比较（原 0 基比较整体错位一位）
        wrong_nums = "、".join(str(i) for i in range(1, total_q + 1) if i in wrong_set) if total_q else ""
        result_text = f"第{wrong_nums}题错误，其他题目正确" if wrong_nums else "全对，所有题目回答正确"
        score_entries.append({
            "name": s[0],
            "employee_number": s[1] or "",
            "total_score": str(s[3]) if s[3] is not None else "",
            "assessed_date": str(s[4]) if s[4] else "",
            "result_text": result_text,
        })

    try:
        buffer = await render_training_document(
            session, "qa_record",
            lambda tb: generate_qa_record(
                training_content=row[0] or "",
                training_department=row[1] or "",
                training_date=row[2],
                training_method=row[3] or "",
                trainer_name=row[4] or "",
                questions=questions,
                trainee_names=trainee_names,
                scores=score_entries,
                trainee_target=trainee_target,
                template_bytes=tb,
            ),
        )
    except Exception as e:
        raise HTTPException(400, f"生成记录表失败: {e}")

    def _iter(): buffer.seek(0); yield buffer.read()
    return StreamingResponse(_iter(), media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={"Content-Disposition": "attachment; filename=qa_record.docx"})


@router.get("/qa-assessments/{assessment_id}/export-evaluation", summary="导出培训效果评估表")
async def export_qa_evaluation(
    assessment_id: UUID,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
):
    """导出培训效果评估表 docx。自动从成绩数据汇总统计。"""
    from app.modules.hr.evaluation_document_generator import (
        TrainingEvaluationInput,
        generate_training_evaluation,
    )

    row = (await session.execute(
        text("SELECT subject, department, training_date, training_method, trainer, assessment_method, excellent_line, pass_line, trainee_target FROM hr.qa_assessments WHERE id = :id AND is_deleted = false"),
        {"id": assessment_id},
    )).fetchone()
    if not row:
        raise HTTPException(404, "考核场次不存在")
    _ensure_qa_assessment_access(hr_scope, row[1])

    scores = (await session.execute(
        text("SELECT employee_name, total_score FROM hr.qa_assessment_scores WHERE assessment_id = :aid AND is_deleted = false"),
        {"aid": assessment_id},
    )).fetchall()

    # 从成绩汇总统计（等级线取场次配置，缺省 90/80）
    excellent_line = row[6] or 90
    pass_line = row[7] or 80
    total = len(scores)
    excellent = sum(1 for s in scores if (s[1] or 0) >= excellent_line)
    qualified = sum(1 for s in scores if pass_line <= (s[1] or 0) < excellent_line)
    unqualified = sum(1 for s in scores if (s[1] or 0) < pass_line)

    # 应到人数 = 部门总人数
    dept_count = (await session.execute(
        text("SELECT count(*) FROM hr.training_roster_profiles WHERE department = :d AND is_deleted = false AND status = '在职'"),
        {"d": row[1] or ""},
    )).scalar()
    expected = dept_count if dept_count else None

    pass_rate = f"{(excellent + qualified) / max(total, 1) * 100:.0f}%" if total > 0 else ""
    participation = f"{total / max(expected or total, 1) * 100:.0f}%" if total > 0 else ""

    payload = TrainingEvaluationInput(
        subject=row[0] or "",
        training_date=row[2],
        training_method=row[3] or "",
        trainer=row[4] or "",
        assessment_method=row[5] or "",
        trainee_names=[s[0] for s in scores],
        expected_count=expected,
        actual_count=total if total > 0 else None,
        exam_count=total if total > 0 else None,
        excellent_count=excellent if total > 0 else None,
        qualified_count=qualified if total > 0 else None,
        unqualified_count=unqualified if total > 0 else None,
        pass_rate=pass_rate or None,
        participation_rate=participation or None,
        # 厂级一级培训建场次时存过培训对象全文：照那句写（与通知/签到/记录表同一句）；
        # 没存过的场次不带，仍按原口径写受训人姓名
        trainee_target=(row[8] or "").strip() or None,
    )
    try:
        buffer = await render_training_document(
            session, "training_evaluation",
            lambda tb: generate_training_evaluation(payload, template_bytes=tb),
        )
    except Exception as e:
        raise HTTPException(400, f"生成评估表失败: {e}")

    def _iter(): buffer.seek(0); yield buffer.read()
    return StreamingResponse(_iter(), media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={"Content-Disposition": "attachment; filename=qa_evaluation.docx"})


@router.get("/qa-assessments/{assessment_id}/export-scores", summary="导出成绩单")
async def export_qa_scores(
    assessment_id: UUID,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
):
    """导出成绩单 docx（使用成绩单模板），并自动同步成绩到培训台账。"""
    from datetime import date as _date

    from app.modules.hr.score_report_generator import generate_score_report

    row = (await session.execute(
        text("SELECT subject, department, training_date, training_method, trainer FROM hr.qa_assessments WHERE id = :id AND is_deleted = false"),
        {"id": assessment_id},
    )).fetchone()
    if not row:
        raise HTTPException(404, "考核场次不存在")
    _ensure_qa_assessment_access(hr_scope, row[1])

    subj, dept, train_date, method, trainer = row

    scores = (await session.execute(
        text("SELECT employee_name, employee_number, total_score FROM hr.qa_assessment_scores WHERE assessment_id = :aid AND is_deleted = false ORDER BY employee_name"),
        {"aid": assessment_id},
    )).fetchall()

    dept = dept or ""
    score_list = [{"name": s[0], "total_score": s[2] or 0, "department": dept} for s in scores]

    # 同步到培训台账
    def _d(v):
        if not v: return None
        try: return _date.fromisoformat(str(v))
        except: return None

    td = _d(train_date) or _date.today()
    # 没工号时按本场次部门反查（同名多人不猜测）
    missing_names = sorted({s[0] for s in scores if s[0] and not s[1]})
    name_to_no: dict[str, str] = {}
    if missing_names:
        roster_rows = (await session.execute(
            text("SELECT name, employee_number FROM hr.training_roster_profiles "
                 "WHERE name = ANY(:names) AND is_deleted = false "
                 "AND (CAST(:dept AS VARCHAR) IS NULL OR department = :dept OR actual_department = :dept) "
                 "ORDER BY CASE WHEN status = '在职' THEN 0 ELSE 1 END, employee_number"),
            {"names": missing_names, "dept": dept or None},
        )).fetchall()
        grouped: dict[str, list[str]] = {}
        for nm, no in roster_rows:
            if no:
                grouped.setdefault(nm, []).append(no)
        name_to_no = {nm: nos[0] for nm, nos in grouped.items() if len(nos) == 1}

    resolved: dict[str, int] = {}
    for s in scores:
        emp_no = s[1] or name_to_no.get(s[0], "")
        if emp_no:
            resolved[emp_no] = s[2] or 0
    if resolved:
        ledger_rows = (await session.execute(
            text("SELECT id, employee_number FROM hr.training_ledgers "
                 "WHERE employee_number = ANY(:nos) AND training_date = :td "
                 "AND training_subject = :ts AND is_deleted = false"),
            {"nos": list(resolved), "td": td, "ts": subj},
        )).fetchall()
        existing_ledger = {r[1]: r[0] for r in ledger_rows}
        ledger_updates, ledger_inserts = [], []
        for emp_no, score in resolved.items():
            if emp_no in existing_ledger:
                ledger_updates.append({
                    "ar": str(score), "tm": method, "t": trainer,
                    "id": existing_ledger[emp_no],
                })
            else:
                ledger_inserts.append({
                    "en": emp_no, "td": td, "ts": subj,
                    "tm": method, "t": trainer, "ar": str(score),
                })
        if ledger_updates:
            await session.execute(
                text("UPDATE hr.training_ledgers SET assessment_result = :ar, "
                     "training_method = :tm, trainer = :t, updated_at = now() WHERE id = :id"),
                ledger_updates,
            )
        if ledger_inserts:
            await session.execute(
                text("INSERT INTO hr.training_ledgers (id, employee_number, training_date, "
                     "training_subject, training_method, trainer, assessment_result, source_type) "
                     "VALUES (gen_random_uuid(), :en, :td, :ts, :tm, :t, :ar, 'qa_assessment')"),
                ledger_inserts,
            )
    await session.commit()

    try:
        buffer = await render_training_document(
            session, "score_report",
            lambda tb: generate_score_report(
                training_content=row[0] or "",
                training_date=str(row[2] or ""),
                department=row[1] or "",
                scores=score_list,
                template_bytes=tb,
            ),
        )
    except FileNotFoundError as e:
        raise HTTPException(400, str(e))
    except Exception as e:
        raise HTTPException(400, f"生成成绩单失败: {e}")

    def _iter(): buffer.seek(0); yield buffer.read()
    return StreamingResponse(_iter(),
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={"Content-Disposition": "attachment; filename=score_report.docx"})


@router.get("/training-ledgers/{record_id}", summary="培训台账记录详情")
async def get_training_ledger(
    record_id: UUID,
    service: TrainingLedgerService = Depends(get_training_ledger_service),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
):
    record = await service.get_record(record_id)
    await _ensure_ledger_access(record, hr_scope, session)
    return success_response(
        data=TrainingLedgerResponse.model_validate(record).model_dump(mode="json"),
    )


@router.put("/training-ledgers/{record_id}", summary="更新培训台账记录")
async def update_training_ledger(
    record_id: UUID,
    payload: TrainingLedgerUpdate,
    service: TrainingLedgerService = Depends(get_training_ledger_service),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
):
    record = await service.get_record(record_id)
    await _ensure_ledger_access(record, hr_scope, session)
    record = await service.update_record(record_id, payload)
    return success_response(
        data=TrainingLedgerResponse.model_validate(record).model_dump(mode="json"),
        message="培训台账记录更新成功",
    )


@router.delete("/training-ledgers/{record_id}", summary="删除培训台账记录")
async def delete_training_ledger(
    record_id: UUID,
    service: TrainingLedgerService = Depends(get_training_ledger_service),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
):
    record = await service.get_record(record_id)
    await _ensure_ledger_access(record, hr_scope, session)
    await service.delete_record(record_id)
    return success_response(message="培训台账记录删除成功")


# ─── AnnualTrainingPlan Routes ───

@router.post("/annual-training-plans/upload", summary="上传年度培训计划")
async def upload_annual_training_plan(
    file: UploadFile,
    service: EmployeeService = Depends(get_employee_service),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
):
    """上传 Excel 年度培训计划，按年度+部门自动分类为计划项；厂级行（部门写「厂级」或培训对象为公司全员类）归入「厂级」计划。受限用户仅可导入授权部门行。"""
    if not file.filename or not file.filename.endswith(".xlsx"):
        raise HTTPException(400, "仅支持 .xlsx 格式；旧版 .xls 请用 Excel 另存为 .xlsx 后上传")
    allowed = None if hr_scope.is_unrestricted else hr_scope.scoped_departments
    try:
        content = await file.read()
        result = await service.upload_annual_plan(content, allowed_departments=allowed)
    except ValueError as e:
        raise HTTPException(400, str(e))
    # 「其中 N 条归入厂级」让上传的人一眼看出厂级行有没有被识别出来
    factory_note = f"，其中 {result['factory_level']} 条归入厂级" if result.get('factory_level') else ""
    if result.get('moved_to_factory'):
        factory_note += f"（{result['moved_to_factory']} 条由主办部门计划挪入）"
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
):
    scoped_departments: set[str] | None = None
    if not hr_scope.is_unrestricted:
        if not hr_scope.scoped_departments:
            # 年度计划按部门归属，self_only 无对应数据
            raise ForbiddenException("数据范围限制：仅可访问本人相关数据")
        # 授权部门 + 「厂级」培训（厂级培训所有部门可见可操作）
        scoped_departments = set(hr_scope.scoped_departments) | {"厂级"}
        department = None
    plans, total = await service.list_plans(
        year=year,
        department=department,
        departments=scoped_departments,
        page=page_params.page,
        page_size=page_params.page_size,
    )
    # 批量查每个计划的培训完成进度
    plan_ids = [p.id for p in plans]
    progress_map: dict = {}
    if plan_ids:
        rows = (await session.execute(
            text("SELECT plan_id, count(*) as total, sum(CASE WHEN tracking_status = '完成' THEN 1 ELSE 0 END) as done FROM hr.annual_training_plan_items WHERE plan_id = ANY(:pids) AND is_deleted = false GROUP BY plan_id"),
            {"pids": plan_ids},
        )).fetchall()
        progress_map = {str(r[0]): f"{int(r[2] or 0)}/{int(r[1])} 已完成" for r in rows}

    data = [
        {
            **AnnualTrainingPlanResponse.model_validate(p).model_dump(mode="json"),
            "training_progress": progress_map.get(str(p.id), ""),
        }
        for p in plans
    ]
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
):
    # 数据范围：受限用户仅可为本部门（或全员可见的「厂级」）建计划；self_only 无部门数据可写
    hr_scope.ensure_dept_writable(
        [payload.department if payload.department != "厂级" else None]
    )
    plan = await service.create_plan(payload)
    return success_response(
        data=AnnualTrainingPlanResponse.model_validate(plan).model_dump(mode="json"),
        message="年度培训计划创建成功",
        status_code=201,
    )


@router.get("/annual-training-plans/{plan_id}", summary="年度培训计划详情")
async def get_annual_training_plan(
    plan_id: UUID,
    service: AnnualTrainingPlanService = Depends(get_annual_training_plan_service),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
):
    await _ensure_annual_plan_in_scope(plan_id, hr_scope, session, factory_access="read")
    plan = await service.get_plan(plan_id)
    return success_response(
        data=AnnualTrainingPlanResponse.model_validate(plan).model_dump(mode="json"),
    )


@router.put("/annual-training-plans/{plan_id}", summary="更新年度培训计划")
async def update_annual_training_plan(
    plan_id: UUID,
    payload: AnnualTrainingPlanUpdate,
    service: AnnualTrainingPlanService = Depends(get_annual_training_plan_service),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
):
    await _ensure_annual_plan_in_scope(plan_id, hr_scope, session)
    plan = await service.update_plan(plan_id, payload)
    return success_response(
        data=AnnualTrainingPlanResponse.model_validate(plan).model_dump(mode="json"),
        message="年度培训计划更新成功",
    )


@router.delete("/annual-training-plans/{plan_id}", summary="删除年度培训计划")
async def delete_annual_training_plan(
    plan_id: UUID,
    service: AnnualTrainingPlanService = Depends(get_annual_training_plan_service),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
):
    await _ensure_annual_plan_in_scope(plan_id, hr_scope, session)
    await service.delete_plan(plan_id)
    return success_response(message="年度培训计划删除成功")


@router.get("/annual-plan-items", summary="全部年度计划明细（扁平列表）")
async def list_all_annual_plan_items(
    year: int | None = Query(None, description="年度筛选"),
    department: str | None = Query(None, description="部门筛选"),
    keyword: str | None = Query(None, description="培训内容关键词"),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
):
    """返回所有年度计划明细的扁平列表，关联部门信息，用于表格展示。"""
    conditions = ["i.is_deleted = false", "p.is_deleted = false"]
    params: dict = {}
    if not hr_scope.is_unrestricted:
        if not hr_scope.scoped_departments:
            # 年度计划按部门归属，self_only 无对应数据
            raise ForbiddenException("数据范围限制：仅可访问本人相关数据")
        # 授权部门 + 「厂级」培训（所有部门可见）
        depts = sorted(set(hr_scope.scoped_departments) | {"厂级"})
        placeholders = ", ".join(f":dept_{i}" for i in range(len(depts)))
        conditions.append(f"p.department IN ({placeholders})")
        for i, d in enumerate(depts):
            params[f"dept_{i}"] = d
        department = None
    if year is not None:
        conditions.append("p.year = :year")
        params["year"] = year
    if department:
        conditions.append("p.department ILIKE :dept")
        params["dept"] = f"%{department}%"
    if keyword:
        conditions.append("i.content_and_textbook ILIKE :kw")
        params["kw"] = f"%{keyword}%"

    where = " AND ".join(conditions)
    sql = text(f"""
        SELECT i.id, i.month, i.content_and_textbook, i.target_audience,
               i.position_and_count, i.training_method, i.duration_hours,
               i.confirmer, i.confirm_date, i.remarks, i.tracking_status,
               i.location, i.assessment_method, i.notes,
               p.department, p.year, p.id as plan_id
        FROM hr.annual_training_plan_items i
        JOIN hr.annual_training_plans p ON i.plan_id = p.id
        WHERE {where}
        ORDER BY p.department, i.month
    """)
    rows = (await session.execute(sql, params)).all()

    return success_response(data=[
        {
            "id": str(r[0]), "month": r[1], "content_and_textbook": r[2],
            "target_audience": r[3], "position_and_count": r[4],
            "training_method": r[5], "duration_hours": r[6],
            "confirmer": r[7], "confirm_date": str(r[8]) if r[8] else None,
            "remarks": r[9], "tracking_status": r[10],
            "location": r[11], "assessment_method": r[12], "notes": r[13],
            "department": r[14], "year": r[15], "plan_id": str(r[16]),
        }
        for r in rows
    ])


@router.get("/annual-training-plans/{plan_id}/items", summary="年度计划明细列表")
async def list_annual_training_plan_items(
    plan_id: UUID,
    service: AnnualTrainingPlanItemService = Depends(get_annual_training_plan_item_service),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
):
    await _ensure_annual_plan_in_scope(plan_id, hr_scope, session, factory_access="read")
    items = await service.list_items(plan_id)
    data = [
        AnnualTrainingPlanItemResponse.model_validate(i).model_dump(mode="json")
        for i in items
    ]
    return success_response(data=data)


class CreatePlanItemBody(BaseModel):
    month: str | None = None
    content_and_textbook: str | None = None
    target_audience: str | None = None
    position_and_count: str | None = None
    training_method: str | None = None
    assessment_method: str | None = None
    location: str | None = None
    duration_hours: float | None = None
    confirm_date: str | None = None
    notes: str | None = None
    remarks: str | None = None


@router.post("/annual-training-plans/{plan_id}/items", summary="新增年度计划明细")
async def create_annual_training_plan_item(
    plan_id: UUID,
    payload: CreatePlanItemBody,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
):
    from datetime import date as dt_date

    from app.modules.hr.models import AnnualTrainingPlanItem

    await _ensure_annual_plan_in_scope(plan_id, hr_scope, session, factory_access="write")
    item = AnnualTrainingPlanItem(plan_id=plan_id, **payload.model_dump(exclude_none=True))
    if payload.confirm_date:
        try:
            item.confirm_date = dt_date.fromisoformat(payload.confirm_date)
        except ValueError:
            # 非法日期直接 400，不留脏值到 flush 时炸库
            raise HTTPException(400, f"确认日期格式不正确：{payload.confirm_date}")
    session.add(item)
    await session.flush()
    return success_response(
        data=AnnualTrainingPlanItemResponse.model_validate(item).model_dump(mode="json"),
        message="创建成功",
        status_code=201,
    )


@router.delete("/annual-training-plans/{plan_id}/items/{item_id}", summary="删除年度计划明细")
async def delete_annual_training_plan_item(
    plan_id: UUID,
    item_id: UUID,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
):
    """软删除一条年度计划明细。"""
    await _ensure_annual_plan_in_scope(plan_id, hr_scope, session, factory_access="write")
    from app.modules.hr.models import AnnualTrainingPlanItem
    item = (await session.execute(
        select(AnnualTrainingPlanItem).where(
            AnnualTrainingPlanItem.id == item_id,
            AnnualTrainingPlanItem.plan_id == plan_id,
            AnnualTrainingPlanItem.is_deleted == False,
        )
    )).scalar_one_or_none()
    if not item:
        raise HTTPException(404, "明细不存在")
    # 软删除计划明细；员工的培训台账是历史记录，不做任何级联删除
    item.is_deleted = True
    await session.flush()
    return success_response(message="删除成功")


@router.put("/annual-training-plans/{plan_id}/items/batch", summary="批量更新年度计划明细")
async def batch_update_annual_training_plan_items(
    plan_id: UUID,
    payload: AnnualTrainingPlanItemBatchUpdate,
    service: AnnualTrainingPlanItemService = Depends(get_annual_training_plan_item_service),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
):
    await _ensure_annual_plan_in_scope(plan_id, hr_scope, session, factory_access="write")
    items = await service.batch_update_items(plan_id, payload)
    data = [
        AnnualTrainingPlanItemResponse.model_validate(i).model_dump(mode="json")
        for i in items
    ]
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
):
    """修改一条年度计划明细（编辑弹窗整行回传，显式传 null 即清空该字段）。

    路由必须声明在 items/batch 之后：放前面的话 PUT items/batch 会先撞上
    {item_id} 路由，「batch」解析不了 UUID 直接 422。
    """
    from datetime import date as dt_date

    from app.modules.hr.models import AnnualTrainingPlanItem

    await _ensure_annual_plan_in_scope(plan_id, hr_scope, session, factory_access="write")
    item = (await session.execute(
        select(AnnualTrainingPlanItem).where(
            AnnualTrainingPlanItem.id == item_id,
            AnnualTrainingPlanItem.plan_id == plan_id,
            AnnualTrainingPlanItem.is_deleted == False,
        )
    )).scalar_one_or_none()
    if not item:
        raise HTTPException(404, "明细不存在")
    # exclude_unset：弹窗整行回传，清空的字段显式传 null——传了 null 的字段清空，没传的不动
    for field, value in payload.model_dump(exclude_unset=True).items():
        if field == "confirm_date":
            if value in (None, ""):
                item.confirm_date = None
            else:
                try:
                    item.confirm_date = dt_date.fromisoformat(value)
                except ValueError:
                    # 非法日期直接 400，不留脏值到 flush 时炸库
                    raise HTTPException(400, f"实施日期格式不正确：{value}")
        else:
            setattr(item, field, value)
    await session.flush()
    # flush 会把 onupdate 的 updated_at 标过期，不 refresh 的话下面序列化
    # 取 updated_at 触发同步懒加载，直接 MissingGreenlet 炸 500
    await session.refresh(item)
    return success_response(
        data=AnnualTrainingPlanItemResponse.model_validate(item).model_dump(mode="json"),
        message="保存成功",
    )


def _generate_annual_plan_excel(plan: dict, items: list[dict]) -> BytesIO:
    """Generate annual training plan Excel based on 7.7 template format."""
    wb = Workbook()
    ws = wb.active
    ws.title = "年度培训计划"

    # Styles
    thin_border = Border(
        left=Side(style="thin"), right=Side(style="thin"),
        top=Side(style="thin"), bottom=Side(style="thin"),
    )
    center_align = Alignment(horizontal="center", vertical="center", wrap_text=True)
    left_align = Alignment(horizontal="left", vertical="center", wrap_text=True)
    header_fill = PatternFill(start_color="D9E1F2", end_color="D9E1F2", fill_type="solid")
    bold_font = Font(bold=True, size=11)
    title_font = Font(bold=True, size=16)

    # Column widths
    ws.column_dimensions["A"].width = 6
    ws.column_dimensions["B"].width = 14
    ws.column_dimensions["C"].width = 32
    ws.column_dimensions["D"].width = 16
    ws.column_dimensions["E"].width = 16
    ws.column_dimensions["F"].width = 10
    ws.column_dimensions["G"].width = 12
    ws.column_dimensions["H"].width = 14
    ws.column_dimensions["I"].width = 10

    # Title row
    ws.merge_cells("A1:I1")
    ws["A1"] = f"{plan['year']} 年培训计划"
    ws["A1"].font = title_font
    ws["A1"].alignment = Alignment(horizontal="center", vertical="center")
    ws.row_dimensions[1].height = 30

    # Department row
    ws.merge_cells("A2:I2")
    ws["A2"] = f"部门：{plan['department']}"
    ws["A2"].font = bold_font
    ws["A2"].alignment = left_align
    ws.row_dimensions[2].height = 22

    # Header row
    headers = ["序号", "培训季度及课时", "培训内容及使用教材", "培训对象",
               "授课单位及授课人", "考核方式", "培训跟踪", "确认人/日期", "备注"]
    for col, header in enumerate(headers, 1):
        cell = ws.cell(row=3, column=col, value=header)
        cell.font = bold_font
        cell.fill = header_fill
        cell.border = thin_border
        cell.alignment = center_align
    ws.row_dimensions[3].height = 28

    # Data rows
    for idx, item in enumerate(items, 1):
        row = 3 + idx
        quarter = item.get("month") or ""
        hours = item.get("duration_hours")
        quarter_hours = f"{quarter}\n{hours}课时" if hours else quarter

        values = [
            idx,
            quarter_hours,
            item.get("content_and_textbook") or "",
            item.get("target_audience") or "",
            item.get("position_and_count") or "",
            item.get("training_method") or "",
            item.get("tracking_status") or "",
            f"{item.get('confirmer') or ''}{' / ' + str(item.get('confirm_date')) if item.get('confirm_date') else ''}",
            item.get("remarks") or "",
        ]
        for col, val in enumerate(values, 1):
            cell = ws.cell(row=row, column=col, value=val)
            cell.border = thin_border
            cell.alignment = center_align if col in (1, 2, 6, 7) else left_align
        ws.row_dimensions[row].height = 36

    # Pad to at least 12 rows
    while len(items) < 12:
        row = 3 + len(items) + 1
        for col in range(1, 10):
            cell = ws.cell(row=row, column=col, value="")
            cell.border = thin_border
        ws.row_dimensions[row].height = 36
        items.append({})

    # Footer row
    footer_row = 4 + len(items) + 1
    ws.merge_cells(f"A{footer_row}:E{footer_row}")
    ws.cell(row=footer_row, column=1, value="制表人/日期：")
    ws.cell(row=footer_row, column=1).alignment = left_align
    ws.cell(row=footer_row, column=1).border = thin_border
    for c in range(2, 6):
        ws.cell(row=footer_row, column=c).border = thin_border

    ws.merge_cells(f"F{footer_row}:I{footer_row}")
    ws.cell(row=footer_row, column=6, value="部门负责人/日期：")
    ws.cell(row=footer_row, column=6).alignment = left_align
    ws.cell(row=footer_row, column=6).border = thin_border
    for c in range(7, 10):
        ws.cell(row=footer_row, column=c).border = thin_border

    buffer = BytesIO()
    wb.save(buffer)
    buffer.seek(0)
    return buffer


@router.post("/annual-training-plans/complete-by-content", summary="按培训内容标记完成")
async def complete_plan_by_content(
    payload: dict = None,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
):
    """根据培训内容标记匹配的年度计划明细为已完成（受限用户仅其授权部门）。"""
    from app.modules.hr.models import AnnualTrainingPlan, AnnualTrainingPlanItem
    content = payload.get("content", "") if payload else ""
    if not content:
        raise HTTPException(400, "缺少培训内容")
    stmt = (
        select(AnnualTrainingPlanItem)
        .join(AnnualTrainingPlan, AnnualTrainingPlanItem.plan_id == AnnualTrainingPlan.id)
        .where(
            AnnualTrainingPlanItem.content_and_textbook == content,
            AnnualTrainingPlanItem.is_deleted == False,
            AnnualTrainingPlan.is_deleted == False,
        )
    )
    if not hr_scope.is_unrestricted:
        if not hr_scope.scoped_departments:
            raise HTTPException(403, "数据范围限制：仅可访问本人相关数据")
        stmt = stmt.where(AnnualTrainingPlan.department.in_(hr_scope.scoped_departments))
    items = (await session.execute(stmt)).scalars().all()
    for item in items:
        item.tracking_status = "完成"
    await session.flush()
    return success_response(data={"updated": len(items)}, message=f"已标记 {len(items)} 条为完成")


@router.get("/annual-training-plans/{plan_id}/export", summary="导出年度培训计划Excel")
async def export_annual_training_plan(
    plan_id: UUID,
    plan_service: AnnualTrainingPlanService = Depends(get_annual_training_plan_service),
    item_service: AnnualTrainingPlanItemService = Depends(get_annual_training_plan_item_service),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
):
    """根据年度计划数据生成并导出Excel文件（7.7年度培训计划格式）。"""
    await _ensure_annual_plan_in_scope(plan_id, hr_scope, session, factory_access="read")
    plan = await plan_service.get_plan(plan_id)
    items = await item_service.list_items(plan_id)

    plan_dict = AnnualTrainingPlanResponse.model_validate(plan).model_dump(mode="json")
    item_dicts = [
        AnnualTrainingPlanItemResponse.model_validate(i).model_dump(mode="json")
        for i in items
    ]

    buffer = _generate_annual_plan_excel(plan_dict, item_dicts)
    buffer.seek(0)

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

# ─── Trainer Routes ───


@router.post("/trainers/upload", summary="上传内训师台账")
async def upload_trainers(
    file: UploadFile,
    service: EmployeeService = Depends(get_employee_service),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
):
    """上传 Excel 内训师名单，按姓名+部门自动新增或更新。受限用户仅可导入本部门数据。"""
    if not file.filename or not file.filename.endswith(".xlsx"):
        raise HTTPException(400, "仅支持 .xlsx 格式；旧版 .xls 请用 Excel 另存为 .xlsx 后上传")
    allowed = None if hr_scope.is_unrestricted else hr_scope.scoped_departments
    if not hr_scope.is_unrestricted and not allowed:
        raise ForbiddenException("数据范围限制：仅可操作本人相关数据")
    try:
        content = await file.read()
        result = await service.upload_trainers(content, allowed_departments=allowed)
    except ValueError as e:
        raise HTTPException(400, str(e))
    msg = f"新增 {result['created']}，更新 {result['updated']}"
    if result.get("skipped"):
        msg += f"，跳过 {result['skipped']}（非本部门）"
    return success_response(data=result, message=msg)


@router.get("/trainers", summary="内训师台账列表", response_model=TrainerListResponse)
async def list_trainers(
    department: str | None = Query(None),
    keyword: str | None = Query(None),
    is_level1: str | None = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=200),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
):
    from app.core.response import paginated_response
    from app.modules.hr.models import HrTrainer

    if not hr_scope.is_unrestricted:
        if not hr_scope.scoped_departments:
            # 内训师按部门归属，self_only 无对应数据
            raise ForbiddenException("数据范围限制：仅可访问本人相关数据")
        if len(hr_scope.scoped_departments) == 1:
            department = next(iter(hr_scope.scoped_departments))
        # 多部门：department 保持 None，在 query 层用 IN 处理
    query = select(HrTrainer).where(HrTrainer.is_deleted == False)
    count_q = select(func.count()).select_from(HrTrainer).where(HrTrainer.is_deleted == False)
    if department:
        query = query.where(HrTrainer.department == department)
        count_q = count_q.where(HrTrainer.department == department)
    elif not hr_scope.is_unrestricted and hr_scope.scoped_departments:
        query = query.where(HrTrainer.department.in_(hr_scope.scoped_departments))
        count_q = count_q.where(HrTrainer.department.in_(hr_scope.scoped_departments))
    if is_level1:
        query = query.where(HrTrainer.is_level1 == is_level1)
        count_q = count_q.where(HrTrainer.is_level1 == is_level1)
    if keyword:
        query = query.where(
            or_(HrTrainer.name.ilike(f"%{keyword}%"), HrTrainer.trainable_departments.ilike(f"%{keyword}%"))
        )
        count_q = count_q.where(
            or_(HrTrainer.name.ilike(f"%{keyword}%"), HrTrainer.trainable_departments.ilike(f"%{keyword}%"))
        )

    total = (await session.execute(count_q)).scalar() or 0
    # 部门按培训系统的部门顺序排（同一部门内按姓名）
    rows = (await session.execute(
        query.order_by(training_department_order_sql(HrTrainer.department), HrTrainer.name)
        .offset((page - 1) * page_size).limit(page_size)
    )).scalars().all()

    return paginated_response(
        data=[TrainerResponse.model_validate(r).model_dump(mode="json") for r in rows],
        page=page, page_size=page_size, total=total,
    )


class TrainerCreate(BaseModel):
    name: str
    department: str | None = None
    trainable_departments: str | None = None
    qualification_scope: str | None = None
    certification_date: date | None = None
    confirmation_date: date | None = None
    confirmation_reminder: date | None = None
    is_level1: str | None = None
    admin: str | None = None
    remarks: str | None = None
    period: str | None = None


@router.post("/trainers", summary="新增内训师")
async def create_trainer(
    payload: TrainerCreate,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
):
    from app.modules.hr.models import HrTrainer
    # 本部门数据范围：部门为空时取用户唯一授权部门，指定部门必须在授权范围内
    if not hr_scope.is_unrestricted:
        if not payload.department and len(hr_scope.scoped_departments) == 1:
            payload.department = next(iter(hr_scope.scoped_departments))
        if not payload.department:
            raise HTTPException(400, "部门不能为空（数据范围限制下无法自动归属）")
        hr_scope.ensure_dept_writable([payload.department])
    elif not payload.department:
        raise HTTPException(400, "部门不能为空")
    t = HrTrainer(**payload.model_dump())
    session.add(t)
    await session.flush()
    return success_response(data=TrainerResponse.model_validate(t).model_dump(mode="json"), message="创建成功", status_code=201)


@router.put("/trainers/{trainer_id}", summary="更新内训师")
async def update_trainer(
    trainer_id: UUID,
    payload: TrainerCreate,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
):
    from app.modules.hr.models import HrTrainer
    t = (await session.execute(select(HrTrainer).where(HrTrainer.id == trainer_id, HrTrainer.is_deleted == False))).scalar_one_or_none()
    if not t: raise HTTPException(404, "内训师不存在")
    hr_scope.ensure_dept_writable([t.department, payload.department])
    for k, v in payload.model_dump(exclude_unset=True).items():
        setattr(t, k, v)
    await session.flush()
    return success_response(data=TrainerResponse.model_validate(t).model_dump(mode="json"), message="更新成功")


@router.delete("/trainers/{trainer_id}", summary="删除内训师")
async def delete_trainer(
    trainer_id: UUID,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
):
    from app.modules.hr.models import HrTrainer
    t = (await session.execute(select(HrTrainer).where(HrTrainer.id == trainer_id, HrTrainer.is_deleted == False))).scalar_one_or_none()
    if not t:
        raise HTTPException(404, "内训师不存在")
    hr_scope.ensure_dept_writable([t.department])
    t.is_deleted = True
    await session.flush()
    await session.commit()
    return success_response(message="删除成功")


@router.delete("/trainers", summary="清空内训师台账")
async def clear_trainers(
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
):
    if not hr_scope.is_unrestricted:
        raise ForbiddenException("数据范围限制：仅全量数据权限可清空台账")
    await session.execute(text("DELETE FROM hr.trainers"))
    await session.commit()
    return success_response(message="清空成功")


# ─── DeptTrainingPersonnel Routes ───


@router.get("/dept-training-personnel", summary="部门培训人员表列表")
async def list_dept_training_personnel(
    department: str | None = Query(None, description="部门筛选"),
    keyword: str | None = Query(None, description="关键词搜索"),
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=200),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
):
    from app.modules.hr.models import DeptTrainingPersonnel

    if not hr_scope.is_unrestricted:
        if not hr_scope.scoped_departments:
            # 部门培训人员按部门归属，self_only 无对应数据
            raise ForbiddenException("数据范围限制：仅可访问本人相关数据")
        if len(hr_scope.scoped_departments) == 1:
            department = next(iter(hr_scope.scoped_departments))
        # 多部门：department 保持 None，在 query 层用 IN 处理
    query = select(DeptTrainingPersonnel).where(DeptTrainingPersonnel.is_deleted == False)
    count_q = select(func.count()).select_from(DeptTrainingPersonnel).where(DeptTrainingPersonnel.is_deleted == False)

    if department:
        query = query.where(
            or_(
                DeptTrainingPersonnel.department == department,
                DeptTrainingPersonnel.display_department == department,
            )
        )
        count_q = count_q.where(
            or_(
                DeptTrainingPersonnel.department == department,
                DeptTrainingPersonnel.display_department == department,
            )
        )
    elif not hr_scope.is_unrestricted and hr_scope.scoped_departments:
        query = query.where(
            or_(
                DeptTrainingPersonnel.department.in_(hr_scope.scoped_departments),
                DeptTrainingPersonnel.display_department.in_(hr_scope.scoped_departments),
            )
        )
        count_q = count_q.where(
            or_(
                DeptTrainingPersonnel.department.in_(hr_scope.scoped_departments),
                DeptTrainingPersonnel.display_department.in_(hr_scope.scoped_departments),
            )
        )
    if keyword:
        query = query.where(
            or_(
                DeptTrainingPersonnel.display_department.ilike(f"%{keyword}%"),
                DeptTrainingPersonnel.training_admin.ilike(f"%{keyword}%"),
                DeptTrainingPersonnel.department_head.ilike(f"%{keyword}%"),
                DeptTrainingPersonnel.safety_officer.ilike(f"%{keyword}%"),
                DeptTrainingPersonnel.level1_trainer.ilike(f"%{keyword}%"),
            )
        )
        count_q = count_q.where(
            or_(
                DeptTrainingPersonnel.display_department.ilike(f"%{keyword}%"),
                DeptTrainingPersonnel.training_admin.ilike(f"%{keyword}%"),
                DeptTrainingPersonnel.department_head.ilike(f"%{keyword}%"),
                DeptTrainingPersonnel.safety_officer.ilike(f"%{keyword}%"),
                DeptTrainingPersonnel.level1_trainer.ilike(f"%{keyword}%"),
            )
        )

    total = (await session.execute(count_q)).scalar() or 0
    rows = (
        await session.execute(
            # 部门按培训系统的部门顺序排（同一部门内按品种）
            query.order_by(
                training_department_order_sql(DeptTrainingPersonnel.display_department),
                DeptTrainingPersonnel.variety,
            )
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
    ).scalars().all()

    return paginated_response(
        data=[DeptTrainingPersonnelResponse.model_validate(r).model_dump(mode="json") for r in rows],
        page=page,
        page_size=page_size,
        total=total,
    )


@router.get("/dept-training-personnel/name-options", summary="部门培训人员弹窗的人员选项（本体现部门的在职名单人员）")
async def get_dept_personnel_name_options(
    display_department: str = Query(..., description="体现部门"),
    session: AsyncSession = Depends(get_db),
):
    """弹窗里四个人员字段（培训管理员/部门负责人/安全员/一级培训师）的下拉选项。

    选项 = 培训人员名单上该「体现部门」的在职人员（姓名去重）：角色人选以本部门
    的人为主；数据范围只管培训管理员能改哪些行、不管能选成谁（与名单 edit-options
    同一口径），因此这里不按数据范围过滤。名单外的人（跨部门安全员等）前端保留
    手输。只出姓名：表里存的就是逗号分隔的姓名串，通知按姓名找人。
    """
    from app.modules.hr.models import TrainingRosterProfile

    rows = (await session.execute(
        select(TrainingRosterProfile.name)
        .where(
            TrainingRosterProfile.is_deleted == False,  # noqa: E712
            TrainingRosterProfile.status != "离职",
            TrainingRosterProfile.department == display_department,
        )
        .distinct()
        .order_by(TrainingRosterProfile.name)
    )).scalars().all()
    return success_response(data={"names": list(rows)})


class DeptTrainingPersonnelCreateBody(BaseModel):
    display_department: str
    variety: str | None = None
    department: str
    training_admin: str | None = None
    department_head: str | None = None
    safety_officer: str | None = None
    level1_trainer: str | None = None


@router.post("/dept-training-personnel", summary="新增部门培训人员")
async def create_dept_training_personnel(
    payload: DeptTrainingPersonnelCreateBody,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
):
    from app.modules.hr.models import DeptTrainingPersonnel

    hr_scope.ensure_dept_writable([payload.department, payload.display_department])
    t = DeptTrainingPersonnel(**payload.model_dump())
    session.add(t)
    await session.flush()
    return success_response(
        data=DeptTrainingPersonnelResponse.model_validate(t).model_dump(mode="json"),
        message="创建成功",
        status_code=201,
    )


@router.put("/dept-training-personnel/{item_id}", summary="更新部门培训人员")
async def update_dept_training_personnel(
    item_id: UUID,
    payload: DeptTrainingPersonnelCreateBody,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
):
    from app.modules.hr.models import DeptTrainingPersonnel

    t = (
        await session.execute(
            select(DeptTrainingPersonnel).where(
                DeptTrainingPersonnel.id == item_id,
                DeptTrainingPersonnel.is_deleted == False,
            )
        )
    ).scalar_one_or_none()
    if not t:
        raise HTTPException(404, "记录不存在")
    hr_scope.ensure_dept_writable([t.department, t.display_department, payload.department, payload.display_department])
    for k, v in payload.model_dump(exclude_unset=True).items():
        setattr(t, k, v)
    await session.flush()
    # UPDATE 不会回填 onupdate 的 updated_at，异步下直接序列化会触发 MissingGreenlet，必须重新查一次
    t = (
        await session.execute(
            select(DeptTrainingPersonnel)
            .where(DeptTrainingPersonnel.id == item_id)
            .execution_options(populate_existing=True)
        )
    ).scalar_one()
    return success_response(
        data=DeptTrainingPersonnelResponse.model_validate(t).model_dump(mode="json"),
        message="更新成功",
    )


@router.delete("/dept-training-personnel/{item_id}", summary="删除部门培训人员")
async def delete_dept_training_personnel(
    item_id: UUID,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
):
    from app.modules.hr.models import DeptTrainingPersonnel

    t = (
        await session.execute(
            select(DeptTrainingPersonnel).where(
                DeptTrainingPersonnel.id == item_id,
                DeptTrainingPersonnel.is_deleted == False,
            )
        )
    ).scalar_one_or_none()
    if not t:
        raise HTTPException(404, "记录不存在")
    hr_scope.ensure_dept_writable([t.department, t.display_department])
    t.is_deleted = True
    await session.flush()
    return success_response(message="删除成功")


def _map_dept_personnel_columns(header_row: tuple) -> dict[str, int] | None:
    """按表头文字识别部门培训人员表的列序，返回 {字段名: 列下标}。

    兼容两种列序：完整模板（含部门/培训管理员）与三角色简表
    （序号/体现部门/品种/安全员/部门负责人/一级培训师，部门缺省取体现部门）。
    「部门」「负责人」只做整词匹配，避免吃掉「体现部门」「部门负责人」；
    识别不出体现部门列则返回 None，由调用方走旧版位置式解析兜底。
    """
    field_by_header = {
        "体现部门": "display_department",
        "品种": "variety",
        "部门": "department",
        "培训管理员": "training_admin",
        "安全员": "safety_officer",
        "部门负责人": "department_head",
        "负责人": "department_head",
        "一级培训师": "level1_trainer",
        "培训师": "level1_trainer",
    }
    by_field: dict[str, int] = {}
    for idx, cell in enumerate(header_row or ()):
        text_value = str(cell).strip() if cell is not None else ""
        field = field_by_header.get(text_value)
        if field:
            by_field.setdefault(field, idx)
    if "display_department" in by_field:
        return by_field
    return None


@router.post("/dept-training-personnel/upload", summary="上传部门培训人员表")
async def upload_dept_training_personnel(
    file: UploadFile,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
):
    """上传 Excel 部门培训人员表，按体现部门+品种去重 upsert。受限用户仅可导入本部门数据。"""
    if not file.filename or not file.filename.endswith(".xlsx"):
        raise HTTPException(400, "仅支持 .xlsx 格式；旧版 .xls 请用 Excel 另存为 .xlsx 后上传")

    try:
        content = await file.read()
        from app.modules.hr.xlsx_utils import read_first_sheet_rows

        all_rows = read_first_sheet_rows(content)
        if not all_rows:
            raise HTTPException(400, "上传文件没有数据行")

        colmap = _map_dept_personnel_columns(all_rows[0])
        rows = all_rows[1:]  # 首行是表头（可识别与否都跳过）
        if colmap is None:
            # 旧版位置式格式兜底：表头不可识别，row[1..6]=体现部门/品种/部门/培训管理员/负责人/一级培训师
            colmap = {"display_department": 1, "variety": 2, "department": 3,
                      "training_admin": 4, "department_head": 5, "level1_trainer": 6}

        created = 0
        updated = 0
        skipped = 0

        def _cell(row: tuple, idx: int | None) -> str | None:
            if idx is None or len(row) <= idx or row[idx] is None:
                return None
            value = str(row[idx]).strip()
            return value or None

        for row in rows:
            display_dept = _cell(row, colmap.get("display_department"))
            if not display_dept:
                continue
            variety = _cell(row, colmap.get("variety"))
            department = _cell(row, colmap.get("department")) or display_dept
            # 本部门数据范围：非本部门行跳过
            if not hr_scope.is_unrestricted:
                try:
                    hr_scope.ensure_dept_writable([display_dept, department])
                except Exception:
                    skipped += 1
                    continue
            training_admin = _cell(row, colmap.get("training_admin"))
            department_head = _cell(row, colmap.get("department_head"))
            safety_officer = _cell(row, colmap.get("safety_officer"))
            level1_trainer = _cell(row, colmap.get("level1_trainer"))

            from app.modules.hr.models import DeptTrainingPersonnel

            # 按体现部门+品种去重查找
            existing_q = select(DeptTrainingPersonnel).where(
                DeptTrainingPersonnel.is_deleted == False,
                DeptTrainingPersonnel.display_department == display_dept,
            )
            if variety:
                existing_q = existing_q.where(DeptTrainingPersonnel.variety == variety)
            else:
                existing_q = existing_q.where(DeptTrainingPersonnel.variety.is_(None))

            existing = (await session.execute(existing_q)).scalar_one_or_none()

            if existing:
                existing.department = department
                existing.training_admin = training_admin
                existing.department_head = department_head
                existing.safety_officer = safety_officer
                existing.level1_trainer = level1_trainer
                updated += 1
            else:
                t = DeptTrainingPersonnel(
                    display_department=display_dept,
                    variety=variety,
                    department=department,
                    training_admin=training_admin,
                    department_head=department_head,
                    safety_officer=safety_officer,
                    level1_trainer=level1_trainer,
                )
                session.add(t)
                created += 1

        await session.flush()
    except Exception as e:
        raise HTTPException(400, f"导入失败: {str(e)}")

    msg = f"新增 {created}，更新 {updated}"
    if skipped:
        msg += f"，跳过 {skipped}（非本部门）"
    return success_response(
        data={"created": created, "updated": updated, "skipped": skipped},
        message=msg,
    )


# ─── SOP Catalog Routes ───

@router.delete("/sop-catalog/{item_id}", summary="删除SOP目录条目")
async def delete_sop_catalog_item(
    item_id: UUID,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
):
    from app.modules.hr.models import SopCatalog
    item = (await session.execute(
        select(SopCatalog).where(SopCatalog.id == item_id, SopCatalog.is_deleted == False)
    )).scalar_one_or_none()
    if not item:
        raise HTTPException(404, "SOP条目不存在")
    # 数据范围：删除会连带软删同部门岗位培训行，先校验条目部门在授权范围内
    hr_scope.ensure_dept_writable([item.department])
    # 软删除目录条目；仅软删除与该条目直接关联的岗位培训行（按 SOP 编号/文件名匹配），
    # 不动手工维护的同岗位其他培训内容
    from app.modules.hr.models import PositionTraining
    linked: list = []
    if item.sop_number or item.file_name:
        # 两个标识都为空时不联动删除：按部门（+岗位）退化匹配会把
        # 该部门下全部手工维护的岗位培训行误删
        pt_conds = [PositionTraining.department == item.department]
        if item.position_name:
            pt_conds.append(PositionTraining.position_name == item.position_name)
        if item.sop_number:
            pt_conds.append(PositionTraining.sop_number == item.sop_number)
        else:
            pt_conds.append(PositionTraining.file_name == item.file_name)
        linked = (await session.execute(
            select(PositionTraining).where(
                *pt_conds, PositionTraining.is_deleted == False  # noqa: E712
            )
        )).scalars().all()
    for pt in linked:
        pt.is_deleted = True
    item.is_deleted = True
    await session.flush()
    return success_response(message="删除成功")


@router.post("/sop-catalog/upload", summary="上传SOP目录")
async def upload_sop_catalog(
    file: UploadFile,
    service: EmployeeService = Depends(get_employee_service),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
):
    """上传 SOP 目录（Excel .xlsx 或 GMP 文件目录 Word .docx），按 SOP编号 自动新增或更新。"""
    if not file.filename or not file.filename.endswith((".xlsx", ".docx")):
        raise HTTPException(400, "仅支持 .xlsx / .docx 格式；旧版 .doc / .xls 请先用 Office 另存为新格式再上传")
    allowed = None if hr_scope.is_unrestricted else hr_scope.scoped_departments
    if not hr_scope.is_unrestricted and not allowed:
        raise ForbiddenException("数据范围限制：仅可操作本人相关数据")
    try:
        content = await file.read()
        result = await service.upload_sop_catalog(content, allowed_departments=allowed, filename=file.filename)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return success_response(data=result, message=f"新增 {result['created']}，更新 {result['updated']}")


@router.get("/sop-catalog", summary="SOP目录列表", response_model=SopCatalogListResponse)
async def list_sop_catalog(
    department: str | None = Query(None),
    category: str | None = Query(None),
    keyword: str | None = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=200),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
):
    from app.core.response import paginated_response
    from app.modules.hr.models import SopCatalog

    query = select(SopCatalog).where(SopCatalog.is_deleted == False)
    count_q = select(func.count()).select_from(SopCatalog).where(SopCatalog.is_deleted == False)
    # 数据范围：范围受限的培训管理员只看到授权部门的目录（与删除/上传同口径）
    if not hr_scope.is_unrestricted:
        if not hr_scope.scoped_departments:
            return paginated_response(data=[], page=page, page_size=page_size, total=0)
        if department and department not in hr_scope.scoped_departments:
            raise ForbiddenException("数据范围限制：仅可查看授权部门")
        query = query.where(SopCatalog.department.in_(hr_scope.scoped_departments))
        count_q = count_q.where(SopCatalog.department.in_(hr_scope.scoped_departments))
    if department:
        query = query.where(SopCatalog.department == department)
        count_q = count_q.where(SopCatalog.department == department)
    if category:
        query = query.where(SopCatalog.category == category)
        count_q = count_q.where(SopCatalog.category == category)
    if keyword:
        query = query.where(SopCatalog.file_name.ilike(f"%{keyword}%"))
        count_q = count_q.where(SopCatalog.file_name.ilike(f"%{keyword}%"))

    total = (await session.execute(count_q)).scalar() or 0
    # 排序必须落到唯一键上：类别、文件名称两列大量并列，只按它们排序时分页结果不稳定——
    # 并列行每次查询先后不同，OFFSET 翻页会漏行、重行（本地库 3011 条实测只翻出 2919 条不重复）
    rows = (await session.execute(
        query.order_by(
            SopCatalog.category, SopCatalog.file_name,
            SopCatalog.department, SopCatalog.position_name, SopCatalog.id,
        ).offset((page - 1) * page_size).limit(page_size)
    )).scalars().all()

    return paginated_response(
        data=[SopCatalogResponse.model_validate(r).model_dump(mode="json") for r in rows],
        page=page, page_size=page_size, total=total,
    )


@router.get("/sop-catalog/departments", summary="SOP目录部门列表")
async def list_sop_catalog_departments(
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
):
    """返回 SOP 目录中所有不重复的部门名称（范围受限用户只返回授权部门）。"""
    from app.modules.hr.models import SopCatalog

    stmt = (
        select(SopCatalog.department)
        .where(SopCatalog.is_deleted == False, SopCatalog.department.isnot(None))
        .distinct()
        .order_by(SopCatalog.department)
    )
    if not hr_scope.is_unrestricted:
        if not hr_scope.scoped_departments:
            return success_response(data=[])
        stmt = stmt.where(SopCatalog.department.in_(hr_scope.scoped_departments))
    result = await session.execute(stmt)
    # 顺序用培训系统的部门顺序；不在顺序表里的部门保持名称序排在后面
    return success_response(data=sort_training_departments(row[0] for row in result.all()))


@router.get("/sop-catalog/categories", summary="SOP目录分类列表")
async def list_sop_catalog_categories(
    department: str | None = Query(None, description="按部门筛选"),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
):
    """返回 SOP 目录中所有不重复的分类名称，可按部门筛选（范围受限用户只返回授权部门）。"""
    from app.modules.hr.models import SopCatalog

    stmt = (
        select(SopCatalog.category)
        .where(SopCatalog.is_deleted == False, SopCatalog.category.isnot(None))
        .distinct()
        .order_by(SopCatalog.category)
    )
    if not hr_scope.is_unrestricted:
        if not hr_scope.scoped_departments:
            return success_response(data=[])
        if department and department not in hr_scope.scoped_departments:
            raise ForbiddenException("数据范围限制：仅可查看授权部门")
        stmt = stmt.where(SopCatalog.department.in_(hr_scope.scoped_departments))
    if department:
        stmt = stmt.where(SopCatalog.department == department)
    result = await session.execute(stmt)
    categories = [row[0] for row in result.all()]
    return success_response(data=categories)


@router.get("/notification-logs", summary="邮件通知记录（offer / 离职证明发送日志）")
async def list_notification_logs(
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
):
    """通知记录页：email_logs 里 offer 与离职证明的发送结果（含失败原因）。"""
    from app.core.response import paginated_response
    from app.modules.hr.repository import EmailLogRepository

    total, rows = await EmailLogRepository.list_logs(session, page, page_size, hr_scope)
    return paginated_response(
        data=[{
            "id": str(r.id),
            "created_at": r.created_at.isoformat() if r.created_at else None,
            "employee_name": r.employee_name,
            "recipient": r.recipient,
            "email_type": r.email_type,
            "subject": r.subject,
            "status": r.status,
            "error_message": r.error_message,
        } for r in rows],
        page=page, page_size=page_size, total=total,
    )


@router.delete("/notification-logs/{log_id}", summary="删除一条邮件通知记录")
async def delete_notification_log(
    log_id: UUID,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(require_hr_access("hr:settings:manage")),
) -> JSONResponse:
    """通知记录页行内删除：软删除，列表不再显示（与数据管理同口径，需系统设置管理权限）。"""
    from app.modules.hr.repository import EmailLogRepository

    deleted = await EmailLogRepository.soft_delete(session, [log_id], hr_scope)
    if not deleted:
        raise HTTPException(404, "通知记录不存在或已删除")
    await record_audit_log(
        session, action="hr.notification_log.delete", user=hr_scope.user,
        resource_type="hr_notification_log", resource_id=log_id,
        old_value=deleted[0],
    )
    return success_response(message="已删除")


@router.post("/notification-logs/batch-delete", summary="批量删除邮件通知记录")
async def batch_delete_notification_logs(
    payload: NotificationLogBatchDelete,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(require_hr_access("hr:settings:manage")),
) -> JSONResponse:
    """通知记录页勾选删除：已删 / 不在数据范围内的 id 跳过，返回实际删除条数。"""
    from app.modules.hr.repository import EmailLogRepository

    deleted = await EmailLogRepository.soft_delete(session, payload.ids, hr_scope)
    if deleted:
        await record_audit_log(
            session, action="hr.notification_log.delete", user=hr_scope.user,
            resource_type="hr_notification_log", old_value={"records": deleted},
        )
    return success_response(
        data={"deleted": len(deleted)},
        message=f"已删除 {len(deleted)} 条通知记录" if deleted else "所选记录已被删除，无需重复操作",
    )


@router.post("/training-evaluations/upsert", summary="同步评估补录的记录（培训内容+部门+应到人数）")
async def upsert_training_evaluation(
    training_content: str = Form(...),
    department: str = Form(...),
    expected_count: int = Form(0),
    training_method: str = Form(""),
    trainer_name: str = Form(""),
    assessment_method: str = Form(""),
    session: AsyncSession = Depends(get_db),
):
    """从培训通知面板同步：按培训内容+部门 upsert。"""
    existing = (await session.execute(
        text("SELECT id FROM hr.training_evaluations WHERE training_content = :c AND department = :d AND is_deleted = false"),
        {"c": training_content, "d": department}
    )).fetchone()
    if existing:
        await session.execute(
            text("UPDATE hr.training_evaluations SET expected_count = :n, training_method = :tm, trainer_name = :tn, assessment_method = :am, updated_at = now() WHERE id = :id"),
            {"n": expected_count, "id": existing[0], "tm": training_method, "tn": trainer_name, "am": assessment_method}
        )
        msg = "updated"
    else:
        await session.execute(
            text("INSERT INTO hr.training_evaluations (id, training_content, department, expected_count, training_method, trainer_name, assessment_method) VALUES (gen_random_uuid(), :c, :d, :n, :tm, :tn, :am)"),
            {"c": training_content, "d": department, "n": expected_count, "tm": training_method, "tn": trainer_name, "am": assessment_method}
        )
        msg = "created"
    await session.commit()
    return success_response(data={"status": msg}, message="同步成功")



# ─── Exam Papers Routes ───

class SaveExamPaperRequest(BaseModel):
    subject: str
    department: str | None = None
    training_date: str | None = None
    training_method: str | None = None
    questions: dict | None = None
    full_score: int = 100
    pass_line: int = 80
    choice_count: int = 0
    true_false_count: int = 0
    multi_choice_count: int = 0
    fill_blank_count: int = 0


@router.post("/exam-papers", summary="保存试卷")
async def save_exam_paper(
    payload: SaveExamPaperRequest,
    session: AsyncSession = Depends(get_db),
):
    """保存 AI 生成或手工组卷的笔试试卷，供后续复用下载。"""
    from app.modules.hr.models import ExamPaper
    paper = ExamPaper(
        subject=payload.subject,
        department=payload.department,
        training_date=date.fromisoformat(payload.training_date) if payload.training_date else None,
        training_method=payload.training_method,
        questions=payload.questions,
        full_score=payload.full_score,
        pass_line=payload.pass_line,
        choice_count=payload.choice_count,
        true_false_count=payload.true_false_count,
        multi_choice_count=payload.multi_choice_count,
        fill_blank_count=payload.fill_blank_count,
    )
    session.add(paper)
    await session.commit()
    return success_response(data={"id": str(paper.id)}, message="试卷已保存", status_code=201)


@router.get("/exam-papers", summary="试卷列表")
async def list_exam_papers(
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=200),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
):
    """列出已保存的笔试试卷。"""
    from app.modules.hr.models import ExamPaper
    q = select(ExamPaper).where(ExamPaper.is_deleted == False).order_by(ExamPaper.created_at.desc())
    total_q = select(func.count()).select_from(ExamPaper).where(ExamPaper.is_deleted == False)
    if not hr_scope.is_unrestricted:
        # 数据范围受限角色看授权部门 + 「厂级」的试卷（同年度计划口径）；
        # 无部门归属的试卷（AI 出题页保存，表单里没有部门）视为公共卷，所有人可见。
        # NULL 必须显式列出——SQL 里 NULL IN (...) 不命中，漏掉它 AI 出题页存的
        # 试卷在受限账号的「资料下载」里永远找不到（2026-12-10）。
        visible_depts = set(hr_scope.scoped_departments) | {"厂级"}
        visible = or_(ExamPaper.department.is_(None), ExamPaper.department.in_(visible_depts))
        q = q.where(visible)
        total_q = total_q.where(visible)
    total = (await session.execute(total_q)).scalar() or 0
    papers = (await session.execute(q.offset((page - 1) * page_size).limit(page_size))).scalars().all()
    data = [{
        "id": str(p.id),
        "subject": p.subject,
        "department": p.department,
        "training_date": str(p.training_date) if p.training_date else None,
        "training_method": p.training_method,
        "full_score": p.full_score,
        "pass_line": p.pass_line,
        "choice_count": p.choice_count,
        "true_false_count": p.true_false_count,
        "multi_choice_count": p.multi_choice_count,
        "fill_blank_count": p.fill_blank_count,
        "source": p.source,
        "created_at": str(p.created_at) if p.created_at else None,
    } for p in papers]
    return paginated_response(data=data, page=page, page_size=page_size, total=total)


@router.get("/exam-papers/{paper_id}/download", summary="下载试卷")
async def download_exam_paper(
    paper_id: UUID,
    session: AsyncSession = Depends(get_db),
):
    """根据已保存试卷的题目快照重新生成 Word 文档下载。"""
    from app.modules.hr.exam_paper_generator import generate_exam_paper
    from app.modules.hr.models import ExamPaper

    q = select(ExamPaper).where(ExamPaper.id == paper_id, ExamPaper.is_deleted == False)
    r = await session.execute(q)
    paper = r.scalar_one_or_none()
    if not paper:
        raise HTTPException(404, "试卷不存在")

    buffer = await render_training_document(
        session, "exam_paper",
        lambda tb: generate_exam_paper(paper, template_bytes=tb),
    )
    filename = f"笔试试卷_{paper.subject}.docx"
    return StreamingResponse(
        iter([buffer.read()]),
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={"Content-Disposition": f"attachment; filename*=utf-8''{quote(filename)}"},
    )


# ─── TransferRecord Routes ───

@router.get("/transfers", summary="员工异动记录列表")
async def list_transfers(
    employee_id: UUID = Query(...),
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=200),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
):
    """查询某员工的异动记录（分页）。"""
    from sqlalchemy import func

    from app.modules.hr.models import Employee, TransferRecord
    if not hr_scope.is_unrestricted:
        emp = (await session.execute(
            select(Employee).where(Employee.id == employee_id, Employee.is_deleted == False)
        )).scalar_one_or_none()
        if not emp:
            raise HTTPException(404, "员工不存在")
        hr_scope.ensure_can_access_employee(emp)
    base = select(TransferRecord).where(
        TransferRecord.employee_id == employee_id, TransferRecord.is_deleted == False
    )
    total = (await session.execute(select(func.count()).select_from(base.subquery()))).scalar() or 0
    r = await session.execute(
        base.order_by(TransferRecord.effective_date.desc()).offset((page - 1) * page_size).limit(page_size)
    )
    records = r.scalars().all()
    return paginated_response(
        data=[{
            "id": str(t.id), "transfer_type": t.transfer_type,
            "from_department": t.from_department, "to_department": t.to_department,
            "from_position": t.from_position, "to_position": t.to_position,
            "effective_date": str(t.effective_date) if t.effective_date else None,
            "reason": t.reason, "created_at": str(t.created_at),
        } for t in records],
        page=page, page_size=page_size, total=total,
    )


# ─── Employee Tags ───


@router.get("/employee-tags", summary="员工标签列表")
async def list_employee_tags(
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
):
    from app.modules.hr.models import EmployeeTag
    creator = hr_scope.user.name or hr_scope.user.employee_no or ""
    result = await session.execute(
        select(EmployeeTag.tag_name, func.count().label('cnt'))
        .where(EmployeeTag.is_deleted == False, EmployeeTag.created_by == creator)
        .group_by(EmployeeTag.tag_name)
        .order_by(EmployeeTag.tag_name)
    )
    tags = [{"tag_name": row[0], "count": row[1]} for row in result.fetchall()]
    return success_response(data=tags)


@router.post("/employee-tags", summary="操作员工标签")
async def save_employee_tag(
    payload: dict,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
):
    from app.modules.hr.models import EmployeeTag
    creator = hr_scope.user.name or hr_scope.user.employee_no or ""
    emp_no = payload.get("employee_number", "")
    tag_name = payload.get("tag_name", "")
    action = payload.get("action", "add")
    if not emp_no or not tag_name:
        raise HTTPException(400, "员工工号和标签名不能为空")
    await _ensure_ledger_employee_in_scope(session, hr_scope, emp_no)
    if action == "remove":
        # 删除该工号+标签的全部行（不限创建人）：二级表生成材料自动打上的标签
        # 在员工档案中必须能被移除，否则删了又出现
        await session.execute(
            text("UPDATE hr.employee_tags SET is_deleted = true WHERE employee_number = :en AND tag_name = :tn AND is_deleted = false"),
            {"en": emp_no, "tn": tag_name},
        )
    else:
        # ON CONFLICT DO NOTHING：与活跃行部分唯一索引配合，并发打标不再 500
        # （部分索引推断必须显式给出 index_where）
        from sqlalchemy.dialects.postgresql import insert as pg_insert
        await session.execute(
            pg_insert(EmployeeTag)
            .values(employee_number=emp_no, tag_name=tag_name, created_by=creator)
            .on_conflict_do_nothing(
                index_elements=["employee_number", "tag_name"],
                index_where=text("is_deleted = false"),
            ),
        )
    await session.commit()
    return success_response(message="操作成功")


@router.get("/employee-tags/by-employee", summary="查询员工标签")
async def get_employee_tags(
    employee_number: str = Query(...),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
):
    from app.modules.hr.models import Employee as EmpModel
    emp = (await session.execute(
        select(EmpModel).where(
            EmpModel.employee_number == employee_number,
            EmpModel.is_deleted == False,  # noqa: E712
        )
    )).scalars().first()
    if emp:
        hr_scope.ensure_can_access_employee(emp)
    else:
        await _ensure_ledger_employee_in_scope(session, hr_scope, employee_number)
    result = await session.execute(
        text("SELECT tag_name, created_by FROM hr.employee_tags WHERE employee_number = :en AND is_deleted = false"),
        {"en": employee_number},
    )
    tags = [{"tag_name": row[0], "created_by": row[1]} for row in result.fetchall()]
    return success_response(data=tags)


# ─── Employee Classifications（分类清单，下拉选项模式） ───


@router.get("/employee-classifications", summary="员工分类清单")
async def list_employee_classifications(
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
):
    """返回当前用户的分类清单（含每个分类下的人数）。"""
    from app.modules.hr.models import EmployeeClassification, EmployeeTag
    creator = hr_scope.user.name or hr_scope.user.employee_no or ""
    rows = (await session.execute(
        select(EmployeeClassification)
        .where(
            EmployeeClassification.is_deleted == False,  # noqa: E712
            EmployeeClassification.created_by == creator,
        )
        .order_by(EmployeeClassification.created_at)
    )).scalars().all()
    counts = dict((await session.execute(
        select(EmployeeTag.tag_name, func.count())
        .where(EmployeeTag.is_deleted == False, EmployeeTag.created_by == creator)
        .group_by(EmployeeTag.tag_name)
    )).all())
    return success_response(data=[
        {"id": str(c.id), "name": c.name, "count": counts.get(c.name, 0)}
        for c in rows
    ])


@router.post("/employee-classifications", summary="新增分类")
async def create_employee_classification(
    payload: dict,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
):
    from app.modules.hr.models import EmployeeClassification
    creator = hr_scope.user.name or hr_scope.user.employee_no or ""
    name = str(payload.get("name", "")).strip()
    if not name:
        raise HTTPException(400, "分类名称不能为空")
    exist = (await session.execute(
        select(EmployeeClassification).where(
            EmployeeClassification.is_deleted == False,  # noqa: E712
            EmployeeClassification.created_by == creator,
            EmployeeClassification.name == name,
        )
    )).scalar_one_or_none()
    if exist:
        raise HTTPException(400, "该分类已存在")
    c = EmployeeClassification(name=name, created_by=creator)
    session.add(c)
    await session.commit()
    return success_response(data={"id": str(c.id), "name": c.name}, message="已新增", status_code=201)


@router.put("/employee-classifications/{class_id}", summary="修改分类名称")
async def rename_employee_classification(
    class_id: UUID,
    payload: dict,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
):
    """分类改名。标签只按名称关联（无外键），同名标签须一并改，否则成员全部失联。"""
    from app.modules.hr.models import EmployeeClassification
    creator = hr_scope.user.name or hr_scope.user.employee_no or ""
    c = (await session.execute(
        select(EmployeeClassification).where(
            EmployeeClassification.id == class_id,
            EmployeeClassification.is_deleted == False,  # noqa: E712
            EmployeeClassification.created_by == creator,
        )
    )).scalar_one_or_none()
    if not c:
        raise HTTPException(404, "分类不存在")
    new_name = str(payload.get("name", "")).strip()
    if not new_name:
        raise HTTPException(400, "分类名称不能为空")
    if len(new_name) > 64:
        raise HTTPException(400, "分类名称不能超过 64 个字符")
    if new_name == c.name:
        return success_response(data={"id": str(c.id), "name": c.name})
    exist = (await session.execute(
        select(EmployeeClassification).where(
            EmployeeClassification.is_deleted == False,  # noqa: E712
            EmployeeClassification.created_by == creator,
            EmployeeClassification.name == new_name,
        )
    )).scalar_one_or_none()
    if exist:
        raise HTTPException(400, "该分类已存在")
    params = {"old": c.name, "new": new_name, "cb": creator}
    # 同一人已另有新名标签：先软删那一行，否则改名会撞「活跃行唯一」部分索引
    await session.execute(
        text("""
            UPDATE hr.employee_tags b SET is_deleted = true
            FROM hr.employee_tags a
            WHERE a.tag_name = :old AND a.created_by = :cb AND a.is_deleted = false
              AND b.employee_number = a.employee_number
              AND b.tag_name = :new AND b.is_deleted = false
        """),
        params,
    )
    await session.execute(
        text("""
            UPDATE hr.employee_tags SET tag_name = :new
            WHERE tag_name = :old AND created_by = :cb AND is_deleted = false
        """),
        params,
    )
    c.name = new_name
    await session.commit()
    return success_response(data={"id": str(c.id), "name": new_name}, message="已保存")


@router.get("/employee-classifications/{class_id}/members", summary="分类下的人员")
async def list_classification_members(
    class_id: UUID,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
):
    """查看某分类下收纳的具体人员。"""
    from app.modules.hr.models import EmployeeClassification
    creator = hr_scope.user.name or hr_scope.user.employee_no or ""
    c = (await session.execute(
        select(EmployeeClassification).where(
            EmployeeClassification.id == class_id,
            EmployeeClassification.is_deleted == False,  # noqa: E712
            EmployeeClassification.created_by == creator,
        )
    )).scalar_one_or_none()
    if not c:
        raise HTTPException(404, "分类不存在")
    rows = (await session.execute(
        text("""
            SELECT p.name, p.employee_number, p.department, p.position
            FROM hr.employee_tags t
            JOIN hr.training_roster_profiles p
              ON p.employee_number = t.employee_number AND p.is_deleted = false
            WHERE t.tag_name = :tn AND t.created_by = :cb AND t.is_deleted = false
            ORDER BY p.department, p.employee_number
        """),
        {"tn": c.name, "cb": creator},
    )).fetchall()
    return success_response(data=[
        {"name": r[0], "employee_number": r[1], "department": r[2], "position": r[3]}
        for r in rows
    ])


@router.post("/employee-classifications/{class_id}/remove-members", summary="批量移除分类人员")
async def remove_classification_members(
    class_id: UUID,
    payload: dict,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
):
    """把选中的人员从该分类中移除（仅解除分类，不影响员工档案）。"""
    from app.modules.hr.models import EmployeeClassification
    creator = hr_scope.user.name or hr_scope.user.employee_no or ""
    c = (await session.execute(
        select(EmployeeClassification).where(
            EmployeeClassification.id == class_id,
            EmployeeClassification.is_deleted == False,  # noqa: E712
            EmployeeClassification.created_by == creator,
        )
    )).scalar_one_or_none()
    if not c:
        raise HTTPException(404, "分类不存在")
    emp_nos = [str(x).strip() for x in payload.get("employee_numbers", []) if str(x).strip()]
    if not emp_nos:
        raise HTTPException(400, "请选择要移除的人员")
    result = await session.execute(
        text("""
            UPDATE hr.employee_tags SET is_deleted = true
            WHERE tag_name = :tn AND created_by = :cb AND is_deleted = false
              AND employee_number = ANY(:nos)
        """),
        {"tn": c.name, "cb": creator, "nos": emp_nos},
    )
    await session.commit()
    return success_response(data={"removed": result.rowcount}, message=f"已移除 {result.rowcount} 人")


@router.delete("/employee-classifications/{class_id}", summary="删除分类")
async def delete_employee_classification(
    class_id: UUID,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
):
    """删除分类清单项，同时解除该分类下所有员工的标签。"""
    from app.modules.hr.models import EmployeeClassification
    creator = hr_scope.user.name or hr_scope.user.employee_no or ""
    c = (await session.execute(
        select(EmployeeClassification).where(
            EmployeeClassification.id == class_id,
            EmployeeClassification.is_deleted == False,  # noqa: E712
            EmployeeClassification.created_by == creator,
        )
    )).scalar_one_or_none()
    if not c:
        raise HTTPException(404, "分类不存在")
    c.is_deleted = True
    await session.execute(
        text("UPDATE hr.employee_tags SET is_deleted = true WHERE tag_name = :tn AND created_by = :cb AND is_deleted = false"),
        {"tn": c.name, "cb": creator},
    )
    await session.commit()
    return success_response(message="已删除")


@router.post("/transfers", summary="创建员工异动记录")
async def create_transfer(
    payload: TransferCreate,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
):
    """新增员工异动记录（受限用户仅可操作授权范围内员工）。"""
    from app.modules.hr.models import Employee as EmpModel
    from app.modules.hr.models import TransferRecord
    emp = (await session.execute(
        select(EmpModel).where(
            EmpModel.id == payload.employee_id,
            EmpModel.is_deleted == False,  # noqa: E712
        )
    )).scalar_one_or_none()
    if emp:
        hr_scope.ensure_can_access_employee(emp)
    t = TransferRecord(
        employee_id=payload.employee_id,
        transfer_type=payload.transfer_type,
        from_department=payload.from_department,
        to_department=payload.to_department,
        from_position=payload.from_position,
        to_position=payload.to_position,
        effective_date=payload.effective_date,
        reason=payload.reason,
    )
    session.add(t)
    await session.flush()
    return success_response(data={"id": str(t.id)}, message="异动记录创建成功", status_code=201)


# ─── 月度绩效考核 ───

@router.get("/performance-evaluations", summary="月度绩效考核列表")
async def list_performance_evaluations(
    month: str | None = Query(None, description="考核月份"),
    department: str | None = Query(None, description="部门"),
    status: str | None = Query(None, description="状态"),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
):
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
):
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
):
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
):
    """为授权范围内部门生成当月考核记录（已有则跳过）。"""
    if not hr_scope.is_unrestricted and not hr_scope.scoped_departments:
        raise ForbiddenException("数据范围限制：仅可访问本人相关数据")
    from app.modules.hr.models import HrDepartment as HrDept
    depts = (await session.execute(
        select(HrDept.name).where(HrDept.is_deleted == False)  # noqa: E712
    )).scalars().all()
    if not hr_scope.is_unrestricted:
        depts = [d for d in depts if d in hr_scope.scoped_departments]
    service = PerformanceEvaluationService(session)
    created = await service.auto_create_for_month(month, list(depts))
    return success_response(data={"created": len(created)}, message=f"已为 {len(created)} 个部门生成考核")


@router.get("/performance-evaluations/{evaluation_id}", summary="考核详情")
async def get_performance_evaluation(
    evaluation_id: UUID,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
):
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
):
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
):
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
):
    service = PerformanceEvaluationService(session)
    try:
        result = await service.submit_leader(evaluation_id, hr_scope.user.name or "")
        return success_response(data=result, message="领导评分已提交")
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except PermissionError as e:
        raise HTTPException(status_code=403, detail=str(e))


# ─── 考核项目配置 ───

@router.get("/performance-categories", summary="考核项目列表")
async def list_performance_categories(session: AsyncSession = Depends(get_db)):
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
):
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
):
    repo = PerformanceEvaluationRepository(session)
    cat = await repo.get_category_by_id(category_id)
    if not cat: raise HTTPException(status_code=404, detail="考核项目不存在")
    for field in ("name", "weight", "evaluator", "is_active", "sort_order"):
        v = getattr(payload, field, None)
        if v is not None: setattr(cat, field, v)
    await repo.update_category(cat)
    return success_response(data={"id": str(cat.id)}, message="已更新")


@router.delete("/performance-categories/{category_id}", summary="删除考核项目")
async def delete_performance_category(category_id: UUID, session: AsyncSession = Depends(get_db)):
    repo = PerformanceEvaluationRepository(session)
    await repo.delete_category(category_id)
    return success_response(message="已删除")


@router.get("/performance-categories/{category_id}/dept-weights", summary="获取部门权重列表")
async def get_dept_weights(category_id: UUID, session: AsyncSession = Depends(get_db)):
    repo = PerformanceEvaluationRepository(session)
    dws = await repo.get_dept_weights(category_id)
    return success_response(data=[{"department": d.department, "weight": d.weight} for d in dws])


@router.post("/performance-categories/{category_id}/dept-weights", summary="保存部门权重")
async def save_dept_weights(
    category_id: UUID,
    payload: dict = Body(...),
    session: AsyncSession = Depends(get_db),
):
    repo = PerformanceEvaluationRepository(session)
    for item in payload.get("weights", []):
        await repo.upsert_dept_weight(category_id, item["department"], item["weight"])
    return success_response(message="部门权重已保存")


# ─── 考核项目评分 ───

@router.get("/performance-evaluations/{evaluation_id}/category-scores", summary="获取考核项目评分")
async def get_category_scores(
    evaluation_id: UUID,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
):
    """评分矩阵数据：每行带 can_edit（当前用户是否为该项目负责人/管理权限）。"""
    from app.platform.permission.deps import get_user_permissions

    repo = PerformanceEvaluationRepository(session)
    # 获取考核所属部门
    from app.modules.hr.models import MonthlyPerformanceEvaluation
    ev = (await session.execute(
        select(MonthlyPerformanceEvaluation).where(MonthlyPerformanceEvaluation.id == evaluation_id)
    )).scalar_one_or_none()
    dept = ev.department if ev else ""
    perms = await get_user_permissions(str(hr_scope.user.id), session)
    is_manager = "hr:performance:manage" in perms
    scores = await repo.get_category_scores(evaluation_id)
    cats = await repo.list_categories()
    score_map = {s.category_id: s for s in scores}
    result = []
    for cat in cats:
        if not cat.is_active:
            continue
        # 部门权重优先，否则用项目默认权重
        dw = await repo.get_dept_weight(cat.id, dept)
        weight = dw.weight if dw else cat.weight
        s = score_map.get(cat.id)
        result.append({
            "id": str(s.id) if s else "",
            "evaluation_id": str(evaluation_id),
            "category_id": str(cat.id),
            "category_name": cat.name,
            "evaluator": cat.evaluator,
            "can_edit": is_manager or (bool(cat.evaluator) and cat.evaluator == hr_scope.user.name),
            "weight": weight,
            "score": s.score if s else None,
            "scored_by": s.scored_by if s else None,
            "scored_at": s.scored_at.isoformat() if s and s.scored_at else None,
        })
    return success_response(data=result)


async def _recalc_evaluation_total(session: AsyncSession, evaluation_id: UUID) -> None:
    """重算月度考核部门加权总分：Σ(权重×分数)/Σ(权重)，仅统计已评分项目。

    部门×项目子集不同（A 部门有环保项目、B 部门没有），权重即该部门该
    项目的 PerformanceDeptWeight；未评分的项目不参与计算。
    """
    from app.modules.hr.models import (
        MonthlyPerformanceEvaluation,
        PerformanceCategoryScore,
    )

    rows = (await session.execute(
        select(PerformanceCategoryScore).where(
            PerformanceCategoryScore.evaluation_id == evaluation_id,
            PerformanceCategoryScore.is_deleted == False,  # noqa: E712
            PerformanceCategoryScore.score.isnot(None),
        )
    )).scalars().all()
    total_weight = 0.0
    weighted_sum = 0.0
    for r in rows:
        w = float(r.weight or 0)
        if w <= 0:
            continue
        total_weight += w
        weighted_sum += w * float(r.score or 0)
    final = round(weighted_sum / total_weight, 2) if total_weight > 0 else None
    ev = (await session.execute(
        select(MonthlyPerformanceEvaluation).where(
            MonthlyPerformanceEvaluation.id == evaluation_id
        )
    )).scalar_one_or_none()
    if ev:
        ev.final_score = final
        await session.flush()


@router.post("/performance-evaluations/{evaluation_id}/category-scores", summary="批量提交考核项目评分")
async def save_category_scores(
    evaluation_id: UUID, payload: CategoryScoreBatchInput,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
):
    """仅项目负责人（或 hr:performance:manage 权限）可保存本项目评分。

    多人评分模型：每个考核项目有独立负责人，评分对象是部门；部门×项目
    子集由 PerformanceDeptWeight 决定（有的项目 A 部门有、B 部门没有）。
    权重一律以部门权重配置为准（忽略客户端传入值）。
    保存后自动重算该考核的部门加权总分 final_score。
    """
    from app.modules.hr.models import MonthlyPerformanceEvaluation, PerformanceCategory
    from app.platform.permission.deps import get_user_permissions

    repo = PerformanceEvaluationRepository(session)
    ev = (await session.execute(
        select(MonthlyPerformanceEvaluation).where(
            MonthlyPerformanceEvaluation.id == evaluation_id,
            MonthlyPerformanceEvaluation.is_deleted == False,  # noqa: E712
        )
    )).scalar_one_or_none()
    if not ev:
        raise HTTPException(404, "考核记录不存在")
    # 数据范围：受限用户仅可评授权部门的考核
    hr_scope.ensure_dept_writable([ev.department])

    perms = await get_user_permissions(str(hr_scope.user.id), session)
    is_manager = "hr:performance:manage" in perms
    category_ids = {s.category_id for s in payload.scores}
    categories = (await session.execute(
        select(PerformanceCategory).where(PerformanceCategory.id.in_(category_ids))
    )).scalars().all()
    cat_map = {c.id: c for c in categories}
    for s in payload.scores:
        cat = cat_map.get(s.category_id)
        if not cat:
            raise HTTPException(400, f"考核项目不存在: {s.category_id}")
        if not is_manager:
            if not cat.evaluator:
                raise HTTPException(403, f"「{cat.name}」未配置评分人，请联系管理员")
            if cat.evaluator != hr_scope.user.name:
                raise HTTPException(
                    403, f"「{cat.name}」由 {cat.evaluator} 负责评分，您无权提交"
                )
        # 权重以 PerformanceDeptWeight 配置为准，忽略客户端传入的 weight
        dw = await repo.get_dept_weight(s.category_id, ev.department)
        weight = dw.weight if dw else cat.weight
        await repo.upsert_category_score(
            evaluation_id, s.category_id, s.score, hr_scope.user.name, weight,
        )
    await _recalc_evaluation_total(session, evaluation_id)
    return success_response(message="评分已保存")


def _safe_sheet_name(name: str) -> str:
    """Excel 工作表名去非法字符并截断（≤31 字符）。"""
    import re as _re

    name = _re.sub(r"[\\/*?:\[\]]", "", name)[:31].strip()
    return name or "项目"


@router.get("/performance-reports", summary="绩效汇总报表（按项目一张表）")
async def export_performance_report(
    month: str = Query(..., description="考核月份 YYYY-MM"),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
):
    """汇总报表：一个工作簿，每个考核项目一个工作表（行=部门评分明细），
    另有「部门总分」总表。适配多人评分模型：部门×项目子集各不相同。
    数据范围受限用户只导出授权部门。"""
    from io import BytesIO

    from openpyxl import Workbook

    from app.modules.hr.models import (
        MonthlyPerformanceEvaluation,
        PerformanceCategory,
        PerformanceCategoryScore,
    )

    stmt = select(MonthlyPerformanceEvaluation).where(
        MonthlyPerformanceEvaluation.evaluation_month == month,
        MonthlyPerformanceEvaluation.is_deleted == False,  # noqa: E712
    )
    # 考核主表没有员工字段（actual_department/employee_number），
    # 不能用 apply_list_scope（会 AttributeError）；按部门手动收敛
    if not hr_scope.is_unrestricted:
        if hr_scope.data_scope == "self_only":
            raise ForbiddenException("数据范围限制：仅可访问本人相关数据")
        if not hr_scope.scoped_departments:
            raise ForbiddenException("数据范围限制：无法确定您的授权部门，请联系管理员")
        stmt = stmt.where(
            MonthlyPerformanceEvaluation.department.in_(hr_scope.scoped_departments)
        )
    evs = (await session.execute(stmt)).scalars().all()
    if not evs:
        raise HTTPException(404, f"{month} 无考核数据")
    ev_by_id = {e.id: e for e in evs}
    scores = (await session.execute(
        select(PerformanceCategoryScore).where(
            PerformanceCategoryScore.evaluation_id.in_(ev_by_id.keys()),
            PerformanceCategoryScore.is_deleted == False,  # noqa: E712
        )
    )).scalars().all()
    cats = (await session.execute(
        select(PerformanceCategory).where(
            PerformanceCategory.is_deleted == False  # noqa: E712
        )
    )).scalars().all()

    wb = Workbook()
    ws_total = wb.active
    ws_total.title = "部门总分"
    ws_total.append(["部门", "部门负责人", "加权总分"])
    for ev in evs:
        ws_total.append([ev.department, ev.department_head, ev.final_score])
    for cat in cats:
        ws = wb.create_sheet(title=_safe_sheet_name(cat.name))
        ws.append(["部门", "权重%", "分数", "评分人", "评分时间"])
        for s in scores:
            if s.category_id != cat.id:
                continue
            ev = ev_by_id.get(s.evaluation_id)
            ws.append([
                ev.department if ev else "",
                s.weight,
                s.score,
                s.scored_by,
                s.scored_at.strftime("%Y-%m-%d %H:%M") if s.scored_at else "",
            ])
    buf = BytesIO()
    wb.save(buf)
    buf.seek(0)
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




# ─── 工伤/劳动纠纷台账 ───


class IncidentCreate(BaseModel):
    incident_type: str = Field(..., description="work_injury 工伤 / labor_dispute 劳动纠纷")
    employee_name: str | None = None
    employee_number: str | None = None
    department: str | None = None
    occurred_date: str | None = None
    description: str | None = None
    status: str = "processing"
    remark: str | None = None


class IncidentUpdate(BaseModel):
    employee_name: str | None = None
    employee_number: str | None = None
    department: str | None = None
    occurred_date: str | None = None
    description: str | None = None
    status: str | None = None
    remark: str | None = None


@router.get("/incidents", summary="工伤/劳动纠纷台账列表")
async def list_incidents(
    incident_type: str | None = Query(None),
    year: int | None = Query(None, description="按发生年份筛选"),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
):
    from app.modules.hr.models import HrIncidentRecord

    q = select(HrIncidentRecord).where(HrIncidentRecord.is_deleted == False)
    if incident_type:
        q = q.where(HrIncidentRecord.incident_type == incident_type)
    if year:
        q = q.where(HrIncidentRecord.occurred_date.like(f"{year}%"))
    if not hr_scope.is_unrestricted and hr_scope.data_scope != "self_only":
        q = q.where(HrIncidentRecord.department.in_(hr_scope.scoped_departments))
    rows = (await session.execute(q.order_by(HrIncidentRecord.occurred_date.desc()))).scalars().all()
    return success_response(data=[{
        "id": str(r.id),
        "incident_type": r.incident_type,
        "employee_name": r.employee_name,
        "employee_number": r.employee_number,
        "department": r.department,
        "occurred_date": r.occurred_date,
        "description": r.description,
        "status": r.status,
        "remark": r.remark,
    } for r in rows])


_INCIDENT_TYPE_LABELS = {"work_injury": "工伤", "labor_dispute": "劳动纠纷"}
_INCIDENT_STATUS_LABELS = {"processing": "处理中", "closed": "已结案"}


@router.get("/incidents/export", summary="导出工伤/劳动纠纷台账（Excel）")
async def export_incidents(
    incident_type: str | None = Query(None, description="类型筛选（与列表同口径）"),
    year: int | None = Query(None, description="按发生年份筛选"),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
):
    """导出事故台账为 Excel：筛选/数据范围与列表端点同口径（类型/年份英文值导出为中文）。"""
    from openpyxl import Workbook

    from app.modules.hr.models import HrIncidentRecord
    from app.modules.hr.xlsx_utils import write_sheet

    q = select(HrIncidentRecord).where(HrIncidentRecord.is_deleted == False)  # noqa: E712
    if incident_type:
        q = q.where(HrIncidentRecord.incident_type == incident_type)
    if year:
        q = q.where(HrIncidentRecord.occurred_date.like(f"{year}%"))
    if not hr_scope.is_unrestricted and hr_scope.data_scope != "self_only":
        q = q.where(HrIncidentRecord.department.in_(hr_scope.scoped_departments))
    rows = (await session.execute(q.order_by(HrIncidentRecord.occurred_date.desc()))).scalars().all()

    data = [[
        _INCIDENT_TYPE_LABELS.get(r.incident_type, r.incident_type),
        r.employee_name, r.employee_number, r.department,
        r.occurred_date, r.description,
        _INCIDENT_STATUS_LABELS.get(r.status, r.status),
        r.remark,
    ] for r in rows]

    wb = Workbook()
    ws = wb.active
    ws.title = "事故台账"
    write_sheet(ws, ["类型", "当事人", "工号", "部门", "发生日期", "情况描述", "状态", "备注"], data)
    return _xlsx_response(wb, f"事故台账_{date.today().isoformat()}.xlsx")


@router.post("/incidents", summary="新增工伤/劳动纠纷记录", status_code=201)
async def create_incident(
    payload: IncidentCreate,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
):
    from app.modules.hr.models import HrIncidentRecord

    if payload.incident_type not in ("work_injury", "labor_dispute"):
        raise HTTPException(400, "incident_type 仅支持 work_injury / labor_dispute")
    if payload.department:
        hr_scope.ensure_dept_writable([payload.department])
    rec = HrIncidentRecord(**payload.model_dump())
    session.add(rec)
    await session.flush()
    return success_response(data={"id": str(rec.id)}, message="记录已新增", status_code=201)


@router.put("/incidents/{incident_id}", summary="更新工伤/劳动纠纷记录")
async def update_incident(
    incident_id: UUID,
    payload: IncidentUpdate,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
):
    from app.modules.hr.models import HrIncidentRecord

    rec = (await session.execute(
        select(HrIncidentRecord).where(
            HrIncidentRecord.id == incident_id, HrIncidentRecord.is_deleted == False
        )
    )).scalar_one_or_none()
    if not rec:
        raise HTTPException(404, "记录不存在")
    data = payload.model_dump(exclude_none=True)
    if data.get("department"):
        hr_scope.ensure_dept_writable([data["department"]])
    for key, value in data.items():
        setattr(rec, key, value)
    await session.flush()
    return success_response(message="记录已更新")


@router.delete("/incidents/{incident_id}", summary="删除工伤/劳动纠纷记录（软删除）")
async def delete_incident(
    incident_id: UUID,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
):
    from app.modules.hr.models import HrIncidentRecord

    rec = (await session.execute(
        select(HrIncidentRecord).where(
            HrIncidentRecord.id == incident_id, HrIncidentRecord.is_deleted == False
        )
    )).scalar_one_or_none()
    if not rec:
        raise HTTPException(404, "记录不存在")
    rec.is_deleted = True
    await session.flush()
    return success_response(message="已删除")


# ─── 台账 Excel 导入（两步预检式：precheck 展示重复/错误明细 → commit 落库）───


def _ledger_import_scope(hr_scope: HrAccessContext) -> set[str] | None:
    """导入的部门范围：不受限=全量；受限=授权部门集合（无授权直接 403）。"""
    if hr_scope.is_unrestricted:
        return None
    if not hr_scope.scoped_departments:
        raise ForbiddenException("数据范围限制：仅可操作本人相关数据")
    return set(hr_scope.scoped_departments)


async def _read_import_file(file: UploadFile) -> bytes:
    """校验并读取导入文件（仅 .xlsx，旧 .xls 请先另存）。"""
    if not file.filename or not file.filename.endswith(".xlsx"):
        raise HTTPException(400, "仅支持 .xlsx 格式（旧版 .xls 请先用 Excel/WPS 另存为 .xlsx）")
    return await file.read()


@router.get("/ledger-import/{ledger}/template", summary="下载台账导入模板（固定列头）")
async def download_ledger_import_template(
    ledger: str,
    hr_scope: HrAccessContext = Depends(get_hr_scope),
):
    from app.modules.hr.ledger_import import build_template, get_spec

    spec = get_spec(ledger)
    if not spec:
        raise HTTPException(404, f"未知台账类型: {ledger}")
    wb = build_template(spec)
    return _xlsx_response(wb, f"{spec.label}导入模板.xlsx")


@router.post("/ledger-import/{ledger}/precheck", summary="台账导入预检（解析+查重，不写库）")
async def precheck_ledger_import(
    ledger: str,
    file: UploadFile,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
):
    # 解析上传文件并与库中按查重键比对，返回新增/重复/错误统计及明细（供确认弹窗展示，不写库）
    from app.modules.hr.ledger_import import get_spec, parse_ledger_excel, precheck_import

    spec = get_spec(ledger)
    if not spec:
        raise HTTPException(404, f"未知台账类型: {ledger}")
    allowed = _ledger_import_scope(hr_scope)
    content = await _read_import_file(file)
    try:
        parsed = await parse_ledger_excel(content, spec)
    except ValueError as e:
        raise HTTPException(400, str(e))
    result = await precheck_import(spec, parsed, session, allowed_departments=allowed)
    return success_response(data=result)


@router.post("/ledger-import/{ledger}/commit", summary="台账导入落库（重复按所选模式处理）")
async def commit_ledger_import(
    ledger: str,
    file: UploadFile,
    duplicate_mode: str = Form(..., description="overwrite=覆盖重复行 / skip=跳过重复行"),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
):
    # 执行导入：overwrite 覆盖命中行（非键字段以 Excel 非空值为准），skip 跳过重复行仅导入新增
    from app.modules.hr.ledger_import import commit_import, get_spec, parse_ledger_excel

    spec = get_spec(ledger)
    if not spec:
        raise HTTPException(404, f"未知台账类型: {ledger}")
    allowed = _ledger_import_scope(hr_scope)
    content = await _read_import_file(file)
    try:
        parsed = await parse_ledger_excel(content, spec)
    except ValueError as e:
        raise HTTPException(400, str(e))
    try:
        result = await commit_import(spec, parsed, duplicate_mode, session, allowed_departments=allowed)
    except ValueError as e:
        raise HTTPException(400, str(e))
    parts = [f"新增 {result['created']} 条"]
    if result["updated"]:
        parts.append(f"覆盖更新 {result['updated']} 条")
    if result["skipped"]:
        parts.append(f"跳过重复 {result['skipped']} 条")
    if result["skipped_scope"]:
        parts.append(f"越权跳过 {result['skipped_scope']} 条")
    if result["errors"]:
        parts.append(f"失败 {len(result['errors'])} 条")
    return success_response(data=result, message="，".join(parts))
