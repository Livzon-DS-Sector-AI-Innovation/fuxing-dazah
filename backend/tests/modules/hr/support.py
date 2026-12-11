"""HR 测试共享工厂（非夹具）：造员工、受限数据范围覆写、临时切换权限码。

各测试文件不要重复实现这些工具。随机值统一用 conftest 的 ``_rand``。
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from contextlib import AbstractContextManager
from datetime import date
from typing import Any
from unittest.mock import patch

from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.hr.deps import HrAccessContext, get_hr_scope
from app.modules.hr.models import Employee
from app.modules.hr.schemas import EmployeeCreate
from app.modules.hr.service import EmployeeService
from app.platform.identity.models import User
from tests.modules.hr.conftest import _rand


def as_role(perms: set[str]) -> AbstractContextManager[Any]:
    """把当前用户临时换成只有这些权限码的角色（with 内生效）。"""

    async def _perms(user_id: str, db: object) -> set[str]:
        return set(perms)

    return patch("app.platform.permission.deps.get_user_permissions", new=_perms)


async def make_employee(
    db: AsyncSession,
    *,
    employee_number: str | None = None,
    name: str = "测试员工",
    department: str = "测试部",
    position: str = "工程师",
    hire_date: date | None = None,
) -> Employee:
    """经 EmployeeService 创建一个员工并返回。

    走真实 service：会连带创建入职台账记录、培训台账页，并进入培训人员名单。
    """
    return await EmployeeService(db).create_employee(
        EmployeeCreate(
            employee_number=employee_number or _rand("EMP"),
            name=name,
            department=department,
            position=position,
            hire_date=hire_date or date.today(),
        )
    )


def scoped_override(
    test_user: User,
    departments: frozenset[str] = frozenset(),
    *,
    data_scope: str = "department",
) -> Callable[[], Awaitable[HrAccessContext]]:
    """生成 get_hr_scope 的覆写函数：把数据范围收敛到给定部门集合。

    仅本人范围传 data_scope="self_only"；部门范围下 department 取集合里第一个部门。
    """
    async def _override() -> HrAccessContext:
        return HrAccessContext(
            user=test_user,
            data_scope=data_scope,
            department=next(iter(departments)) if departments else None,
            employee_number=test_user.employee_no,
            scoped_departments=departments,
        )

    return _override


def use_scope(
    app: FastAPI,
    test_user: User,
    departments: frozenset[str] = frozenset(),
    *,
    data_scope: str = "department",
) -> None:
    """在当前测试内把 get_hr_scope 覆写为受限范围。

    client 夹具 teardown 会统一清理 dependency_overrides，用例自己不用还原。
    """
    app.dependency_overrides[get_hr_scope] = scoped_override(
        test_user, departments, data_scope=data_scope
    )
