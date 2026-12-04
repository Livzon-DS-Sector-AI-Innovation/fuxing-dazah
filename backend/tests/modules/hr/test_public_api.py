"""HR 只读公共接口（hr/public_api.py）。

供 safety 等模块按需取人事数据：按条件列员工、按工号取培训名单里的班组与
用工性质、按部门名取部门负责人。测试数据由本文件自造（随机工号前缀），
不依赖库里的真实员工。
"""

from __future__ import annotations

import uuid
from datetime import date

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.hr.models import Employee, TrainingRosterProfile
from app.modules.hr.public_api import (
    get_training_profiles,
    list_employees,
    normalize_department,
)

_HIRE_A = date(2026, 11, 3)
_HIRE_B = date(2026, 12, 1)


def _tag() -> str:
    return uuid.uuid4().hex[:8].upper()


async def _add_employee(
    db_session: AsyncSession,
    tag: str,
    index: int,
    *,
    department: str,
    status: str = "在职",
    hire_date: date = _HIRE_A,
    is_deleted: bool = False,
) -> str:
    number = f"M1T-{tag}-{index:02d}"
    db_session.add(
        Employee(
            employee_number=number,
            name=f"M1TEST-{tag}-{index:02d}",
            department=department,
            position="萃取操作工",
            status=status,
            hire_date=hire_date,
            direct_manager_name="M1TEST-某班长",
            is_deleted=is_deleted,
        )
    )
    await db_session.flush()
    return number


async def test_normalize_department_strips_whitespace_and_full_width_spaces() -> None:
    assert normalize_department("　一车间 ") == "一车间"
    assert normalize_department("生产   管理部") == "生产 管理部"
    assert normalize_department(None) == ""
    assert normalize_department("") == ""


async def test_list_employees_without_filters_returns_all_not_deleted(db_session: AsyncSession) -> None:
    tag = _tag()
    live = await _add_employee(db_session, tag, 1, department="一车间")
    other = await _add_employee(db_session, tag, 2, department="二车间", status="离职")
    deleted = await _add_employee(db_session, tag, 3, department="一车间", is_deleted=True)

    briefs = await list_employees(db_session)
    numbers = {b.employee_number for b in briefs}

    assert {live, other} <= numbers
    assert deleted not in numbers


async def test_list_employees_filters_by_status(db_session: AsyncSession) -> None:
    tag = _tag()
    active = await _add_employee(db_session, tag, 1, department="一车间", status="在职")
    probation = await _add_employee(db_session, tag, 2, department="一车间", status="试用期")
    left = await _add_employee(db_session, tag, 3, department="一车间", status="离职")
    pending = await _add_employee(db_session, tag, 4, department="一车间", status="待审批")

    briefs = await list_employees(db_session, statuses=("在职", "试用期"))
    numbers = {b.employee_number for b in briefs}

    assert {active, probation} <= numbers
    assert left not in numbers
    assert pending not in numbers


async def test_list_employees_filters_by_hire_date_lower_bound(db_session: AsyncSession) -> None:
    tag = _tag()
    earlier = await _add_employee(db_session, tag, 1, department="一车间", hire_date=_HIRE_A)
    on_boundary = await _add_employee(db_session, tag, 2, department="一车间", hire_date=_HIRE_B)

    briefs = await list_employees(db_session, hire_date_from=_HIRE_B)
    numbers = {b.employee_number for b in briefs}

    assert on_boundary in numbers
    assert earlier not in numbers


async def test_list_employees_matches_departments_after_normalization(db_session: AsyncSession) -> None:
    # 部门名带唯一前缀：共享库里可能有别人造的同名部门，精确断言只对本次造的行成立
    tag = _tag()
    dept_a = f"M1TEST-{tag}-一车间"
    dept_b = f"M1TEST-{tag}-二车间"
    messy = await _add_employee(db_session, tag, 1, department=f"　{dept_a} ")
    other = await _add_employee(db_session, tag, 2, department=dept_b)

    briefs = await list_employees(db_session, departments=[f" {dept_a}　"])

    assert [b.employee_number for b in briefs] == [messy]
    assert briefs[0].department == dept_a
    assert other not in {b.employee_number for b in briefs}


async def test_list_employees_brief_carries_fields_safety_needs(db_session: AsyncSession) -> None:
    tag = _tag()
    number = await _add_employee(db_session, tag, 1, department=" 一车间 ", status="试用期")

    brief = next(b for b in await list_employees(db_session) if b.employee_number == number)

    assert brief.name == f"M1TEST-{tag}-01"
    assert brief.department == "一车间"
    assert brief.position == "萃取操作工"
    assert brief.status == "试用期"
    assert brief.hire_date == _HIRE_A
    assert brief.direct_manager_name == "M1TEST-某班长"


async def test_get_training_profiles_returns_team_and_employment_type(db_session: AsyncSession) -> None:
    tag = _tag()
    number = await _add_employee(db_session, tag, 1, department="一车间")
    db_session.add(
        TrainingRosterProfile(
            employee_number=number,
            name=f"M1TEST-{tag}-01",
            department="一车间",
            position="萃取操作工",
            team="一班",
            status_category="劳务派遣",
        )
    )
    await db_session.flush()

    profiles = await get_training_profiles(db_session, [number, f"M1T-{tag}-NOPE"])

    assert profiles[number].team == "一班"
    assert profiles[number].status_category == "劳务派遣"
    assert f"M1T-{tag}-NOPE" not in profiles
