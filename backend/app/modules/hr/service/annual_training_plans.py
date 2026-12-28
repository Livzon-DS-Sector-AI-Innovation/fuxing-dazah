"""年度培训计划业务逻辑：上传、计划与明细、按内容标记完成、导出。"""

from datetime import date as dt_date
from io import BytesIO
from typing import Any
from uuid import UUID

from fastapi import HTTPException
from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from sqlalchemy import and_, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import ForbiddenException
from app.modules.hr.deps import HrAccessContext
from app.modules.hr.models import AnnualTrainingPlan, AnnualTrainingPlanItem
from app.modules.hr.schemas.annual_training_plans import CreatePlanItemBody
from app.modules.hr.schemas.training import (
    AnnualTrainingPlanCreate,
    AnnualTrainingPlanItemBatchUpdate,
    AnnualTrainingPlanItemResponse,
    AnnualTrainingPlanResponse,
    AnnualTrainingPlanUpdate,
)
from app.modules.hr.service.employee import EmployeeService
from app.modules.hr.service.factory_training import sync_linked_batch_from_plan_item
from app.modules.hr.service.training import (
    AnnualTrainingPlanItemService,
    AnnualTrainingPlanService,
)
from app.shared.schemas import PageParams


async def _ensure_annual_plan_in_scope(
    plan_id: UUID, hr_scope: HrAccessContext, session: AsyncSession, *,
    factory_access: str = "deny",
) -> None:
    """年度计划数据范围校验：受限用户仅可访问 厂级 / 自己上传 / 存量授权部门 的计划，越界 403。

    厂级计划是全厂性质的培训，对培训管理员开放，按 factory_access（deny / read / write）放开：
    read = 看得到（详情 / 明细 / 导出，与列表接口「厂级培训所有部门可见」一致）；
    write = 还能增删改明细（培训管理员要能在厂级里加培训，2026-12-10），须解析得出部门。
    计划本身的修改、删除不放开。此前详情和明细没放开，列表里点得进、页面却 403 空白。

    部门计划按上传人隔离（2026-12-14）：新上传/新建的计划 created_by 落上传人，
    受限用户仅可操作自己名下的（仅自己可见）；created_by 为空的存量老计划仍按授权部门可见，
    部署时已有数据不消失。
    """
    if hr_scope.is_unrestricted:
        return None
    row = (await session.execute(
        text("SELECT department, created_by FROM hr.annual_training_plans WHERE id = :id AND is_deleted = false"),
        {"id": plan_id},
    )).fetchone()
    if row is None:
        raise HTTPException(404, "年度培训计划不存在")
    department, created_by = row[0], row[1]
    if department == "厂级" and factory_access != "deny" and (
        factory_access == "read" or hr_scope.scoped_departments
    ):
        return None
    if created_by is not None and str(created_by) == str(hr_scope.user.id):
        return None
    if created_by is None and department in hr_scope.scoped_departments:
        return None
    raise HTTPException(403, f"数据范围限制：仅可操作自己上传或授权部门的计划（{department}）")


