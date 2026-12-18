"""劳动合同 HTTP 路由：档案列表 / 详情 / 录入 / 编辑 / 删除。

本 router 挂在 hr 模块路由下（require_hr_basic 门禁 + _HR_PATH_PERMISSIONS 映射）。
合同是电子档案：合同行不做状态流转，续签完成后由 HR 录入下一份合同并上传扫描件；
「合同状态」按到期日和续签记录现算，随台账行下发给 HR（续签的写操作见 renewal_routes）。
"""

import logging
from datetime import date
from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.exceptions import ForbiddenException
from app.core.response import paginated_response, success_response
from app.modules.hr import feishu_identity
from app.modules.hr.deps import HrAccessContext, require_hr_access
from app.modules.hr.labor_contract import archive_service, renewal, service
from app.modules.hr.labor_contract import repository as repo
from app.modules.hr.labor_contract.models import LaborContract
from app.modules.hr.models import Employee
from app.platform.audit.service import record_audit_log

logger = logging.getLogger(__name__)

router = APIRouter(tags=["HR-劳动合同"])

RESOURCE_TYPE = "hr_labor_contract"

#: 合同状态的取值（每人最新一份合同的现算结果，口径见 repository.contract_status_expr）
ContractStatus = Literal["normal", "renewing", "unrenewed", "terminated"]


# ─── 请求体 ───


class ContractCreateInput(BaseModel):
    employee_number: str = Field(..., max_length=32, description="工号")
    start_date: date = Field(..., description="合同起始日")
    end_date: date | None = Field(
        None, description="合同到期日；不传即无固定期限",
    )
    sign_date: date | None = Field(None, description="实际签订日（纸上没写或看不清可空）")
    seq_no: int | None = Field(
        None, ge=1, description="签订次数（缺省放进这位员工的合同时间线里推算，可人工指定）",
    )
    remark: str | None = Field(None, max_length=512)


class ContractUpdateInput(BaseModel):
    seq_no: int = Field(..., ge=1, description="签订次数")
    start_date: date = Field(..., description="合同起始日")
    end_date: date | None = Field(None, description="合同到期日；空即无固定期限")
    sign_date: date | None = Field(None, description="实际签订日")
    position: str | None = Field(None, max_length=64)
    remark: str | None = Field(None, max_length=512)


def _split_csv(raw: str | None) -> list[str] | None:
    """逗号分隔的筛选项 → 去空白的非空列表；没传或全为空返回 None（即不筛选）。"""
    if not raw:
        return None
    return [item.strip() for item in raw.split(",") if item.strip()] or None


# ─── 序列化 ───


def _contract_dict(c: LaborContract, *, is_latest: bool = False) -> dict[str, Any]:
    return {
        "id": str(c.id),
        "employee_number": c.employee_number,
        "name": c.name,
        "department": c.department,
        "position": c.position,
        "seq_no": c.seq_no,
        "seq_label": c.seq_label,
        "term_type": c.term_type,
        "term_label": c.term_label,
        "term_years": c.term_years,
        "start_date": c.start_date.isoformat() if c.start_date else None,
        "end_date": c.end_date.isoformat() if c.end_date else None,
        "sign_date": c.sign_date.isoformat() if c.sign_date else None,
        "origin": c.origin,
        "origin_label": c.origin_label,
        "source": LaborContract.SOURCE_CONTRACT,
        "source_label": LaborContract.SOURCE_LABELS[LaborContract.SOURCE_CONTRACT],
        "remark": c.remark,
        "archive_status": c.archive_status,
        "archive_status_label": LaborContract.ARCHIVE_LABELS.get(c.archive_status, c.archive_status),
        "archive_file_name": c.archive_file_name,
        "archive_uploaded_at": c.archive_uploaded_at.isoformat() if c.archive_uploaded_at else None,
        # 是不是这位员工签订次数最高的一份：到期提示只看最新的一份
        "is_latest": is_latest,
        "created_at": c.created_at.isoformat() if c.created_at else None,
        "updated_at": c.updated_at.isoformat() if c.updated_at else None,
    }


