"""员工档案多维表格同步 API（绑定配置 / 手动全量同步 / 培训脱敏名单）。

路由层只做参数清洗与 HTTP 语义转换；连通性校验/订阅/同步逻辑在 service。
"""

import logging
from datetime import date

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.exceptions import ForbiddenException
from app.core.response import success_response
from app.modules.hr.deps import (
    HrAccessContext,
    get_hr_scope,
    require_hr_access,
    require_hr_basic,
)
from app.modules.hr.employee_sync.bitable_client import clean_app_token, clean_table_id
from app.modules.hr.employee_sync.config import (
    ROSTER_FOLLOWABLE_FIELDS,
    load_config,
    load_roster_follow_config,
    parse_roster_follow_config,
    save_roster_follow_config,
)
from app.modules.hr.employee_sync.service import (
    EmployeeSyncService,
    RosterInvalidFieldError,
    RosterRequiredFieldError,
    SyncInProgressError,
    config_payload,
    roster_follow_payload,
)
from app.modules.hr.offboarding import receipt

logger = logging.getLogger(__name__)

# 管理动作统一权限；读取状态仅要求 HR 访问（员工档案页要给普通用户显示同步条）
router = APIRouter(prefix="/employee-sync", tags=["HR-员工档案同步"])
_MANAGE = Depends(require_hr_access("hr:settings:manage"))


def _require_full_scope(ctx: HrAccessContext) -> None:
    """跟随规则全局生效（影响全公司名单），仅全量数据权限可读写。"""
    if not ctx.is_unrestricted:
        raise ForbiddenException("数据范围限制：名单跟随规则影响全公司，仅全量数据权限可配置")

# 名单分页上限：选人/通知等场景按部门取全员且无翻页 UI，放宽到 500
# （当前全员 1300+，按部门筛选远小于该值；前端取全量另有翻页循环兜底）
_ROSTER_PAGE_SIZE_CAP = 500


class EmployeeSyncConfigInput(BaseModel):
    enabled: bool = Field(False, description="启用同步（员工档案转为只读展示）")
    app_token: str = Field("", description="飞书多维表格 Base 的 app_token")
    source_table_id: str = Field("", description="员工档案源数据表 table_id")
    headcount_table_id: str = Field(
        "", description="定编数源数据表 table_id（可选；与员工档案同一 Base，一次同步顺带拉取）"
    )
    departure_table_id: str = Field(
        "", description="离职人员管理表 table_id（可选；写入离职台账 hr.departure_records）"
    )


@router.get("/config", summary="读取员工档案同步配置")
async def get_sync_config(
    session: AsyncSession = Depends(get_db),
    _ctx: HrAccessContext = Depends(require_hr_basic),
) -> JSONResponse:
    cfg = await load_config(session)
    return success_response(data=config_payload(cfg))


