"""按姓名或工号在在岗员工里找人、解析飞书账号；档案异常标记的增删。

更正档案、确认班组级负责人、补正回填都要「把一个姓名变成账号」，逻辑只留这一份。
离职的同名者不参与：读员工时只取在岗的。
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.hr import public_api as hr
from app.modules.hr.public_api import HrEmployeeBrief, normalize_name
from app.modules.safety import repository
from app.modules.safety.constants import Issue, make_issue
from app.modules.safety.service.identity import IdentityResolver
from app.modules.safety.service.trainers import (
    find_person_by_name,
    index_employees_by_name,
    resolve_named_person,
)


class AccountLookup:
    """在在岗员工里找一个人并解析他的飞书账号；首次用到时才读员工与身份账号。"""

    def __init__(self, db: AsyncSession) -> None:
        self._db = db
        self._resolver = IdentityResolver([])
        self._by_name: dict[str, list[HrEmployeeBrief]] = {}
        self._employees: list[HrEmployeeBrief] = []
        self._loaded = False

    async def _load(self) -> None:
        if self._loaded:
            return
        self._employees = list(await hr.list_employees(self._db, statuses=hr.ACTIVE_STATUSES))
        self._resolver = IdentityResolver(await repository.load_identity_rows(self._db))
        self._by_name = index_employees_by_name(self._employees)
        self._loaded = True

    async def preload(self) -> None:
        """先把员工与身份账号读进来；之后换一个会话（或会话已关）也能继续查。"""
        await self._load()

    async def by_name(
        self, name: str | None, *, fallback_department: str | None
    ) -> str | None:
        """只凭姓名解析账号（同名者多时按部门挑）。"""
        if not name:
            return None
        await self._load()
        return resolve_named_person(
            self._resolver,
            self._by_name,
            name=name,
            fallback_department=fallback_department,
        )

    async def by_employee_number(self, employee_number: str | None) -> str | None:
        """只凭工号解析账号（精确，不受同名影响）；找不到或没有账号返回 None。"""
        if not employee_number:
            return None
        await self._load()
        employee = await self.find_employee(employee_number=employee_number)
        if employee is None:
            return None
        return self.account_of(employee)

    def namesakes_of(self, name: str | None) -> list[HrEmployeeBrief]:
        """在岗同名员工（收件人「同名不猜」的判断用）。"""
        if not name:
            return []
        wanted = normalize_name(name)
        return [
            employee
            for employee in self._employees
            if normalize_name(employee.name) == wanted
        ]

    async def find_employee(
        self,
        *,
        employee_number: str | None = None,
        name: str | None = None,
        department: str | None = None,
    ) -> HrEmployeeBrief | None:
        """按工号找在岗员工；没有工号就按姓名找（同名者多时取所在部门的那位）。"""
        await self._load()
        if employee_number:
            return next(
                (
                    employee
                    for employee in self._employees
                    if employee.employee_number == employee_number
                ),
                None,
            )
        if not name:
            return None
        return find_person_by_name(
            name, department=department, employees=self._employees
        )

    def account_of(self, employee: HrEmployeeBrief) -> str | None:
        """已确定的员工 → 飞书账号（按工号解析，最准）。"""
        return self._resolver.resolve(
            name=employee.name,
            department=employee.department,
            employee_numbers=[employee.employee_number],
        ).feishu_user_id


def refresh_issue(
    issues: list[dict[str, Any]],
    codes: Iterable[Issue | None],
    present: Issue | None,
    field: str,
) -> list[dict[str, Any]]:
    """把某一组异常标记换成当前应有的那一条（没有就移除）。"""
    code_values = {code.value for code in codes if code is not None}
    kept = [issue for issue in issues if issue.get("code") not in code_values]
    if present is not None:
        kept.append(make_issue(present, field))
    return kept
