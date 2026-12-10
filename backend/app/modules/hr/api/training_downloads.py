"""培训资料下载与待培训人员路由：花名册、个人培训登记表、待培训人员列表。"""

from datetime import date
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import JSONResponse, StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.response import success_response
from app.modules.hr.api._deps import (
    _require_training_person,
    get_onboarding_service,
)
from app.modules.hr.deps import HrAccessContext, get_hr_scope
from app.modules.hr.service.records import OnboardingRecordService
from app.modules.hr.service.training_template_store import render_training_document

router = APIRouter()


@router.get("/roster", summary="下载花名册")
async def download_roster(
    department: str | None = Query(None),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> StreamingResponse:
    """按部门下载员工花名册（Word）。

    数据源是培训人员名单（脱敏表）：人员与体现部门都取名单，部门口径与培训
    通知/签到表一致（只认体现部门）。名单里没有性别，按工号回查员工档案补上。
    「备注」列写名单上的员工状态（在岗/产假/病假/事假）。
    """
    from app.modules.hr.service.roster_generator import generate_roster_sync
    from app.modules.hr.service.training_person import load_export_people

    people, department = await load_export_people(session, hr_scope, department)
    # 元组形态与 generate_roster_sync 的入参标注一致（list 不变型，需按入参宽度声明）
    employees: list[tuple[str | None, str | None, str | None, str | None, date | str | None, str | None]] = [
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
) -> StreamingResponse:
    """下载个人培训登记表（Word）：按部门整包，或只下载某一个人。

    按部门：整个部门合并为一个 docx 文件，每人一页；不选部门下载全部。
    传 employee_number：只下载名单上这个人的那一页（与 department 互斥）。
    数据源是培训人员名单：人员、体现部门、体现岗位、职称、学历、毕业时间、入职日期都取名单
    （与花名册、培训通知同口径）；性别 / 毕业院校 / 专业名单里没有，按工号回查员工档案补上。
    """
    from app.modules.hr.service.training_person import load_export_people
    from app.modules.hr.service.training_registration_generator import (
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
) -> JSONResponse:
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
