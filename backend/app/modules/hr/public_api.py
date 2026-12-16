"""人事模块的稳定只读公共接口。

其他模块（如 safety）需要人事数据时，只依赖本文件里的摘要与函数，不要直接
import 本模块的 models/service/repository。本文件只做读取，不写任何 HR 表。
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.hr.models import Employee, HrDepartment, TrainingRosterProfile

# 在岗员工状态：自动建档、培训师候选等都按这个口径取人
ACTIVE_STATUSES: tuple[str, ...] = ("在职", "试用期")

# 全角空格、不间断空格与普通空白一并按空白处理
_WHITESPACE_RE = re.compile(r"[\s\u3000\u00a0]+")


def normalize_department(value: str | None) -> str:
    """部门名归一：去首尾空白、全角空格转半角、连续空白合并为一个空格。"""
    if not value:
        return ""
    return _WHITESPACE_RE.sub(" ", value).strip()


def normalize_name(value: str | None) -> str:
    """姓名／岗位名归一：去首尾与多余空白。"""
    if not value:
        return ""
    return _WHITESPACE_RE.sub(" ", value).strip()


@dataclass(frozen=True, slots=True)
class HrEmployeeBrief:
    """员工摘要：只含跨模块需要的字段，部门与姓名已归一。"""

    employee_number: str
    name: str
    department: str
    position: str
    status: str
    hire_date: date
    direct_manager_name: str | None


@dataclass(frozen=True, slots=True)
class HrTrainingProfileBrief:
    """培训人员名单摘要：班组与用工性质只在这张表里，员工表没有。"""

    employee_number: str
    team: str | None
    status_category: str | None


@dataclass(frozen=True, slots=True)
class HrEmployeePersonalInfo:
    """员工个人信息（档案模板的格子）：导出时按工号实时读取，不在调用方落库。"""

    employee_number: str
    gender: str | None
    education: str | None
    phone: str | None


@dataclass(frozen=True, slots=True)
class HrDepartmentBrief:
    """部门摘要：部门负责人（转正审批第二级）与分管领导。"""

    name: str
    department_manager_name: str | None
    supervising_leader_name: str | None


def _employee_brief(row: Employee) -> HrEmployeeBrief:
    return HrEmployeeBrief(
        employee_number=(row.employee_number or "").strip(),
        name=normalize_name(row.name),
        department=normalize_department(row.department),
        position=normalize_name(row.position),
        status=row.status or "",
        hire_date=row.hire_date,
        direct_manager_name=normalize_name(row.direct_manager_name) or None,
    )


def _optional_text(value: str | None) -> str | None:
    return normalize_name(value) or None


async def list_employees(
    db: AsyncSession,
    *,
    statuses: Sequence[str] | None = None,
    hire_date_from: date | None = None,
    departments: Sequence[str] | None = None,
) -> list[HrEmployeeBrief]:
    """按条件列未删除员工；不带条件即全部（供算培训师候选等全量场景）。

    ``statuses`` 精确匹配员工状态；``hire_date_from`` 为入职日期下限（含）；
    ``departments`` 按归一后的部门名匹配。结果按入职日期、工号排序。
    """
    stmt = select(Employee).where(Employee.is_deleted.is_(False))
    if statuses:
        stmt = stmt.where(Employee.status.in_(statuses))
    if hire_date_from is not None:
        stmt = stmt.where(Employee.hire_date >= hire_date_from)
    stmt = stmt.order_by(Employee.hire_date, Employee.employee_number)
    briefs = [_employee_brief(row) for row in (await db.execute(stmt)).scalars().all()]
    if departments:
        wanted = {normalize_department(name) for name in departments}
        briefs = [brief for brief in briefs if brief.department in wanted]
    return briefs


async def get_active_employee(
    db: AsyncSession, employee_number: str
) -> HrEmployeeBrief | None:
    """按工号取一名在职员工（safety 工人端登录校验用）；找不到或不在职返回 None。

    精确匹配，不扫全表；工号先做去空白归一。
    """
    wanted = (employee_number or "").strip()
    if not wanted:
        return None
    row = (
        await db.execute(
            select(Employee).where(
                Employee.employee_number == wanted,
                Employee.is_deleted.is_(False),
                Employee.status.in_(ACTIVE_STATUSES),
            )
        )
    ).scalar_one_or_none()
    return _employee_brief(row) if row is not None else None


async def get_employee_personal_info(
    db: AsyncSession,
    employee_numbers: Sequence[str],
) -> dict[str, HrEmployeePersonalInfo]:
    """按工号批量取性别/学历/联系电话（档案模板的格子，M5）。

    只做读取；调用方（safety 按需导出）用完即弃，不落库、不写日志。查不到的
    工号不出现在结果里（导出件对应格子留空）。
    """
    numbers = [number.strip() for number in employee_numbers if number and number.strip()]
    if not numbers:
        return {}
    stmt = select(Employee).where(
        Employee.employee_number.in_(numbers),
        Employee.is_deleted.is_(False),
    )
    return {
        row.employee_number: HrEmployeePersonalInfo(
            employee_number=row.employee_number,
            gender=_optional_text(row.gender),
            education=_optional_text(row.education),
            phone=(row.phone or "").strip() or None,
        )
        for row in (await db.execute(stmt)).scalars().all()
    }


async def get_training_profiles(
    db: AsyncSession,
    employee_numbers: Sequence[str],
) -> dict[str, HrTrainingProfileBrief]:
    """按工号批量取培训名单里的班组与用工性质；查不到的工号不出现在结果里。"""
    numbers = [number.strip() for number in employee_numbers if number and number.strip()]
    if not numbers:
        return {}
    stmt = select(TrainingRosterProfile).where(
        TrainingRosterProfile.employee_number.in_(numbers),
        TrainingRosterProfile.is_deleted.is_(False),
    )
    rows = (await db.execute(stmt)).scalars().all()
    return {
        row.employee_number: HrTrainingProfileBrief(
            employee_number=row.employee_number,
            team=_optional_text(row.team),
            status_category=_optional_text(row.status_category),
        )
        for row in rows
    }


async def list_departments(db: AsyncSession) -> list[HrDepartmentBrief]:
    """列出全部未删除部门（按名称排序）。"""
    stmt = (
        select(HrDepartment)
        .where(HrDepartment.is_deleted.is_(False))
        .order_by(HrDepartment.name)
    )
    return [
        HrDepartmentBrief(
            name=normalize_department(row.name),
            department_manager_name=_optional_text(row.department_manager_name),
            supervising_leader_name=_optional_text(row.supervising_leader_name),
        )
        for row in (await db.execute(stmt)).scalars().all()
    ]


__all__ = [
    "ACTIVE_STATUSES",
    "HrDepartmentBrief",
    "HrEmployeeBrief",
    "HrEmployeePersonalInfo",
    "HrTrainingProfileBrief",
    "get_employee_personal_info",
    "get_training_profiles",
    "list_departments",
    "list_employees",
    "normalize_department",
    "normalize_name",
]
