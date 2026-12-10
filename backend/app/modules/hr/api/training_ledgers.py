"""培训台账路由：台账记录、个人台账页、导出、管理员总览与统计。"""

from datetime import date
from io import BytesIO
from typing import Any
from urllib.parse import quote
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse, StreamingResponse
from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, Side
from pydantic import BaseModel
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.exceptions import ForbiddenException
from app.core.response import paginated_response, success_response
from app.modules.hr.api._deps import (
    _require_training_person,
    get_training_ledger_service,
)
from app.modules.hr.deps import (
    HrAccessContext,
    _ensure_ledger_employee_in_scope,
    get_hr_scope,
)
from app.modules.hr.models import TrainingLedger
from app.modules.hr.schemas.training import (
    TrainingLedgerCreate,
    TrainingLedgerPageCreate,
    TrainingLedgerPageResponse,
    TrainingLedgerResponse,
    TrainingLedgerUpdate,
)
from app.modules.hr.service.training import (
    TrainingLedgerPageService,
    TrainingLedgerService,
)
from app.modules.hr.service.training_department_order import sort_training_departments
from app.shared.schemas import PageParams

router = APIRouter()


def get_training_ledger_page_service(
    session: AsyncSession = Depends(get_db),
) -> TrainingLedgerPageService:
    return TrainingLedgerPageService(session)


async def _ensure_ledger_access(
    record: TrainingLedger, hr_scope: HrAccessContext, session: AsyncSession,
) -> None:
    await _ensure_ledger_employee_in_scope(session, hr_scope, record.employee_number)


@router.get("/training-ledgers", summary="培训台账列表")
async def list_training_ledgers(
    employee_number: str | None = Query(None, description="工号筛选"),
    date_from: date | None = Query(None, description="培训日期起"),
    date_to: date | None = Query(None, description="培训日期止"),
    page_params: PageParams = Depends(),
    service: TrainingLedgerService = Depends(get_training_ledger_service),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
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
            OnboardingRecord.is_deleted == False, OnboardingRecord.is_employed == "否")  # noqa: E712
        stmt = (select(TrainingLedger)
            .join(TrainingRosterProfile, TrainingLedger.employee_number == TrainingRosterProfile.employee_number)
            .where(TrainingLedger.is_deleted == False, TrainingRosterProfile.is_deleted == False,  # noqa: E712
                   TrainingLedger.employee_number.not_in(departed_subq)))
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
) -> JSONResponse:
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
    return success_response(data={"updated": updated}, message=f"已更新 {updated} 条")


@router.get("/training-ledgers/pages", summary="已创建的培训台账页面列表")
async def list_training_ledger_pages(
    service: TrainingLedgerPageService = Depends(get_training_ledger_page_service),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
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
) -> JSONResponse:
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
) -> StreamingResponse:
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
async def ledger_admin(department: str | None = Query(None), training_subject: str | None = Query(None), date_from: date | None = Query(None), date_to: date | None = Query(None), page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=200), session: AsyncSession = Depends(get_db), hr_scope: HrAccessContext = Depends(get_hr_scope)) -> JSONResponse:
    from app.modules.hr.models import TrainingLedger, TrainingRosterProfile
    cols = (TrainingLedger.id, TrainingLedger.employee_number, TrainingRosterProfile.name.label("employee_name"), TrainingLedger.training_subject, TrainingLedger.training_date, TrainingLedger.training_method, TrainingLedger.trainer, TrainingLedger.assessment_result, TrainingRosterProfile.department)
    stmt = select(*cols).join(TrainingRosterProfile, TrainingLedger.employee_number == TrainingRosterProfile.employee_number).where(TrainingLedger.is_deleted == False, TrainingRosterProfile.is_deleted == False)  # noqa: E712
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
    return paginated_response(data=[{"id":str(r[0]),"employee_number":r[1],"employee_name":r[2],"training_subject":r[3],"training_date":str(r[4]) if r[4] else None,"training_method":r[5],"trainer":r[6],"assessment_result":r[7],"department":r[8]} for r in rows], page=page, page_size=page_size, total=total)