async def upload_annual_training_plan(
    hr_scope: HrAccessContext, content: bytes, service: EmployeeService,
    *, filename: str | None = None,
) -> tuple[dict[str, Any], str]:
    """按年度+部门把上传的年度计划分类为计划项；厂级行归入「厂级」计划，返回导入结果与厂级提示。

    支持 Excel（.xlsx）与两类 Word 表单（.doc / .docx，2026-12-25 起：部门计划 TEM.01.1101.004 /
    厂级实施表 TEM.01.1107.003），Word 由 annual_plan_word 摊平后走同一管线。

    受限用户整文件预检（仅授权部门的行、不含厂级行，品种限定按授权部门带的品种集校验，
    越权整份 422 拒绝），计划落到自己名下（created_by=上传人，仅自己可见）。
    上传结果里带上带到培训执行的结果：提示里报几项没同步过去，逐项原因（Excel 行号、哪一项、
    为什么）在 data.batch_sync.skipped 里——新日期晚于已登记的二级场次这类跳过，不提示的话
    上传的人完全不知道执行页还是旧值。
    """
    # frozenset → set：只做类型对齐，成员不变
    allowed: set[str] | None = None
    if not hr_scope.is_unrestricted:
        if not hr_scope.scoped_departments:
            raise ForbiddenException("数据范围限制：仅可访问本人相关数据")
        allowed = set(hr_scope.scoped_departments)
    result = await service.upload_annual_plan(
        content,
        allowed_departments=allowed,
        uploader_id=hr_scope.user.id,
        hr_scope=hr_scope,
        filename=filename,
        scoped_varieties=hr_scope.scoped_varieties or None,
    )
    # 「其中 N 条归入厂级」让上传的人一眼看出厂级行有没有被识别出来（受限用户的文件不含厂级行）
    factory_note = f"，其中 {result['factory_level']} 条归入厂级" if result.get('factory_level') else ""
    if result.get('moved_to_factory'):
        factory_note += f"（{result['moved_to_factory']} 条由主办部门计划挪入）"
    batch_sync = result.get("batch_sync") or {}
    if batch_sync.get("synced_rows"):
        factory_note += f"，{batch_sync['synced_rows']} 场培训的执行批次已按计划同步"
    skipped = batch_sync.get("skipped") or []
    if skipped:
        # 逐项原因（哪一行、哪一项、为什么）在 data.batch_sync.skipped 里，页面弹窗逐条列出；
        # 提示文案只报几项，免得被撑爆
        factory_note += f"；{len(skipped)} 项没同步到培训执行"
    return result, factory_note


async def _uploader_name_map(session: AsyncSession, user_ids: list[Any]) -> dict[Any, str]:
    """批量反查上传人姓名（identity.users），供卡片展示「上传人：X」。"""
    ids = list({u for u in user_ids if u is not None})
    if not ids:
        return {}
    rows = (await session.execute(
        text("SELECT id, name FROM identity.users WHERE id = ANY(:ids)"),
        {"ids": ids},
    )).fetchall()
    return {r[0]: r[1] for r in rows}


async def list_annual_training_plans(
    session: AsyncSession,
    hr_scope: HrAccessContext,
    year: int | None,
    department: str | None,
    page_params: PageParams,
    service: AnnualTrainingPlanService,
) -> tuple[list[dict[str, Any]], int]:
    """年度培训计划列表：受限用户可见 厂级 + 自己上传 + 存量（无上传人）授权部门计划，附带培训完成进度。"""
    visible_owner_id: UUID | None = None
    legacy_departments: set[str] | None = None
    if not hr_scope.is_unrestricted:
        if not hr_scope.scoped_departments:
            # 年度计划按部门归属，self_only 无对应数据
            raise ForbiddenException("数据范围限制：仅可访问本人相关数据")
        # 仅自己可见：新计划（有上传人）只看自己名下的；存量老计划（无上传人）按授权部门；
        # 「厂级」培训所有部门可见可操作
        visible_owner_id = hr_scope.user.id
        legacy_departments = set(hr_scope.scoped_departments)
        department = None
    plans, total = await service.list_plans(
        year=year,
        department=department,
        visible_owner_id=visible_owner_id,
        legacy_departments=legacy_departments,
        page=page_params.page,
        page_size=page_params.page_size,
    )
    # 批量查每个计划的培训完成进度
    plan_ids = [p.id for p in plans]
    progress_map: dict[str, str] = {}
    if plan_ids:
        rows = (await session.execute(
            text("SELECT plan_id, count(*) as total, sum(CASE WHEN tracking_status = '完成' THEN 1 ELSE 0 END) as done FROM hr.annual_training_plan_items WHERE plan_id = ANY(:pids) AND is_deleted = false GROUP BY plan_id"),
            {"pids": plan_ids},
        )).fetchall()
        progress_map = {str(r[0]): f"{int(r[2] or 0)}/{int(r[1])} 已完成" for r in rows}

    uploader_names = await _uploader_name_map(session, [p.created_by for p in plans])
    data = [
        {
            **AnnualTrainingPlanResponse.model_validate(p).model_dump(mode="json"),
            "training_progress": progress_map.get(str(p.id), ""),
            "uploader_name": uploader_names.get(p.created_by) if p.created_by else None,
        }
        for p in plans
    ]
    return data, total


