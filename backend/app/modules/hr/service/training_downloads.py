"""培训资料下载与待培训人员列表的业务逻辑：花名册、个人培训登记表、入职培训候选。

路由契约（HTTP 层与文件流响应）见 ``app.modules.hr.api.training_downloads``；本模块只承载路由
函数体里的业务逻辑（取人、拼数据、按工号取人的数据范围校验）。
"""

from datetime import date
from io import BytesIO
from typing import Any

from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.hr.deps import HrAccessContext
from app.modules.hr.service.records import OnboardingRecordService
from app.modules.hr.service.roster_generator import generate_roster_sync
from app.modules.hr.service.training_attendees import is_on_duty
from app.modules.hr.service.training_person import (
    load_export_people,
    require_training_person,
)
from app.modules.hr.service.training_registration_generator import (
    generate_training_registration_sync,
)
from app.modules.hr.service.training_template_store import render_training_document


async def download_roster(
    session: AsyncSession, hr_scope: HrAccessContext, department: str | None,
) -> tuple[BytesIO, str]:
    """按部门生成员工花名册（Word）：人员与体现部门都取培训人员名单，性别按工号回查档案补上。

    花名册只剔除离职的人（2026-12-16 用户口径，取代 12-11 的「非在岗也剔除」）：员工状态
    非在岗（病假 / 产假 / 事假）的人照常在册，「备注」列写的就是他的员工状态。剔除非在岗的
    是培训材料那头（通知 / 签到表 / SOP / 厂级名单，见 training_attendees），人数记在培训
    效果评估表的「缺席原因」栏。
    """
    people, department = await load_export_people(session, hr_scope, department)
    if not people:
        # 一个人都没有时模板的 {姓名}/{体现部门} 占位符会原样露出来：直接点名，不给一份空模板
        raise HTTPException(404, f"「{department or '全部'}」在培训人员名单中没有在职人员")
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
    return buffer, f"花名册_{department or '全部'}.docx"


async def download_training_registration(
    session: AsyncSession, hr_scope: HrAccessContext, department: str | None, employee_number: str | None,
) -> tuple[BytesIO, str]:
    """生成个人培训登记表（Word）：按部门整包，或只生成某一个人的一页（传 employee_number）。"""
    if employee_number:
        if department:
            raise HTTPException(400, "「部门」和「工号」只能传一个：按部门整包下载，或只下载一个人")
        # 取人与数据范围校验同其它培训文档（不在名单 404、越权 403）；离职的人不出登记表，同按部门下载
        person = await require_training_person(session, hr_scope, employee_number)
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
    return buffer, f"个人培训登记表_{file_label}.docx"


async def training_candidates(
    service: OnboardingRecordService,
    hr_scope: HrAccessContext,
    keyword: str | None,
    year: int | None,
    include_completed: bool,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """入职培训下拉候选：培训人员名单上的非离职人员，已完成入职培训的默认不返回。

    转岗/晋升等职位变动后需重新培训：异动人员只有异动生效日期之后的完成记录才算完成，
    否则自动重新进入待培训名单；year 命中入职年份或最近异动年份。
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
    data = [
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
    ]
    return data, {"years": years}