@router.get("/training-ledgers/admin/departments", summary="台账中的部门列表")
async def ledger_admin_departments(session: AsyncSession = Depends(get_db), hr_scope: HrAccessContext = Depends(get_hr_scope)) -> JSONResponse:
    from app.modules.hr.models import TrainingLedger, TrainingRosterProfile
    stmt = (select(TrainingRosterProfile.department).select_from(TrainingLedger)
        .join(TrainingRosterProfile, TrainingLedger.employee_number == TrainingRosterProfile.employee_number)
        .where(TrainingLedger.is_deleted == False, TrainingRosterProfile.is_deleted == False))  # noqa: E712
    # 数据范围受限角色的下拉框只给本部门/本人
    stmt = hr_scope.apply_list_scope(stmt, TrainingRosterProfile)
    r = (await session.execute(stmt.distinct().order_by(TrainingRosterProfile.department))).all()
    # 下拉顺序用培训系统的部门顺序
    return success_response(data=sort_training_departments(d[0] for d in r))


@router.get("/training-ledgers/admin/subjects", summary="台账中的培训内容列表")
async def ledger_admin_subjects(department: str | None = Query(None), session: AsyncSession = Depends(get_db), hr_scope: HrAccessContext = Depends(get_hr_scope)) -> JSONResponse:
    from app.modules.hr.models import TrainingLedger, TrainingRosterProfile
    stmt = (select(TrainingLedger.training_subject).select_from(TrainingLedger)
        .join(TrainingRosterProfile, TrainingLedger.employee_number == TrainingRosterProfile.employee_number)
        .where(TrainingLedger.is_deleted == False, TrainingRosterProfile.is_deleted == False))  # noqa: E712
    if hr_scope.is_unrestricted and department:
        stmt = stmt.where(TrainingRosterProfile.department == department)
    stmt = hr_scope.apply_list_scope(stmt, TrainingRosterProfile)
    r = (await session.execute(stmt.distinct().order_by(TrainingLedger.training_subject))).all()
    return success_response(data=[s[0] for s in r if s[0]])


@router.get("/training-ledgers/admin/stats", summary="培训台账统计")
async def ledger_admin_stats(department: str | None = Query(None), training_subject: str | None = Query(None), date_from: date | None = Query(None), date_to: date | None = Query(None), session: AsyncSession = Depends(get_db), hr_scope: HrAccessContext = Depends(get_hr_scope)) -> JSONResponse:
    from app.modules.hr.models import TrainingLedger, TrainingRosterProfile
    base = select(TrainingLedger.assessment_result).select_from(TrainingLedger).join(TrainingRosterProfile, TrainingLedger.employee_number == TrainingRosterProfile.employee_number).where(TrainingLedger.is_deleted == False, TrainingRosterProfile.is_deleted == False)  # noqa: E712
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
    total = len(rows)
    qualified = sum(1 for r in rows if r[0] and _parse_score(r[0]) >= 80)
    return success_response(data={"total": total, "qualified": qualified, "pass_rate": f"{qualified/max(total,1)*100:.0f}%" if total else "0%"})


def _parse_score(v: str | None) -> int:
    if not v:
        return 0
    text = str(v).strip()
    # 台账成绩是自由文本，等级文字与数字统一口径
    if text in ("优秀", "优", "excellent"):
        return 90
    if text in ("合格", "qualified", "pass"):
        return 80
    if text in ("不合格", "unqualified", "fail"):
        return 0
    try:
        return int(float(text))
    except (ValueError, TypeError):
        return 0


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


@router.get("/training-ledgers/{record_id}", summary="培训台账记录详情")
async def get_training_ledger(
    record_id: UUID,
    service: TrainingLedgerService = Depends(get_training_ledger_service),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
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
) -> JSONResponse:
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
) -> JSONResponse:
    record = await service.get_record(record_id)
    await _ensure_ledger_access(record, hr_scope, session)
    await service.delete_record(record_id)
    return success_response(message="培训台账记录删除成功")
