"""培训台账业务逻辑：台账记录、个人台账页、导出、管理员总览与统计。"""

import re
from collections.abc import Iterable
from datetime import date
from io import BytesIO
from typing import Any
from uuid import UUID

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, Side
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import ForbiddenException
from app.modules.hr.deps import HrAccessContext, _ensure_ledger_employee_in_scope
from app.modules.hr.models import (
    OnboardingRecord,
    TrainingLedger,
    TrainingRosterProfile,
)
from app.modules.hr.schemas.training import (
    TrainingLedgerCreate,
    TrainingLedgerPageCreate,
    TrainingLedgerPageResponse,
    TrainingLedgerResponse,
    TrainingLedgerUpdate,
)
from app.modules.hr.schemas.training_ledgers import BatchScoreRequest
from app.modules.hr.service.training import (
    TrainingLedgerPageService,
    TrainingLedgerService,
)
from app.modules.hr.service.training_department_order import sort_training_departments
from app.modules.hr.service.training_person import require_training_person
from app.shared.schemas import PageParams


async def _ensure_ledger_access(
    record: TrainingLedger, hr_scope: HrAccessContext, session: AsyncSession,
) -> None:
    await _ensure_ledger_employee_in_scope(session, hr_scope, record.employee_number)


async def list_training_ledgers(
    session: AsyncSession,
    hr_scope: HrAccessContext,
    employee_number: str | None,
    date_from: date | None,
    date_to: date | None,
    page_params: PageParams,
    service: TrainingLedgerService,
    source_types: frozenset[str] | None = None,
) -> tuple[list[dict[str, Any]], int]:
    """培训台账列表：不受限走 service 查询，受限按名单收敛后自行分页。

    source_types：按来源类型收窄（SOP 专属台账页传 {"sop_training"}）。"""
    if hr_scope.is_unrestricted:
        records, total = await service.list_records(
            employee_number=employee_number,
            date_from=date_from,
            date_to=date_to,
            page=page_params.page,
            page_size=page_params.page_size,
            sort_by="training_date",
            sort_order="asc",
            source_types=source_types,
        )
    else:
        # 数据范围受限：join 培训名单强制收敛到本部门/本人，查别部门工号返回空
        departed_subq = select(OnboardingRecord.employee_number).where(
            OnboardingRecord.is_deleted == False, OnboardingRecord.is_employed == "否")  # noqa: E712
        stmt = (select(TrainingLedger)
            .join(TrainingRosterProfile, TrainingLedger.employee_number == TrainingRosterProfile.employee_number)
            .where(TrainingLedger.is_deleted == False, TrainingRosterProfile.is_deleted == False,  # noqa: E712
                   TrainingLedger.employee_number.not_in(departed_subq)))
        if source_types is not None:
            stmt = stmt.where(TrainingLedger.source_type.in_(source_types))
        if employee_number:
            stmt = stmt.where(TrainingLedger.employee_number == employee_number)
        if date_from:
            stmt = stmt.where(TrainingLedger.training_date >= date_from)
        if date_to:
            stmt = stmt.where(TrainingLedger.training_date <= date_to)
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
    return data, total


async def create_training_ledger(
    session: AsyncSession,
    hr_scope: HrAccessContext,
    payload: TrainingLedgerCreate,
    service: TrainingLedgerService,
) -> dict[str, Any]:
    """创建培训台账记录：先校验工号在数据范围内。"""
    await _ensure_ledger_employee_in_scope(session, hr_scope, payload.employee_number)
    record = await service.create_record(payload)
    return TrainingLedgerResponse.model_validate(record).model_dump(mode="json")


async def batch_update_scores(
    session: AsyncSession, hr_scope: HrAccessContext, body: BatchScoreRequest,
) -> int:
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
        # UPDATE 的返回实际是 CursorResult（有 rowcount），静态类型 Result 上没有该属性
        updated += getattr(result, "rowcount", 0)
    await session.commit()
    return updated


async def batch_delete_training_ledgers(
    session: AsyncSession, hr_scope: HrAccessContext, ids: list[UUID],
) -> int:
    """批量删除培训台账记录（软删）：先整批校验数据范围再统一删除，任一越界整批 403；
    不存在或已删的 id 静默跳过。"""
    if not ids:
        return 0
    records = (await session.execute(
        select(TrainingLedger).where(
            TrainingLedger.id.in_(ids),
            TrainingLedger.is_deleted == False,  # noqa: E712
        )
    )).scalars().all()
    for record in records:
        await _ensure_ledger_employee_in_scope(session, hr_scope, record.employee_number)
    for record in records:
        record.is_deleted = True
    await session.commit()
    return len(records)