def _employee_archive_dict(e: Employee) -> dict[str, Any]:
    """员工档案合同期虚拟行：只读，没有合同 id / 扫描件，期限按档案起止日期归纳。"""
    start, end = e.contract_start_date, e.contract_end_date
    # 结束日期为空即无固定期限，与电子合同同一套归纳；没有起始日就归纳不出期限
    if start is not None:
        term_type, term_years = service.term_from_dates(start, end)
    else:
        term_type, term_years = LaborContract.TERM_FIXED, None
    return {
        "id": None,
        "employee_number": e.employee_number,
        "name": e.name,
        "department": e.department,
        "position": e.position,
        "seq_no": None,
        "seq_label": LaborContract.SOURCE_LABELS[LaborContract.SOURCE_EMPLOYEE_ARCHIVE],
        "term_type": term_type,
        "term_label": LaborContract.TERM_LABELS.get(term_type, term_type),
        "term_years": term_years,
        "start_date": start.isoformat() if start else None,
        "end_date": end.isoformat() if end else None,
        "sign_date": None,
        "origin": LaborContract.SOURCE_EMPLOYEE_ARCHIVE,
        "origin_label": "员工档案",
        "source": LaborContract.SOURCE_EMPLOYEE_ARCHIVE,
        "source_label": LaborContract.SOURCE_LABELS[LaborContract.SOURCE_EMPLOYEE_ARCHIVE],
        "remark": None,
        "archive_status": None,
        "archive_status_label": None,
        "archive_file_name": None,
        "archive_uploaded_at": None,
        "is_latest": True,
        "created_at": None,
        "updated_at": None,
    }


async def _ensure_in_scope(
    db: AsyncSession, ctx: HrAccessContext, contract: LaborContract,
) -> None:
    """单条合同的数据范围校验（调阅权限三级，需求归档规则第 8 条）。

    - 全量范围（HR）：全部合同
    - self_only（员工本人）：仅本人合同
    - 部门范围（部门负责人）：授权部门内在职人员的合同；离职人员合同归离职台账，仅 HR 可见
    """
    if ctx.is_unrestricted:
        return
    if ctx.data_scope == "self_only":
        if not ctx.employee_number or contract.employee_number != ctx.employee_number:
            raise ForbiddenException("数据范围限制：仅可访问本人合同")
        return
    ctx.ensure_can_access_department(contract.department)
    if await repo.is_departed(db, contract.employee_number):
        raise ForbiddenException("数据范围限制：离职人员合同仅限 HR 在离职台账查看")
    # 品种限定：同部门里只放开授权品种的人（review 1：此前只查部门，品种限定用户在合同上不生效）
    await ctx.ensure_person_visible(db, contract.employee_number)


def _scope_departments(ctx: HrAccessContext) -> frozenset[str] | None:
    """台账列表的部门过滤：None=不限（HR 全量），空集=无授权部门。"""
    if ctx.is_unrestricted:
        return None
    if ctx.data_scope == "self_only":
        return frozenset()
    return ctx.scoped_departments or (
        frozenset({ctx.department}) if ctx.department else frozenset()
    )


def _archive_caps(ctx: HrAccessContext, contract: LaborContract) -> dict[str, bool]:
    """归档相关能力随数据范围变化，由后端下发供前端控制入口显隐（把关仍在各端点）。"""
    return {
        "can_archive": ctx.is_unrestricted,
        "can_access_file": archive_service.can_access_file(ctx, contract),
    }


async def _can_manage_renewals(db: AsyncSession, ctx: HrAccessContext) -> bool:
    """续签写接口的完整口径：全量数据范围 + 「管理劳动合同」权限；只读 HR 不能办。"""
    if not ctx.is_unrestricted:
        return False
    from app.platform.permission.deps import get_user_permissions

    return "hr:contract:manage" in await get_user_permissions(str(ctx.user.id), db)


def _list_scope(
    ctx: HrAccessContext, department: str | None,
) -> tuple[str | None, frozenset[str] | None]:
    """列表查询的数据范围收敛，返回 (工号过滤, 部门集合)。

    self_only（员工本人）按工号收敛到本人合同；其余按授权部门（None=不限，空集=无授权部门）。
    """
    employee_number = ctx.employee_number if ctx.data_scope == "self_only" else None
    departments = None if employee_number else _scope_departments(ctx)
    if department:
        if departments is not None and department not in departments:
            raise ForbiddenException("数据范围限制：仅可查看授权部门")
        departments = frozenset({department})
    return employee_number, departments


# ─── 台账 ───