@router.put("/config", summary="保存同步配置（校验连通 + 列匹配报告）")
async def save_sync_config(
    payload: EmployeeSyncConfigInput,
    session: AsyncSession = Depends(get_db),
    _ctx: HrAccessContext = _MANAGE,
) -> JSONResponse:
    # 容忍粘贴完整链接/带查询串，清洗后再校验与入库
    try:
        data = await EmployeeSyncService(session).save_binding_config(
            enabled=payload.enabled,
            app_token=clean_app_token(payload.app_token),
            source_table_id=clean_table_id(payload.source_table_id),
            headcount_table_id=clean_table_id(payload.headcount_table_id),
            departure_table_id=clean_table_id(payload.departure_table_id),
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return success_response(data=data, message="同步配置已保存")


@router.post("/sync", summary="立即全量同步（源表 → 员工档案）")
async def sync_now(
    session: AsyncSession = Depends(get_db), _ctx: HrAccessContext = _MANAGE,
) -> JSONResponse:
    cfg = await load_config(session)
    if not cfg.is_ready:
        raise HTTPException(400, "同步未启用或绑定不完整，请先在设置中完成绑定")
    service = EmployeeSyncService(session)
    try:
        stats = await service.reconcile(cfg)
    except SyncInProgressError as exc:
        raise HTTPException(409, str(exc)) from exc
    await session.commit()
    # 离职证明的签署情况一并回写到台账行（只读本库，不向签字服务查询）；出错不影响同步结果，所以放在提交之后
    await receipt.refresh_open_records_best_effort(session)
    return success_response(data=stats, message="同步完成")


class TrainingRosterFilterParams:
    """培训人员名单列表 / 导出共用的列头筛选 Query 参数（类依赖注入）。

    两个端点共用同一依赖，导出与列表天然同口径（下载的名单 = 列表当前筛选结果）。
    精确匹配项的取值来源是 /training-roster/filter-options；字段名与
    roster_filters.ROSTER_*_FILTER_FIELDS 对齐。
    注：不用 Pydantic 查询参数模型——FastAPI 0.136 下与其他内联 Query 参数共存时
    会静默失效（与员工档案的 EmployeeFieldFilterParams 同样的取舍），类依赖无此问题。
    """

    def __init__(
        self,
        actual_department: str | None = Query(None, description="实际部门（精确）"),
        team: str | None = Query(None, description="班组（精确）"),
        position: str | None = Query(None, description="职位（精确）"),
        duty: str | None = Query(None, description="职务（精确）"),
        report_level: str | None = Query(None, description="报表用职级（精确）"),
        job_category: str | None = Query(None, description="岗位类别（精确）"),
        variety: str | None = Query(None, description="品种（精确）"),
        concurrent_variety: str | None = Query(None, description="兼任品种（精确）"),
        education: str | None = Query(None, description="学历（精确）"),
        status_category: str | None = Query(None, description="用工性质（精确）"),
        work_status: str | None = Query(None, description="员工状态（精确）"),
        certificates: str | None = Query(None, description="证书（精确）"),
        qualification: str | None = Query(None, description="资格（包含这一项）"),
        training_id: str | None = Query(None, description="培训编号（精确）"),
        dept_head_trainer: str | None = Query(None, description="部门负责人/一级培训师（精确）"),
        safety_training_score: str | None = Query(None, description="入职安全培训成绩（精确）"),
        graduation_date_after: date | None = Query(None, description="毕业时间起（含）"),
        graduation_date_before: date | None = Query(None, description="毕业时间止（含）"),
        hire_date_after: date | None = Query(None, description="入职日期起（含）"),
        hire_date_before: date | None = Query(None, description="入职日期止（含）"),
        departure_date_after: date | None = Query(None, description="离职时间起（含）"),
        departure_date_before: date | None = Query(None, description="离职时间止（含）"),
        safety_training_date_after: date | None = Query(None, description="入职安全培训日期起（含）"),
        safety_training_date_before: date | None = Query(None, description="入职安全培训日期止（含）"),
        culture_training_date_after: date | None = Query(None, description="企业文化培训日期起（含）"),
        culture_training_date_before: date | None = Query(None, description="企业文化培训日期止（含）"),
        gmp_training_date_after: date | None = Query(None, description="GMP基础培训时间起（含）"),
        gmp_training_date_before: date | None = Query(None, description="GMP基础培训时间止（含）"),
    ):
        self.actual_department = actual_department
        self.team = team
        self.position = position
        self.duty = duty
        self.report_level = report_level
        self.job_category = job_category
        self.variety = variety
        self.concurrent_variety = concurrent_variety
        self.education = education
        self.status_category = status_category
        self.work_status = work_status
        self.certificates = certificates
        self.qualification = qualification
        self.training_id = training_id
        self.dept_head_trainer = dept_head_trainer
        self.safety_training_score = safety_training_score
        self.graduation_date_after = graduation_date_after
        self.graduation_date_before = graduation_date_before
        self.hire_date_after = hire_date_after
        self.hire_date_before = hire_date_before
        self.departure_date_after = departure_date_after
        self.departure_date_before = departure_date_before
        self.safety_training_date_after = safety_training_date_after
        self.safety_training_date_before = safety_training_date_before
        self.culture_training_date_after = culture_training_date_after
        self.culture_training_date_before = culture_training_date_before
        self.gmp_training_date_after = gmp_training_date_after
        self.gmp_training_date_before = gmp_training_date_before

    def to_filters(self) -> dict[str, str | date]:
        """非空的筛选值：键 = 名单行字段名（日期区间为 <字段>_after / <字段>_before）。"""
        return {key: value for key, value in vars(self).items() if value}


async def _roster_visible_numbers(
    session: AsyncSession, hr_scope: HrAccessContext, include_no_variety: bool,
) -> frozenset[str] | None:
    """名单页各接口（列表 / 导出 / 列筛选项）共用的可见工号集（2026-12-21 评审口径）。

    include_no_variety=True 只允许培训人员名单页前端传：授权品种限定选了「——」时，
    没填品种的行也并进可见集（名单页管理口径——管理员在页面上改这类人的品种/体现部门）。
    其他调用方（SOP 分场次、厂级分场、培训通知、台账、打印等）不传该参数，维持
    hr_scope.visible_employee_numbers 严格口径，品种取人规则不变。
    """
    visible = hr_scope.visible_employee_numbers
    if not include_no_variety or visible is None:
        return visible
    from app.modules.hr.deps import resolve_roster_visible_numbers

    extended = await resolve_roster_visible_numbers(
        session, frozenset(hr_scope.scoped_departments),
        hr_scope.scoped_varieties, hr_scope.named_employee_numbers,
    )
    return extended if extended is not None else visible


@router.post(
    "/training-roster/import-varieties",
    summary="按工号批量导入名单品种（Excel，服务器恢复品种数据用）",
)
async def import_roster_varieties_route(
    file: UploadFile = File(...),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
    _ctx: HrAccessContext = Depends(require_hr_access("hr:training:manage")),
) -> JSONResponse:
    """Excel 至少要有「工号」列，可选「品种」「兼任品种」列（姓名/部门仅供人工核对，不参与匹配）。

    文件里有内容的列才写回（空白不动）；「——」按"没有品种"原样写回；工号不在名单
    单独列出；品种值超长该行跳过；文件里出现的品种名（顿号拆项、去「——」）自动补进
    品种字典。品种字典是全局数据，仅数据范围为全部的管理员可操作。
    """
    if not hr_scope.is_unrestricted:
        raise ForbiddenException("品种字典是全局数据：仅数据范围为全部的管理员可操作")
    from io import BytesIO

    from openpyxl import load_workbook

    try:
        sheet = load_workbook(BytesIO(await file.read()), read_only=True).active
        if sheet is None:
            raise ValueError("没有工作表")
    except Exception as exc:
        raise HTTPException(422, f"无法解析 Excel（仅支持 .xlsx）：{exc}") from exc
    header_row = next(sheet.iter_rows(values_only=True), None)
    if not header_row:
        raise HTTPException(422, "Excel 没有表头行")
    headers = [str(c or "").strip() for c in header_row]
    if "工号" not in headers:
        raise HTTPException(422, "Excel 缺少「工号」列")
    idx = {name: headers.index(name) for name in headers}
    rows: list[dict[str, str]] = []
    for values in sheet.iter_rows(min_row=2, values_only=True):
        number = str(values[idx["工号"]] or "").strip() if idx["工号"] < len(values or []) else ""
        if not number:
            continue
        row: dict[str, str] = {"employee_number": number}
        for label, key in (("品种", "variety"), ("兼任品种", "concurrent_variety")):
            if label in idx:
                cell = values[idx[label]] if idx[label] < len(values or []) else None
                if cell is not None and str(cell).strip():
                    row[key] = str(cell).strip()
        rows.append(row)
    if not rows:
        raise HTTPException(422, "Excel 里没有可导入的行（工号列为空）")

    from app.modules.hr.employee_sync.variety_dict import import_roster_varieties

    result = await import_roster_varieties(session, rows, updated_by=hr_scope.user.id)
    await session.commit()
    message = (
        f"已更新 {result['updated']} 人的品种"
        f"（品种字典补充 {len(result['varieties_added'])} 个新品种"
        + (f"，工号不在名单 {len(result['not_found'])} 人" if result["not_found"] else "")
        + (f"，非法行 {len(result['invalid'])}" if result["invalid"] else "")
        + "）"
    )
    return success_response(data=result, message=message)


@router.get("/training-roster", summary="培训专用脱敏名单（仅白名单字段，敏感信息不出库）")
async def get_training_roster(
    department: str | None = None,
    keyword: str | None = None,
    page: int = 1,
    page_size: int = 20,
    include_no_variety: bool = Query(
        False, description="仅名单页管理口径：授权品种限定选了「——」时把没填品种的人也纳入（其他页面不要传）",
    ),
    field_filters: TrainingRosterFilterParams = Depends(),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
    _ctx: HrAccessContext = Depends(require_hr_basic),
) -> JSONResponse:
    """培训管理专用的人员名单：独立数据集（人员随员工档案增减，字段独立维护）。

    身份证/学校/专业/出生/联系方式等个人敏感字段在这里根本不存在。
    按用户数据范围过滤（与员工档案共用「用户多部门访问授权」）；meta 带
    scoped_departments 供前端收敛部门页签（null=不受限），follow_fields 为
    已设为跟随档案的字段、followable_fields 为可跟随的字段范围，行上的
    follow_mode 为按人例外（编辑弹窗据此判定哪些字段置只读）。
    field_filters 是列头筛选，与部门 / 关键词取「并且」。
    """
    service = EmployeeSyncService(session)
    scoped = None if hr_scope.is_unrestricted else set(hr_scope.scoped_departments)
    follow_cfg = await load_roster_follow_config(session)
    visible = await _roster_visible_numbers(session, hr_scope, include_no_variety)
    rows, total = await service.training_roster(
        department=department, keyword=keyword,
        page=max(page, 1), page_size=min(max(page_size, 1), _ROSTER_PAGE_SIZE_CAP),
        scoped_departments=scoped,
        visible_employee_numbers=visible,
        named_employee_numbers=hr_scope.named_employee_numbers,
        named_by_department=hr_scope.named_by_department,
        follow_cfg=follow_cfg,
        filters=field_filters.to_filters(),
    )
    return success_response(data=rows, meta={
        "total": total, "page": page, "page_size": page_size,
        "scoped_departments": sorted(scoped) if scoped is not None else None,
        "follow_fields": sorted(follow_cfg.fields),
        "followable_fields": list(ROSTER_FOLLOWABLE_FIELDS),
    })


@router.get("/training-roster/export", summary="培训人员名单导出（xlsx，含报表用职级）")
async def export_training_roster(
    department: str | None = None,
    keyword: str | None = None,
    include_no_variety: bool = Query(
        False, description="仅名单页管理口径：授权品种限定选了「——」时把没填品种的人也纳入（其他页面不要传）",
    ),
    field_filters: TrainingRosterFilterParams = Depends(),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
    _ctx: HrAccessContext = Depends(require_hr_basic),
) -> StreamingResponse:
    """导出当前筛选范围的全量名单（数据范围与列表接口一致，列头筛选与列表同口径）。

    学校 / 专业是名单列（培训管理可编辑；NULL = 从未填写，按工号回查员工档案兜底，
    空串 = 明确清空不回落）；「性别」名单上没有这一列，按工号回查员工档案补上，
    档案里没有这个工号的留空。
    """
    from io import BytesIO
    from urllib.parse import quote

    from openpyxl import Workbook

    from app.modules.hr.employee_sync.config import (
        ROSTER_HIDDEN_FIELDS,
        TRAINING_ROSTER_FIELDS,
    )
    from app.modules.hr.employee_sync.report_level import (
        REPORT_LEVEL_FIELD,
        REPORT_LEVEL_LABEL,
    )
    from app.modules.hr.service.training_person import load_archive_supplements

    service = EmployeeSyncService(session)
    scoped = None if hr_scope.is_unrestricted else set(hr_scope.scoped_departments)
    rows, _total = await service.training_roster(
        department=department, keyword=keyword,
        page=1, page_size=1_000_000,  # 导出全量，不受列表分页上限约束
        scoped_departments=scoped,
        visible_employee_numbers=await _roster_visible_numbers(session, hr_scope, include_no_variety),
        named_employee_numbers=hr_scope.named_employee_numbers,
        named_by_department=hr_scope.named_by_department,
        filters=field_filters.to_filters(),
    )

    # 「性别」不在名单白名单里（2026-12-18 起学校/专业已进名单，走名单列）：
    # 按工号回查档案补上，档案无此工号 = 留空
    supplements = await load_archive_supplements(
        session, [str(row.get("employee_number") or "") for row in rows],
    )
    gender_of = {number: sup.gender for number, sup in supplements.items()}
    for row in rows:
        row["gender"] = gender_of.get(row.get("employee_number") or "", "")

    # 列 = 白名单列（学校/专业按名单列序在「毕业时间」后）+ 「性别」（紧跟「姓名」，按工号
    # 回查档案）+ 「报表用职级」（紧跟「职务」列，与前端列序一致）；人员状态与名单页一样
    # 不出列（数据照常同步，统计仍读它）
    columns: list[tuple[str, str]] = []
    for label, attr in TRAINING_ROSTER_FIELDS.items():
        if attr in ROSTER_HIDDEN_FIELDS:
            continue
        columns.append((label, attr))
        if attr == "name":
            columns.append(("性别", "gender"))
        if attr == "duty":
            columns.append((REPORT_LEVEL_LABEL, REPORT_LEVEL_FIELD))

    def _cell(value: object) -> str:
        if value is None:
            return ""
        if isinstance(value, (list, tuple)):
            return "、".join(str(v) for v in value if v is not None)
        return str(value)

    wb = Workbook()
    ws = wb.active
    assert ws is not None  # 新建工作簿必带一张活动工作表
    ws.title = "培训人员名单"
    ws.append([label for label, _attr in columns])
    for row in rows:
        ws.append([_cell(row.get(attr)) for _label, attr in columns])

    buf = BytesIO()
    wb.save(buf)
    buf.seek(0)
    from datetime import date as _date

    filename = f"培训人员名单_{_date.today().strftime('%Y%m%d')}.xlsx"
    return StreamingResponse(
        buf,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename*=utf-8''{quote(filename)}"},
    )


# 同样必须注册在 PUT /training-roster/{employee_number} 之前（否则 "departments" 被当成工号）
@router.get("/training-roster/departments", summary="培训取人用的部门清单（名单上的体现部门）")
async def get_training_roster_departments(
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
    _ctx: HrAccessContext = Depends(require_hr_basic),
) -> JSONResponse:
    """培训管理里「选部门带人」的下拉选项：培训人员名单上出现过的体现部门。

    受训名单按名单的体现部门取人，所以下拉不能取部门表——部门表里的部门名在名单上
    可能根本没有（新旧组织架构并存），选了带不出人。受限时只列数据范围内（本部门 +
    部门授权）的体现部门本身，与名单页「体现部门或实际部门」的展示口径不同：下游
    下载 / 写入都按部门名校验范围，列范围外的部门会能选不能下（2026-12-10 用户口径）。
    """
    scoped = None if hr_scope.is_unrestricted else set(hr_scope.scoped_departments)
    departments = await EmployeeSyncService(session).training_roster_departments(
        scoped_departments=scoped,
        named_by_department=hr_scope.named_by_department,
    )
    return success_response(data=departments, meta={
        "scoped_departments": sorted(scoped) if scoped is not None else None,
    })


# 同样必须注册在 PUT /training-roster/{employee_number} 之前（否则 "filter-options" 被当成工号）
@router.get("/training-roster/filter-options", summary="培训人员名单筛选选项（各列现有取值聚合）")
async def get_training_roster_filter_options(
    include_no_variety: bool = Query(
        False, description="仅名单页管理口径：授权品种限定选了「——」时把没填品种的人也纳入（其他页面不要传）",
    ),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
    _ctx: HrAccessContext = Depends(require_hr_basic),
) -> JSONResponse:
    """名单页列头筛选的下拉选项：各可筛选列在名单上出现过的取值（跟随数据变化）。

    数据范围与名单列表一致（体现部门或实际部门在授权范围内的行），不设权限码——
    能看名单的人就能取，与名单列表同一个口径。
    """
    scoped = None if hr_scope.is_unrestricted else set(hr_scope.scoped_departments)
    options = await EmployeeSyncService(session).training_roster_filter_options(
        scoped_departments=scoped,
        visible_employee_numbers=await _roster_visible_numbers(session, hr_scope, include_no_variety),
        named_employee_numbers=hr_scope.named_employee_numbers,
    )
    return success_response(data=options)


# 同样必须注册在 PUT /training-roster/{employee_number} 之前（否则 "edit-options" 被当成工号）
@router.get("/training-roster/edit-options", summary="编辑名单用的部门 / 职位 / 品种选项（全量，不按数据范围过滤）")
async def get_training_roster_edit_options(
    session: AsyncSession = Depends(get_db),
    _ctx: HrAccessContext = Depends(require_hr_access("hr:training:manage")),
) -> JSONResponse:
    """名单编辑弹窗里「体现部门 / 实际部门 / 职位 / 品种 / 兼任品种」的选项，谁能编辑名单谁就能取。

    全量、不按数据范围过滤：数据范围只管培训管理员能改谁，不管能改成什么——
    体现部门可以改成任何部门。职位读 SOP 目录「岗位目录」（培训系统的岗位主数据，2026-12-17
    起不再读人事的职位表）。不走部门表 / 岗位目录自己的接口：那两个按范围收敛，
    部门表还要组织架构读权限，纯培训角色调不通，编辑弹窗的部门下拉就是空的。
    品种 / 兼任品种共用一份选项 = 名单上出现过的值（「——」也是其中一项，表示没有品种）。
    """
    return success_response(
        data=await EmployeeSyncService(session).training_roster_edit_options(),
    )


# 跟随规则路由必须注册在 PUT /training-roster/{employee_number} 之前：
# 否则 "follow-config" 会被当成工号匹配走（FastAPI 按注册顺序取首个命中）
class RosterFollowConfigInput(BaseModel):
    """名单跟随档案规则入参（apply=false 只预览影响，不保存）。

    member_modes/department_modes 为必填：缺省为空的"方便写法"会把整份
    例外清单当成全量替换静默清空（脚本/旧客户端按 OpenAPI 只传 fields 时），
    规则覆盖不可恢复，因此必须显式传完整映射（清空例外就传空 dict）。
    """

    fields: list[str] = Field(
        default_factory=list, description="全局跟随档案的字段名（ORM 属性名）",
    )
    member_modes: dict[str, str] = Field(
        ..., description="按工号的例外：follow=全部跟随档案 / manual=全部手动（人员状态仍跟随）",
    )
    department_modes: dict[str, str] = Field(
        ..., description="按员工档案体现部门的例外（对整个部门生效，低于人员例外）：follow / manual",
    )
    apply: bool = Field(False, description="true=保存并立即应用；false=只预览影响")


@router.get("/training-roster/follow-config", summary="培训人员名单跟随档案规则")
async def get_roster_follow_config(
    session: AsyncSession = Depends(get_db),
    ctx: HrAccessContext = Depends(require_hr_access("hr:settings:manage")),
) -> JSONResponse:
    """名单字段的跟随规则：全局字段 + 部门例外 + 按工号例外 + 可选部门清单与候选项。

    规则全局生效（影响全公司名单，含部门人数与例外人员姓名），仅全量数据权限可读。
    """
    _require_full_scope(ctx)
    cfg = await load_roster_follow_config(session)
    return success_response(data=await roster_follow_payload(session, cfg))


@router.put(
    "/training-roster/follow-config",
    summary="保存名单跟随档案规则（先预览影响，确认后保存并立即应用）",
)
async def save_roster_follow_config_route(
    payload: RosterFollowConfigInput,
    session: AsyncSession = Depends(get_db),
    ctx: HrAccessContext = Depends(require_hr_access("hr:settings:manage")),
) -> JSONResponse:
    """apply=false 只返回预览统计不落库；apply=true 保存规则并立即按规则覆盖一遍。"""
    _require_full_scope(ctx)
    try:
        cfg = parse_roster_follow_config(
            payload.fields, payload.member_modes, payload.department_modes,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    service = EmployeeSyncService(session)
    if payload.apply:
        await save_roster_follow_config(session, cfg)
    stats = await service.sync_roster_follow_fields(cfg, dry_run=not payload.apply)
    if payload.apply:
        await session.commit()
    data = {**await roster_follow_payload(session, cfg), "preview": stats}
    message = "规则已保存并生效" if payload.apply else "预览完成（未保存）"
    return success_response(data=data, message=message)


class TrainingRosterUpdateInput(BaseModel):
    """名单编辑入参（仅白名单字段；工号不可改）。"""

    name: str | None = None
    department: str | None = None
    actual_department: str | None = None
    team: str | None = None
    # 职位读 SOP 岗位目录（名称最长 64），列也是 String(64)：入参同宽（review 17）
    position: str | None = Field(None, max_length=64)
    duty: str | None = None
    job_category: str | None = None
    level: str | None = None
    variety: str | None = None
    concurrent_departments: str | None = None
    concurrent_variety: str | None = None
    education: str | None = None
    graduation_date: date | None = None
    # 学校/专业（2026-12-18）：名单独立维护、可编辑；专业可留空（高中学历没有专业）
    school: str | None = Field(None, max_length=128)
    major: str | None = Field(None, max_length=64)
    status_category: str | None = None
    work_status: str | None = Field(
        None, description="员工状态：在岗 / 产假 / 病假 / 事假（不能为空）",
    )
    work_start_date: date | None = None
    factory_entry_date: date | None = None
    livo_entry_date: date | None = None
    hire_date: date | None = None
    departure_date: date | None = None
    certificates: str | None = None
    qualifications: list[str] | None = None
    training_id: str | None = None
    dept_head_trainer: str | None = None
    safety_training_date: date | None = None
    safety_training_score: str | None = None
    culture_training_date: date | None = None
    gmp_training_date: date | None = None


class TrainingRosterReorderInput(BaseModel):
    """调整部门内名单顺序入参：employee_numbers 按目标顺序提交整个部门的工号
    （整部门快照）；reset=True 恢复自动序（与提交工号列表互斥）。"""

    department: str = Field(..., min_length=1, description="部门页签的体现部门")
    employee_numbers: list[str] | None = None
    reset: bool = False


# 具体路径必须排在 /training-roster/{employee_number} 之前，否则被路径参数吞掉
@router.put(
    "/training-roster/reorder",
    summary="调整部门内名单顺序（花名册、个人培训登记表导出同序）",
)
async def reorder_training_roster(
    payload: TrainingRosterReorderInput,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
    _ctx: HrAccessContext = Depends(require_hr_access("hr:training:manage")),
) -> JSONResponse:
    """保存「调整顺序」抽屉里拖出的整部门顺序（快照 1..N），reset 恢复自动序。

    仅全量数据范围可调（受限培训管理员看不到整部门名单，局部调序会打乱整部门
    编号）。名单页、下载名单、花名册、个人培训登记表共用名单查询，保存后同序。
    """
    service = EmployeeSyncService(session)
    try:
        stats = await service.reorder_roster_entries(
            payload.department,
            payload.employee_numbers,
            reset=payload.reset,
            unrestricted=hr_scope.is_unrestricted,
            updated_by=hr_scope.user.id,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc
    await session.commit()
    if payload.reset:
        return success_response(message="已恢复默认排序")
    parts = [f"已保存 {stats['updated']} 人的顺序"]
    if stats["appended"]:
        parts.append(f"另 {stats['appended']} 人为期间新增、排在其后")
    if stats["skipped"]:
        parts.append(f"{stats['skipped']} 人已不在该部门、跳过")
    return success_response(data=stats, message="；".join(parts))


@router.put("/training-roster/{employee_number}", summary="编辑培训人员名单条目")
async def update_training_roster(
    employee_number: str,
    payload: TrainingRosterUpdateInput,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
    _ctx: HrAccessContext = Depends(require_hr_access("hr:training:manage")),
) -> JSONResponse:
    """编辑名单条目（编辑结果不被员工档案同步覆盖）。

    数据范围受限的培训管理员：仅可编辑授权部门的人员，可以把 TA 的体现部门改成任何部门；
    工号谁都改不了。姓名、实际部门恒跟随员工档案（2026-12-10 用户口径），对谁都不可改、
    入参一律忽略——要改去员工档案（同步启用期在源表改）。
    """
    service = EmployeeSyncService(session)
    scoped = None if hr_scope.is_unrestricted else set(hr_scope.scoped_departments)
    varieties = None if hr_scope.is_unrestricted else hr_scope.scoped_varieties
    data = payload.model_dump(exclude_unset=True)
    try:
        await service.update_roster_entry(
            employee_number, data,
            scoped_departments=scoped, scoped_varieties=varieties,
            named_employee_numbers=hr_scope.named_employee_numbers,
            updated_by=hr_scope.user.id,
        )
    # 有值的姓名/体现部门/职位被清空（NOT NULL 列，直接写库会 500）；库里本来就是空的
    # 原样回传不算改动，service 已跳过。员工状态给了允许取值以外的值同理 400
    except (RosterRequiredFieldError, RosterInvalidFieldError) as exc:
        raise HTTPException(400, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc
    await session.commit()
    return success_response(message="已保存")


@router.post(
    "/training-roster/refresh-org",
    summary="一次性刷新名单组织字段（换数据源后对齐档案，保留培训字段编辑）",
)
async def refresh_training_roster_org(
    dry_run: bool = True,
    session: AsyncSession = Depends(get_db),
    _ctx: HrAccessContext = _MANAGE,
) -> JSONResponse:
    """组织字段（部门/职位/学历/日期等）从员工档案刷新；品种/培训编号/一级培训师/
    4 个培训字段保留名单本地编辑；certificates 仅空值补齐。

    dry_run=true（默认）只返回逐字段变更统计不落库；确认后传 false 执行。
    """
    stats = await EmployeeSyncService(session).refresh_roster_org_fields(
        dry_run=dry_run,
    )
    if not dry_run:
        await session.commit()
    message = "预览完成（未落库）" if dry_run else "名单组织字段已刷新"
    return success_response(data=stats, message=message)