async def create_annual_training_plan(
    hr_scope: HrAccessContext,
    payload: AnnualTrainingPlanCreate,
    service: AnnualTrainingPlanService,
) -> dict[str, Any]:
    """创建年度培训计划：受限用户仅可为本部门（或全员可见的「厂级」）建计划。"""
    # 数据范围：受限用户仅可为本部门（或全员可见的「厂级」）建计划；self_only 无部门数据可写
    hr_scope.ensure_dept_writable(
        [payload.department if payload.department != "厂级" else None]
    )
    plan = await service.create_plan(payload, created_by=hr_scope.user.id)
    return AnnualTrainingPlanResponse.model_validate(plan).model_dump(mode="json")


async def get_annual_training_plan(
    session: AsyncSession,
    hr_scope: HrAccessContext,
    plan_id: UUID,
    service: AnnualTrainingPlanService,
) -> dict[str, Any]:
    """年度培训计划详情：先做数据范围校验（厂级 read）。"""
    await _ensure_annual_plan_in_scope(plan_id, hr_scope, session, factory_access="read")
    plan = await service.get_plan(plan_id)
    return AnnualTrainingPlanResponse.model_validate(plan).model_dump(mode="json")


async def update_annual_training_plan(
    session: AsyncSession,
    hr_scope: HrAccessContext,
    plan_id: UUID,
    payload: AnnualTrainingPlanUpdate,
    service: AnnualTrainingPlanService,
) -> dict[str, Any]:
    """更新年度培训计划：先做数据范围校验（厂级不放开写）。"""
    await _ensure_annual_plan_in_scope(plan_id, hr_scope, session)
    # review 2：受限用户不能把计划部门改成「厂级」（绕过「厂级归全量管理员」），
    # 新部门也必须在授权范围内（此前只查计划现在的部门，不查要改成的部门）
    if not hr_scope.is_unrestricted and payload.department is not None:
        if payload.department == "厂级":
            raise ForbiddenException("数据范围限制：仅全量管理员可把计划设为厂级")
        if payload.department and payload.department not in hr_scope.scoped_departments:
            raise ForbiddenException(f"数据范围限制：您无权把计划改到部门 '{payload.department}'")
    plan = await service.update_plan(plan_id, payload)
    return AnnualTrainingPlanResponse.model_validate(plan).model_dump(mode="json")


async def delete_annual_training_plan(
    session: AsyncSession,
    hr_scope: HrAccessContext,
    plan_id: UUID,
    service: AnnualTrainingPlanService,
) -> None:
    """删除年度培训计划：先做数据范围校验（厂级不放开写）。"""
    await _ensure_annual_plan_in_scope(plan_id, hr_scope, session)
    await service.delete_plan(plan_id)


def _visible_plan_condition(hr_scope: HrAccessContext) -> tuple[str, dict[str, object]]:
    """受限用户看得到的计划的条件（调用方先确认解析得出授权部门）：厂级 + 自己上传
    （created_by=本人）+ 存量老计划（无上传人）按授权部门。返回 (SQL 片段, 绑定参数)。

    年度计划明细列表与「题库关联的计划明细必须在可见范围内」共用这一个口径，别各写一套。
    """
    legacy = sorted(hr_scope.scoped_departments)
    placeholders = ", ".join(f":dept_{i}" for i in range(len(legacy)))
    params: dict[str, object] = {"owner_uid": hr_scope.user.id}
    for i, d in enumerate(legacy):
        params[f"dept_{i}"] = d
    return (
        f"(p.department = '厂级' OR p.created_by = :owner_uid"
        f" OR (p.created_by IS NULL AND p.department IN ({placeholders})))"
    ), params