@router.get("/labor-contracts", summary="劳动合同档案（分页；支持姓名/工号、部门、到期窗口、合同状态筛选）")
async def list_contracts(
    keyword: str | None = Query(None, max_length=64, description="姓名/工号模糊"),
    expiring_days: int | None = Query(
        None, ge=1, le=365,
        description="只看每人最新一份合同里 N 天内到期的；不传看全部合同",
    ),
    status: ContractStatus | None = Query(
        None,
        description="按合同状态筛选（正常 / 续签中 / 未续签 / 终止），只出每人最新的一份；仅 HR",
    ),
    department: str | None = Query(None, max_length=64),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
    ctx: HrAccessContext = Depends(require_hr_access("hr:contract:read")),
) -> JSONResponse:
    # 合同状态带着续签的决定（比如终止），只给 HR 看：部门范围、员工本人不下发，也不能按它筛
    status_visible = ctx.is_unrestricted
    if status is not None and not status_visible:
        raise ForbiddenException("数据范围限制：按合同状态筛选仅限 HR（全量数据范围）")
    # 在职台账只放在职人员合同（两本台账不交叉），离职人员合同见离职台账「合同台账」页签
    employee_number, departments = _list_scope(ctx, department)
    total, refs = await repo.list_ledger_page(
        db,
        departments=departments,
        keyword=keyword,
        expiring_within_days=expiring_days,
        contract_status=status,
        employee_number=employee_number,
        visible_employee_numbers=ctx.visible_employee_numbers,
        restricted_departments=frozenset(ctx.scoped_varieties),
        scoped_departments=(
            None if ctx.is_unrestricted else frozenset(ctx.scoped_departments)
        ),
        offset=(page - 1) * page_size,
        limit=page_size,
    )
    contract_ids = [
        r.id for r in refs
        if r.source == LaborContract.SOURCE_CONTRACT and r.id is not None
    ]
    contracts = {
        c.id: c for c in await repo.list_by_ids(db, contract_ids)
    }
    employees = await repo.map_employees_by_numbers(db, [
        r.employee_number for r in refs
        if r.source == LaborContract.SOURCE_EMPLOYEE_ARCHIVE
    ])
    latest = await repo.max_seq_by_employee(db, [c.employee_number for c in contracts.values()])
    # 未结束的续签记录：状态标签的悬停说明和撤销按钮要用
    renewals = (
        await repo.map_open_renewals(db, [r.employee_number for r in refs])
        if status_visible else {}
    )
    # 员工飞书头像：按工号对齐通讯录同步的账号表，没对齐到的为空（前端回落姓名首字）
    avatars = await feishu_identity.load_feishu_profiles(db, [r.employee_number for r in refs])
    can_renew = await _can_manage_renewals(db, ctx)
    data: list[dict[str, Any]] = []
    for ref in refs:
        if ref.source == LaborContract.SOURCE_CONTRACT:
            contract = contracts.get(ref.id) if ref.id is not None else None
            if contract is None:
                continue
            row = _contract_dict(
                contract, is_latest=latest.get(contract.employee_number) == contract.seq_no,
            )
        else:
            employee = employees.get(ref.employee_number)
            if employee is None:
                continue
            row = _employee_archive_dict(employee)
        row["avatar_url"] = feishu_identity.avatar_url_of(avatars, ref.employee_number)
        # 合同状态是每位员工的，只挂在最新的一份上；历史合同行不给
        is_latest = bool(row["is_latest"])
        row["contract_status"] = ref.contract_status if status_visible and is_latest else None
        row["contract_status_label"] = (
            LaborContract.STATUS_LABELS[ref.contract_status]
            if status_visible and is_latest else None
        )
        open_renewal = renewals.get(ref.employee_number)
        row["renewal"] = (
            renewal.renewal_dict(open_renewal) if open_renewal is not None else None
        )
        row["can_renew"] = can_renew
        data.append(row)
    return paginated_response(
        data=data,
        total=total, page=page, page_size=page_size,
    )


@router.get("/labor-contracts/entry-preview", summary="录入预推：缺省签订次数、规则期限与到期日")
async def entry_preview(
    employee_number: str = Query(..., description="工号"),
    start_date: date = Query(..., description="合同起始日"),
    db: AsyncSession = Depends(get_db),
    ctx: HrAccessContext = Depends(require_hr_access("hr:contract:read")),
) -> JSONResponse:
    # 预推返回目标员工的司龄/合同份数：与详情路由同口径校验数据范围
    from app.modules.hr.labor_contract import repository as lc_repo

    employee = await lc_repo.get_employee(db, employee_number)
    if employee is None:
        from app.core.exceptions import NotFoundException

        raise NotFoundException("员工档案", f"工号 {employee_number}")
    ctx.ensure_can_access_employee(employee)
    await ctx.ensure_person_visible(db, employee.employee_number)
    return success_response(data=await service.preview_entry(
        db, employee_number=employee_number, start_date=start_date,
    ))