async def list_training_ledger_pages(
    hr_scope: HrAccessContext, service: TrainingLedgerPageService,
) -> list[dict[str, Any]]:
    """已创建的培训台账页面列表：受限用户只保留授权部门/本人的页面（授权「指定人员」的页面也算）。"""
    pages_with_dept = await service.list_pages_with_department()
    # 数据范围受限时只保留授权部门/本人的台账页面；授权里「指定人员」的人不受部门限制
    if not hr_scope.is_unrestricted:
        if hr_scope.scoped_departments:
            pages_with_dept = [
                (p, d) for p, d in pages_with_dept
                if d in hr_scope.scoped_departments
                or (p.employee_number or "") in hr_scope.named_employee_numbers
            ]
        else:
            pages_with_dept = [(p, d) for p, d in pages_with_dept if p.employee_number == hr_scope.employee_number]
    return [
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


async def create_training_ledger_page(
    session: AsyncSession,
    hr_scope: HrAccessContext,
    payload: TrainingLedgerPageCreate,
    service: TrainingLedgerPageService,
) -> dict[str, Any]:
    """创建培训台账页面：先校验工号在数据范围内。"""
    await _ensure_ledger_employee_in_scope(session, hr_scope, payload.employee_number)
    page = await service.create_page(payload)
    return TrainingLedgerPageResponse(
        id=page.id,
        employee_number=page.employee_number,
        employee_name=page.employee_name,
        department=None,
        created_at=page.created_at,
        updated_at=page.updated_at,
    ).model_dump(mode="json")


def _generate_training_ledger_excel(
    employee: dict[str, Any], records: list[dict[str, Any]],
) -> BytesIO:
    """Generate training ledger Excel based on employee training ledger format."""
    wb = Workbook()
    ws = wb.active
    assert ws is not None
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
    person = await require_training_person(session, hr_scope, employee_number)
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


async def training_ledger_person(
    session: AsyncSession, hr_scope: HrAccessContext, employee_number: str,
) -> dict[str, Any]:
    """个人培训台账页的表头：与 Excel 导出同一份数据（培训人员名单），预览即所得。"""
    return await _training_ledger_header(session, hr_scope, employee_number)


async def export_training_ledger(
    session: AsyncSession,
    hr_scope: HrAccessContext,
    employee_number: str,
    ledger_service: TrainingLedgerService,
    source_types: frozenset[str] | None = None,
) -> tuple[BytesIO, dict[str, Any]]:
    """根据员工数据生成培训台账 Excel 内容（表头与页面预览同一份数据）。

    source_types（review 15）：SOP 台账这类按来源过滤的页面导出同一口径——不传导出全部来源。
    """
    employee_dict = await _training_ledger_header(session, hr_scope, employee_number)
    records, _ = await ledger_service.list_records(
        employee_number=employee_number,
        page=1,
        page_size=1000,
        sort_by="training_date",
        sort_order="asc",
        source_types=source_types,
    )
    record_dicts = [
        TrainingLedgerResponse.model_validate(r).model_dump(mode="json")
        for r in records
    ]

    buffer = _generate_training_ledger_excel(employee_dict, record_dicts)
    buffer.seek(0)
    return buffer, employee_dict


async def ledger_admin(
    session: AsyncSession,
    hr_scope: HrAccessContext,
    department: str | None,
    training_subject: str | None,
    date_from: date | None,
    date_to: date | None,
    page: int,
    page_size: int,
    source_types: frozenset[str] | None = None,
) -> tuple[list[dict[str, Any]], int]:
    """管理员培训台账总览：join 名单取部门与姓名，按数据范围收敛后分页。"""
    cols = (TrainingLedger.id, TrainingLedger.employee_number, TrainingRosterProfile.name.label("employee_name"), TrainingLedger.training_subject, TrainingLedger.training_date, TrainingLedger.training_method, TrainingLedger.trainer, TrainingLedger.assessment_result, TrainingRosterProfile.department)
    stmt = select(*cols).join(TrainingRosterProfile, TrainingLedger.employee_number == TrainingRosterProfile.employee_number).where(TrainingLedger.is_deleted == False, TrainingRosterProfile.is_deleted == False)  # noqa: E712
    if source_types is not None:
        stmt = stmt.where(TrainingLedger.source_type.in_(source_types))
    if hr_scope.is_unrestricted and department:
        stmt = stmt.where(TrainingRosterProfile.department == department)
    stmt = hr_scope.apply_list_scope(stmt, TrainingRosterProfile)
    if training_subject:
        stmt = stmt.where(TrainingLedger.training_subject.ilike(f"%{training_subject}%"))
    if date_from:
        stmt = stmt.where(TrainingLedger.training_date >= date_from)
    if date_to:
        stmt = stmt.where(TrainingLedger.training_date <= date_to)
    total = (await session.execute(select(func.count()).select_from(stmt.subquery()))).scalar() or 0
    rows = (await session.execute(stmt.order_by(TrainingLedger.training_date.desc()).offset((page-1)*page_size).limit(page_size))).all()
    data = [{"id":str(r[0]),"employee_number":r[1],"employee_name":r[2],"training_subject":r[3],"training_date":str(r[4]) if r[4] else None,"training_method":r[5],"trainer":r[6],"assessment_result":r[7],"department":r[8]} for r in rows]
    return data, total


async def ledger_admin_departments(
    session: AsyncSession, hr_scope: HrAccessContext,
    source_types: frozenset[str] | None = None,
) -> list[str]:
    """台账中的部门列表：受限角色的下拉框只给本部门/本人。"""
    stmt = (select(TrainingRosterProfile.department).select_from(TrainingLedger)
        .join(TrainingRosterProfile, TrainingLedger.employee_number == TrainingRosterProfile.employee_number)
        .where(TrainingLedger.is_deleted == False, TrainingRosterProfile.is_deleted == False))  # noqa: E712
    if source_types is not None:
        stmt = stmt.where(TrainingLedger.source_type.in_(source_types))
    # 数据范围受限角色的下拉框只给本部门/本人
    stmt = hr_scope.apply_list_scope(stmt, TrainingRosterProfile)
    r = (await session.execute(stmt.distinct().order_by(TrainingRosterProfile.department))).all()
    # 下拉顺序用培训系统的部门顺序
    return sort_training_departments(d[0] for d in r)


async def ledger_admin_subjects(
    session: AsyncSession, hr_scope: HrAccessContext, department: str | None,
    source_types: frozenset[str] | None = None,
) -> list[str]:
    """台账中的培训内容列表。"""
    stmt = (select(TrainingLedger.training_subject).select_from(TrainingLedger)
        .join(TrainingRosterProfile, TrainingLedger.employee_number == TrainingRosterProfile.employee_number)
        .where(TrainingLedger.is_deleted == False, TrainingRosterProfile.is_deleted == False))  # noqa: E712
    if source_types is not None:
        stmt = stmt.where(TrainingLedger.source_type.in_(source_types))
    if hr_scope.is_unrestricted and department:
        stmt = stmt.where(TrainingRosterProfile.department == department)
    stmt = hr_scope.apply_list_scope(stmt, TrainingRosterProfile)
    r = (await session.execute(stmt.distinct().order_by(TrainingLedger.training_subject))).all()
    return [s[0] for s in r if s[0]]


async def ledger_admin_stats(
    session: AsyncSession,
    hr_scope: HrAccessContext,
    department: str | None,
    training_subject: str | None,
    date_from: date | None,
    date_to: date | None,
    source_types: frozenset[str] | None = None,
) -> dict[str, Any]:
    """台账页顶部六张统计卡：总记录数、实到人数、合格 / 不合格人数、合格率、平均分。

    「实到」= 填了成绩的记录；合格 = 等级文字「合格 / 优秀」或分数 ≥ 合格线。合格率以填了成绩的
    记录为分母——没填成绩的不算不合格；平均分只算数字成绩，等级文字不参与。
    """
    base = select(TrainingLedger.assessment_result).select_from(TrainingLedger).join(TrainingRosterProfile, TrainingLedger.employee_number == TrainingRosterProfile.employee_number).where(TrainingLedger.is_deleted == False, TrainingRosterProfile.is_deleted == False)  # noqa: E712
    if source_types is not None:
        base = base.where(TrainingLedger.source_type.in_(source_types))
    if hr_scope.is_unrestricted and department:
        base = base.where(TrainingRosterProfile.department == department)
    base = hr_scope.apply_list_scope(base, TrainingRosterProfile)
    if training_subject:
        base = base.where(TrainingLedger.training_subject == training_subject)
    if date_from:
        base = base.where(TrainingLedger.training_date >= date_from)
    if date_to:
        base = base.where(TrainingLedger.training_date <= date_to)
    rows = (await session.execute(base)).all()
    assessed = [str(r[0]).strip() for r in rows if r[0] and str(r[0]).strip()]
    qualified = sum(_parse_score(v) >= QUALIFIED_SCORE for v in assessed)
    numeric = [n for v in assessed if (n := _numeric_score(v)) is not None]
    return {
        "total_count": len(rows),
        "assessed_count": len(assessed),
        "qualified_count": qualified,
        "unqualified_count": len(assessed) - qualified,
        "pass_rate": f"{qualified / len(assessed) * 100:.0f}%" if assessed else "0%",
        "avg_score": round(sum(numeric) / len(numeric), 1) if numeric else None,
    }


#: 合格线；等级文字按下面的分值折算后比较
QUALIFIED_SCORE = 80
_GRADE_SCORES = {
    "优秀": 90, "优": 90, "excellent": 90,
    "合格": 80, "qualified": 80, "pass": 80,
    "不合格": 0, "unqualified": 0, "fail": 0,
}


def _numeric_score(v: str) -> float | None:
    """成绩开头的数字（「85」「85分」「92.5」都算）；开头不是数字返回 None。"""
    matched = re.match(r"\d+(?:\.\d+)?", v)
    return float(matched.group()) if matched else None


def _parse_score(v: str | None) -> int:
    """成绩折成分数：等级文字按固定分值，数字取整数；没填或认不出的算 0。"""
    text = (v or "").strip()
    if text in _GRADE_SCORES:
        return _GRADE_SCORES[text]
    number = _numeric_score(text)
    return int(number) if number is not None else 0


async def existing_ledger_numbers(
    session: AsyncSession, training_date: date | None, subject: str | None, numbers: Iterable[str],
) -> set[str]:
    """同日期 + 同主题下台账里已经有的工号（厂级 / SOP 二级表写台账查重），一次 IN 查询查完。

    空工号不参与（名单上没工号的人写不了台账，调用方另行跳过）。
    """
    wanted = [n for n in numbers if n]
    if not wanted:
        return set()
    return set((await session.execute(
        select(TrainingLedger.employee_number).where(
            TrainingLedger.training_date == training_date,
            TrainingLedger.training_subject == subject,
            TrainingLedger.employee_number.in_(wanted),
            TrainingLedger.is_deleted.is_(False),
        )
    )).scalars().all())


async def check_existing_training_ledgers(
    session: AsyncSession,
    hr_scope: HrAccessContext,
    training_date: date,
    training_subject: str,
    employee_numbers: str,
) -> dict[str, list[str]]:
    """「添加到培训台账」事前查重（只读）。

    返回入参工号中，库里已有「同工号 + 同培训日期 + 同培训主题」未删除记录的那些工号；
    前端据此在确认框里提示并跳过这些人，不再对其发创建请求。
    数据范围与创建接口同口径（_ensure_ledger_employee_in_scope）：受限用户只拿到其可写人员的查重结果。
    """
    numbers = list(dict.fromkeys(n.strip() for n in employee_numbers.split(",") if n.strip()))
    if not numbers:
        return {"employee_numbers": []}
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
    return {"employee_numbers": existing}


async def get_training_ledger(
    session: AsyncSession,
    hr_scope: HrAccessContext,
    record_id: UUID,
    service: TrainingLedgerService,
) -> dict[str, Any]:
    """培训台账记录详情：先取记录再做数据范围校验。"""
    record = await service.get_record(record_id)
    await _ensure_ledger_access(record, hr_scope, session)
    return TrainingLedgerResponse.model_validate(record).model_dump(mode="json")


async def update_training_ledger(
    session: AsyncSession,
    hr_scope: HrAccessContext,
    record_id: UUID,
    payload: TrainingLedgerUpdate,
    service: TrainingLedgerService,
) -> dict[str, Any]:
    """更新培训台账记录：先取记录校验范围，再更新。"""
    record = await service.get_record(record_id)
    await _ensure_ledger_access(record, hr_scope, session)
    record = await service.update_record(record_id, payload)
    return TrainingLedgerResponse.model_validate(record).model_dump(mode="json")


async def delete_training_ledger(
    session: AsyncSession,
    hr_scope: HrAccessContext,
    record_id: UUID,
    service: TrainingLedgerService,
) -> None:
    """删除培训台账记录：先取记录校验范围，再删除。"""
    record = await service.get_record(record_id)
    await _ensure_ledger_access(record, hr_scope, session)
    await service.delete_record(record_id)