async def plan_item_in_scope(
    session: AsyncSession, hr_scope: HrAccessContext, item_id: UUID,
) -> bool:
    """这条年度计划明细在不在当前用户的可见范围内（口径同计划明细列表，见 _visible_plan_condition）。

    题库按 ID 关联计划明细时用它把关：下拉里只列得出看得见的，接口也得认同一本账，
    不能传别人的明细 ID 也收。受限又没有授权范围的（仅本人）一条都不可见。
    """
    if hr_scope.is_unrestricted:
        return True
    if not hr_scope.scoped_departments:
        return False
    visible_sql, params = _visible_plan_condition(hr_scope)
    row = (await session.execute(text(f"""
        SELECT 1 FROM hr.annual_training_plan_items i
        JOIN hr.annual_training_plans p ON i.plan_id = p.id
        WHERE i.id = :item_id AND i.is_deleted = false AND p.is_deleted = false
          AND {visible_sql}
    """), {"item_id": item_id, **params})).first()
    return row is not None


async def list_all_annual_plan_items(
    session: AsyncSession,
    hr_scope: HrAccessContext,
    year: int | None,
    department: str | None,
    keyword: str | None,
) -> list[dict[str, Any]]:
    """返回所有年度计划明细的扁平列表，关联部门信息，用于表格展示。

    受限用户可见范围与计划列表同口径：厂级 / 自己上传 / 存量（无上传人）授权部门计划。
    """
    conditions = ["i.is_deleted = false", "p.is_deleted = false"]
    params: dict[str, object] = {}
    if not hr_scope.is_unrestricted:
        if not hr_scope.scoped_departments:
            # 年度计划按部门归属，self_only 无对应数据
            raise ForbiddenException("数据范围限制：仅可访问本人相关数据")
        visible_sql, visible_params = _visible_plan_condition(hr_scope)
        conditions.append(visible_sql)
        params.update(visible_params)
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
               p.department, p.year, p.id as plan_id, u.name as uploader_name
        FROM hr.annual_training_plan_items i
        JOIN hr.annual_training_plans p ON i.plan_id = p.id
        LEFT JOIN identity.users u ON u.id = p.created_by
        WHERE {where}
        ORDER BY p.department, i.month
    """)
    rows = (await session.execute(sql, params)).all()

    return [
        {
            "id": str(r[0]), "month": r[1], "content_and_textbook": r[2],
            "target_audience": r[3], "position_and_count": r[4],
            "training_method": r[5], "duration_hours": r[6],
            "confirmer": r[7], "confirm_date": str(r[8]) if r[8] else None,
            "remarks": r[9], "tracking_status": r[10],
            "location": r[11], "assessment_method": r[12], "notes": r[13],
            "department": r[14], "year": r[15], "plan_id": str(r[16]),
            "uploader_name": r[17],
        }
        for r in rows
    ]


async def list_annual_training_plan_items(
    session: AsyncSession,
    hr_scope: HrAccessContext,
    plan_id: UUID,
    service: AnnualTrainingPlanItemService,
) -> list[dict[str, Any]]:
    """年度计划明细列表：先做数据范围校验（厂级 read）。"""
    await _ensure_annual_plan_in_scope(plan_id, hr_scope, session, factory_access="read")
    items = await service.list_items(plan_id)
    return [
        AnnualTrainingPlanItemResponse.model_validate(i).model_dump(mode="json")
        for i in items
    ]


async def create_annual_training_plan_item(
    session: AsyncSession,
    hr_scope: HrAccessContext,
    plan_id: UUID,
    payload: CreatePlanItemBody,
) -> dict[str, Any]:
    """新增年度计划明细：confirm_date 非法直接 400，不留脏值。"""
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
    return AnnualTrainingPlanItemResponse.model_validate(item).model_dump(mode="json")


async def delete_annual_training_plan_item(
    session: AsyncSession, hr_scope: HrAccessContext, plan_id: UUID, item_id: UUID,
) -> None:
    """软删除一条年度计划明细。"""
    await _ensure_annual_plan_in_scope(plan_id, hr_scope, session, factory_access="write")
    item = (await session.execute(
        select(AnnualTrainingPlanItem).where(
            AnnualTrainingPlanItem.id == item_id,
            AnnualTrainingPlanItem.plan_id == plan_id,
            AnnualTrainingPlanItem.is_deleted == False,  # noqa: E712
        )
    )).scalar_one_or_none()
    if not item:
        raise HTTPException(404, "明细不存在")
    # 软删除计划明细；员工的培训台账是历史记录，不做任何级联删除
    item.is_deleted = True
    await session.flush()


async def batch_update_annual_training_plan_items(
    session: AsyncSession,
    hr_scope: HrAccessContext,
    plan_id: UUID,
    payload: AnnualTrainingPlanItemBatchUpdate,
    service: AnnualTrainingPlanItemService,
) -> list[dict[str, Any]]:
    """批量更新年度计划明细：先做数据范围校验（厂级 write）。"""
    await _ensure_annual_plan_in_scope(plan_id, hr_scope, session, factory_access="write")
    items = await service.batch_update_items(plan_id, payload)
    return [
        AnnualTrainingPlanItemResponse.model_validate(i).model_dump(mode="json")
        for i in items
    ]


async def update_annual_training_plan_item(
    session: AsyncSession,
    hr_scope: HrAccessContext,
    plan_id: UUID,
    item_id: UUID,
    payload: CreatePlanItemBody,
) -> dict[str, Any]:
    """修改一条年度计划明细：整行回传，显式传 null 即清空该字段，非法日期 400。"""
    await _ensure_annual_plan_in_scope(plan_id, hr_scope, session, factory_access="write")
    item = (await session.execute(
        select(AnnualTrainingPlanItem).where(
            AnnualTrainingPlanItem.id == item_id,
            AnnualTrainingPlanItem.plan_id == plan_id,
            AnnualTrainingPlanItem.is_deleted == False,  # noqa: E712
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
    data = AnnualTrainingPlanItemResponse.model_validate(item).model_dump(mode="json")
    # 厂级明细已发起培训执行的：培训主题 / 一级培训日期 / 授课人 一律按这次保存后的明细，
    # 改了哪些、哪些没带过去（及原因）回给页面提示；没发起过执行就没有这一项
    batch_sync = await sync_linked_batch_from_plan_item(session, item, hr_scope)
    if batch_sync is not None:
        data["batch_sync"] = batch_sync
    return data


def _generate_annual_plan_excel(plan: dict[str, Any], items: list[dict[str, Any]]) -> BytesIO:
    """Generate annual training plan Excel based on 7.7 template format."""
    wb = Workbook()
    ws = wb.active
    assert ws is not None  # 新建工作簿必有活动表，仅供类型收窄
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


async def complete_plan_by_content(
    session: AsyncSession, hr_scope: HrAccessContext, payload: dict[str, Any] | None,
) -> int:
    """根据培训内容标记匹配的年度计划明细为已完成（受限用户仅其授权部门），返回条数。"""
    content = payload.get("content", "") if payload else ""
    if not content:
        raise HTTPException(400, "缺少培训内容")
    stmt = (
        select(AnnualTrainingPlanItem)
        .join(AnnualTrainingPlan, AnnualTrainingPlanItem.plan_id == AnnualTrainingPlan.id)
        .where(
            AnnualTrainingPlanItem.content_and_textbook == content,
            AnnualTrainingPlanItem.is_deleted == False,  # noqa: E712
            AnnualTrainingPlan.is_deleted == False,  # noqa: E712
        )
    )
    if not hr_scope.is_unrestricted:
        if not hr_scope.scoped_departments:
            raise HTTPException(403, "数据范围限制：仅可访问本人相关数据")
        # 与列表同口径：厂级 + 自己上传 + 存量（无上传人）授权部门
        stmt = stmt.where(or_(
            AnnualTrainingPlan.department == "厂级",
            AnnualTrainingPlan.created_by == hr_scope.user.id,
            and_(
                AnnualTrainingPlan.created_by.is_(None),
                AnnualTrainingPlan.department.in_(hr_scope.scoped_departments),
            ),
        ))
    items = (await session.execute(stmt)).scalars().all()
    for item in items:
        item.tracking_status = "完成"
    await session.flush()
    return len(items)


async def export_annual_training_plan(
    session: AsyncSession,
    hr_scope: HrAccessContext,
    plan_id: UUID,
    plan_service: AnnualTrainingPlanService,
    item_service: AnnualTrainingPlanItemService,
) -> tuple[BytesIO, AnnualTrainingPlan]:
    """根据年度计划数据生成 Excel 内容（7.7年度培训计划格式）。"""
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
    return buffer, plan
