"""飞书身份解析：把 HR 里的人对到飞书 user_id。

触达统一用 feishu_user_id（租户内稳定、跨应用可用）；hr.employees.feishu_open_id
是员工同步那个应用的作用域，不能跨应用用。解析只读 identity.users，在内存里完成。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from app.modules.hr.public_api import normalize_department, normalize_name

METHOD_EMPLOYEE_NUMBER = "employee_number"
METHOD_NAME_DEPARTMENT = "name_department"
METHOD_UNRESOLVED = "unresolved"


@dataclass(frozen=True, slots=True)
class IdentityRow:
    """identity.users 的一行投影：只取解析需要的列。"""

    feishu_user_id: str
    name: str
    employee_number: str | None
    department: str | None


@dataclass(frozen=True, slots=True)
class ResolvedIdentity:
    """解析结果：``method`` 记录用哪一级对上的，未解析时 feishu_user_id 为空。"""

    feishu_user_id: str | None
    method: str


class IdentityResolver:
    """三级解析：① 工号 ② 姓名＋部门 ③ 未解析。

    ``employee_numbers`` 是这个人在 HR 里的工号集合——本人只有一个；按姓名找
    培训师时同名者可能多个，此时先用工号对，对出多个再按所在部门收窄。
    """

    def __init__(self, rows: Sequence[IdentityRow]) -> None:
        self._by_number: dict[str, list[IdentityRow]] = {}
        self._by_name_department: dict[tuple[str, str], list[IdentityRow]] = {}
        for row in rows:
            number = (row.employee_number or "").strip()
            if number:
                self._by_number.setdefault(number, []).append(row)
            name = normalize_name(row.name)
            department = normalize_department(row.department)
            if name and department:
                self._by_name_department.setdefault((name, department), []).append(row)

    def resolve(
        self,
        *,
        name: str,
        department: str | None = None,
        employee_numbers: Sequence[str] = (),
    ) -> ResolvedIdentity:
        wanted_department = normalize_department(department) or None
        wanted_name = normalize_name(name)

        # ① 工号：对出的账号唯一才算；同名多人的工号都有账号时按部门收窄
        matches = [
            row
            for number in employee_numbers
            for row in self._by_number.get(number.strip(), ())
        ]
        user_ids = {row.feishu_user_id for row in matches}
        if len(user_ids) == 1:
            return ResolvedIdentity(user_ids.pop(), METHOD_EMPLOYEE_NUMBER)
        if len(user_ids) > 1 and wanted_department is not None:
            narrowed = {
                row.feishu_user_id
                for row in matches
                if normalize_department(row.department) == wanted_department
            }
            if len(narrowed) == 1:
                return ResolvedIdentity(narrowed.pop(), METHOD_EMPLOYEE_NUMBER)

        # ② 姓名＋部门：必须唯一。没有部门线索时不做纯姓名匹配，同名太多不可靠
        if wanted_department is not None and wanted_name:
            rows = self._by_name_department.get((wanted_name, wanted_department), ())
            user_ids = {row.feishu_user_id for row in rows}
            if len(user_ids) == 1:
                return ResolvedIdentity(user_ids.pop(), METHOD_NAME_DEPARTMENT)

        # ③ 未解析：留空，建档不因此失败，由调用方标「未解析」
        return ResolvedIdentity(None, METHOD_UNRESOLVED)
