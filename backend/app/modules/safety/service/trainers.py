"""培训师定位：岗位族与班组级培训师候选。

系统只给候选，人来定人——班组级培训负责人由分管安全员在确认卡里选（M2），
这里负责把候选算出来并存进档案。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from app.modules.hr.public_api import (
    ACTIVE_STATUSES,
    HrEmployeeBrief,
    normalize_department,
    normalize_name,
)
from app.modules.safety.service.identity import IdentityResolver

#: 岗位名末尾的工序后缀，剥掉后得到岗位族
POSITION_SUFFIXES: tuple[str, ...] = ("操作工", "主操", "班长", "工艺员", "技术员", "工")
LEADER_SUFFIX = "班长"

#: 候选的来源规则（写进档案，确认卡上展示）
SOURCE_LEADER = "同工序班长"
SOURCE_DIRECT_MANAGER = "直属上级"


def position_family(position: str) -> str:
    """去掉职位名末尾的工序后缀；都不匹配或剥完为空，职位名本身就是岗位族。"""
    text = normalize_name(position)
    for suffix in sorted(POSITION_SUFFIXES, key=len, reverse=True):
        if text.endswith(suffix) and len(text) > len(suffix):
            return text[: -len(suffix)]
    return text


@dataclass(frozen=True, slots=True)
class TrainerCandidate:
    """一位班组级培训师候选。直属上级重名或不在员工表时只有姓名。"""

    employee_number: str | None
    name: str
    position: str | None
    source_rule: str

    def as_dict(self) -> dict[str, str | None]:
        return {
            "employee_number": self.employee_number,
            "name": self.name,
            "position": self.position,
            "source_rule": self.source_rule,
        }


@dataclass(frozen=True, slots=True)
class TeamTrainerSuggestion:
    """候选列表。``manager_ambiguous`` 为真表示直属上级重名或查无此人，候选只有姓名。"""

    candidates: list[TrainerCandidate]
    manager_ambiguous: bool = False


def _is_active(employee: HrEmployeeBrief) -> bool:
    return employee.status in ACTIVE_STATUSES


def find_person_by_name(
    name: str,
    *,
    department: str | None,
    employees: Sequence[HrEmployeeBrief],
) -> HrEmployeeBrief | None:
    """按姓名在在岗员工里找一个人：全表唯一就取，多人时取所在部门的那位。"""
    wanted = normalize_name(name)
    matches = [e for e in employees if _is_active(e) and normalize_name(e.name) == wanted]
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1 and department is not None:
        wanted_department = normalize_department(department)
        same_department = [
            e for e in matches if e.department == wanted_department
        ]
        if len(same_department) == 1:
            return same_department[0]
    return None


def index_employees_by_name(
    employees: Sequence[HrEmployeeBrief],
) -> dict[str, list[HrEmployeeBrief]]:
    """按归一后的姓名建索引；同名的人归到同一个键下。"""
    index: dict[str, list[HrEmployeeBrief]] = {}
    for employee in employees:
        index.setdefault(normalize_name(employee.name), []).append(employee)
    return index


def resolve_named_person(
    resolver: IdentityResolver,
    by_name: Mapping[str, list[HrEmployeeBrief]],
    *,
    name: str,
    fallback_department: str | None,
) -> str | None:
    """按姓名解析一位培训师／经理的飞书账号：先在 HR 里找出同名者的工号，再走身份解析。

    同名者在 HR 里的部门唯一时，按他自己的部门做「姓名＋部门」匹配；
    否则退到 fallback_department（部门级培训师与部门经理通常和新员工同部门）。
    by_name 应只含在岗员工：离职的同名者不该抢走账号。
    """
    same_name = by_name.get(normalize_name(name), [])
    own_departments = {row.department for row in same_name}
    hint = next(iter(own_departments)) if len(own_departments) == 1 else fallback_department
    return resolver.resolve(
        name=name,
        department=hint,
        employee_numbers=[row.employee_number for row in same_name],
    ).feishu_user_id


def find_team_trainer_candidates(
    newcomer: HrEmployeeBrief,
    employees: Sequence[HrEmployeeBrief],
) -> TeamTrainerSuggestion:
    """给新员工算班组级培训师候选。

    规则（任务书 G.3）：剥掉职位名末尾后缀得岗位族，在同部门找职位名恰为
    「岗位族＋班长」的人；试用期班长也算，排除新员工本人；命中多人全部存；
    命中 0 人取直属上级作建议候选并标来源；仍没有就返回空（调用方标「未找到候选」）。
    新员工本人是班长时，排除自己后取到的就是同工序的其他班长。
    """
    target = position_family(newcomer.position) + LEADER_SUFFIX
    colleagues = [
        e
        for e in employees
        if _is_active(e)
        and e.department == newcomer.department
        and e.employee_number != newcomer.employee_number
    ]
    leaders = sorted(
        (c for c in colleagues if normalize_name(c.position) == target),
        key=lambda e: e.employee_number,
    )
    if leaders:
        return TeamTrainerSuggestion(
            [
                TrainerCandidate(c.employee_number, c.name, c.position, SOURCE_LEADER)
                for c in leaders
            ]
        )

    manager_name = normalize_name(newcomer.direct_manager_name)
    if not manager_name:
        return TeamTrainerSuggestion([])
    manager = find_person_by_name(
        manager_name, department=newcomer.department, employees=employees
    )
    candidate = TrainerCandidate(
        employee_number=manager.employee_number if manager is not None else None,
        name=manager_name,
        position=manager.position if manager is not None else None,
        source_rule=SOURCE_DIRECT_MANAGER,
    )
    return TeamTrainerSuggestion([candidate], manager_ambiguous=manager is None)