@router.post("/labor-contracts", summary="录入劳动合同（缺省次数放进合同时间线推算，期限按实际日期归纳）")
async def create_contract(
    payload: ContractCreateInput,
    db: AsyncSession = Depends(get_db),
    ctx: HrAccessContext = Depends(require_hr_access("hr:contract:manage")),
) -> JSONResponse:
    # 目标员工须在数据范围内（与更新/删除同口径，防跨部门代录合同）
    from app.modules.hr.labor_contract import repository as lc_repo

    employee = await lc_repo.get_employee(db, payload.employee_number)
    if employee is None:
        from app.core.exceptions import NotFoundException

        raise NotFoundException("员工档案", f"工号 {payload.employee_number}")
    ctx.ensure_can_access_employee(employee)
    await ctx.ensure_person_visible(db, employee.employee_number)
    contract = await service.create_contract(
        db,
        employee_number=payload.employee_number,
        start_date=payload.start_date,
        end_date=payload.end_date,
        sign_date=payload.sign_date,
        remark=payload.remark,
        seq_no=payload.seq_no,
        user_id=ctx.user.id,
    )
    await record_audit_log(
        db, action="hr.contract.create", user=ctx.user,
        resource_type=RESOURCE_TYPE, resource_id=contract.id,
        new_value={"employee_number": contract.employee_number, "seq_no": contract.seq_no},
    )
    return success_response(
        data=_contract_dict(contract, is_latest=await service.is_latest(db, contract)),
        message="已录入",
    )


@router.get("/labor-contracts/{contract_id}", summary="合同详情（含同一员工历次合同）")
async def get_contract(
    contract_id: UUID,
    db: AsyncSession = Depends(get_db),
    ctx: HrAccessContext = Depends(require_hr_access("hr:contract:read")),
) -> JSONResponse:
    contract = await service.get_or_404(db, contract_id)
    await _ensure_in_scope(db, ctx, contract)
    history = await service.contract_history(db, contract)
    latest = await repo.max_seq_by_employee(db, [contract.employee_number])
    is_latest = latest.get(contract.employee_number) == contract.seq_no
    data = _contract_dict(contract, is_latest=is_latest)
    data["avatar_url"] = feishu_identity.avatar_url_of(
        await feishu_identity.load_feishu_profiles(db, [contract.employee_number]),
        contract.employee_number,
    )
    data["history"] = [
        _contract_dict(c, is_latest=latest.get(c.employee_number) == c.seq_no)
        for c in history
    ]
    data.update(_archive_caps(ctx, contract))
    # 合同状态与续签记录只给 HR（全量数据范围）看，且只挂在最新的一份上
    status_visible = ctx.is_unrestricted and is_latest
    contract_status = (
        await repo.ledger_status_of(db, contract.employee_number) if status_visible else None
    )
    data["contract_status"] = contract_status
    data["contract_status_label"] = (
        LaborContract.STATUS_LABELS[contract_status] if contract_status else None
    )
    open_renewal = (
        await repo.open_renewal_for_employee(db, contract.employee_number)
        if status_visible else None
    )
    data["renewal"] = (
        renewal.renewal_dict(open_renewal) if open_renewal is not None else None
    )
    data["can_renew"] = await _can_manage_renewals(db, ctx)
    return success_response(data=data)


@router.put("/labor-contracts/{contract_id}", summary="编辑合同")
async def update_contract(
    contract_id: UUID,
    payload: ContractUpdateInput,
    db: AsyncSession = Depends(get_db),
    ctx: HrAccessContext = Depends(require_hr_access("hr:contract:manage")),
) -> JSONResponse:
    contract = await service.get_or_404(db, contract_id)
    await _ensure_in_scope(db, ctx, contract)
    contract = await service.update_contract(
        db, contract,
        seq_no=payload.seq_no,
        start_date=payload.start_date,
        end_date=payload.end_date,
        sign_date=payload.sign_date,
        position=payload.position,
        remark=payload.remark,
        user_id=ctx.user.id,
    )
    await record_audit_log(
        db, action="hr.contract.update", user=ctx.user,
        resource_type=RESOURCE_TYPE, resource_id=contract.id,
        new_value={"employee_number": contract.employee_number, "seq_no": contract.seq_no},
    )
    return success_response(
        data=_contract_dict(contract, is_latest=await service.is_latest(db, contract)),
        message="已保存",
    )


@router.delete("/labor-contracts/{contract_id}", summary="删除合同（软删，扫描件版本一并软删）")
async def delete_contract(
    contract_id: UUID,
    db: AsyncSession = Depends(get_db),
    ctx: HrAccessContext = Depends(require_hr_access("hr:contract:manage")),
) -> JSONResponse:
    contract = await service.get_or_404(db, contract_id)
    await _ensure_in_scope(db, ctx, contract)
    await service.delete_contract(db, contract, user_id=ctx.user.id)
    await record_audit_log(
        db, action="hr.contract.delete", user=ctx.user,
        resource_type=RESOURCE_TYPE, resource_id=contract.id,
        old_value={"employee_number": contract.employee_number, "seq_no": contract.seq_no},
    )
    return success_response(message="已删除")
