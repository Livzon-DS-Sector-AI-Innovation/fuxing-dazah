"""单人建档：按 HR 数据与各配置算出一份档案应有什么，再落库。

``plan_archive`` 是纯计算（不连库），便于逐项验证；``create_archive`` 负责写入
档案主表、三行级次进度与最初的发卡出口行。数据入档即固定：之后的修改只能走更正并留痕。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.hr.public_api import (
    HrDepartmentBrief,
    HrEmployeeBrief,
    HrTrainingProfileBrief,
)
from app.modules.safety.constants import (
    ARCHIVE_NO_SEPARATOR,
    LEVEL_ORDER,
    LEVEL_PENDING_CONFIRM,
    LEVEL_REQUIRED_HOURS,
    STATUS_PENDING_START,
    Issue,
    Level,
    make_issue,
)
from app.modules.safety.models import (
    TrainingArchive,
    TrainingContentItem,
    TrainingLevelProgress,
)
from app.modules.safety.service import learn_auto_assign, resp_onboarding
from app.modules.safety.service.identity import IdentityResolver
from app.modules.safety.service.outbox import queue_initial_cards
from app.modules.safety.service.schedule_flow import initial_scheduled_dates
from app.modules.safety.service.trainers import (
    SOURCE_DIRECT_MANAGER,
    TeamTrainerSuggestion,
    find_team_trainer_candidates,
    index_employees_by_name,
    resolve_named_person,
)

type IssueDict = dict[str, str | None]


def make_archive_no(hire_date: date, employee_number: str) -> str:
    """档案编号＝入职年份-工号（由 HR 数据决定，与扫描时间无关）。"""
    return f"{hire_date.year}{ARCHIVE_NO_SEPARATOR}{employee_number}"


@dataclass(frozen=True, slots=True)
class ContentSnapshot:
    """某一级培训内容清单的快照。"""

    version: str | None
    items: tuple[dict[str, object], ...]


def latest_content(items: Sequence[TrainingContentItem]) -> dict[Level, ContentSnapshot]:
    """把清单条目按级次归并成快照：每级取版本号最大的那一版。"""
    by_level: dict[str, dict[str, list[TrainingContentItem]]] = {}
    for item in items:
        by_level.setdefault(item.level_code, {}).setdefault(item.version, []).append(item)

    result: dict[Level, ContentSnapshot] = {}
    for level in Level:
        versions = by_level.get(level.value)
        if not versions:
            continue
        latest = max(versions)
        ordered = sorted(versions[latest], key=lambda item: item.item_no)
        result[level] = ContentSnapshot(
            version=latest,
            items=tuple({"item_no": item.item_no, "text": item.text} for item in ordered),
        )
    return result


@dataclass(frozen=True, slots=True)
class PersonRef:
    """档案里引用的一个人：姓名＋解析到的飞书 user_id。"""

    name: str | None
    feishu_user_id: str | None = None


@dataclass(slots=True)
class ArchivePlan:
    """一名新员工的档案应有什么（档案主表各列＋异常标记＋候选＋内容快照）。"""

    archive_no: str
    employee_number: str
    name: str
    department: str
    position: str
    hire_date: date
    team: str | None
    employment_type: str | None
    feishu_user_id: str | None
    company_trainer: PersonRef
    department_trainer: PersonRef
    department_manager: PersonRef
    issues: list[IssueDict] = field(default_factory=list)
    team_suggestion: TeamTrainerSuggestion = field(
        default_factory=lambda: TeamTrainerSuggestion([])
    )
    content: Mapping[Level, ContentSnapshot] = field(default_factory=dict)

    def archive_columns(self) -> dict[str, object]:
        """写入档案主表的列（不含级次进度）。"""
        return {
            "archive_no": self.archive_no,
            "employee_number": self.employee_number,
            "name": self.name,
            "department": self.department,
            "position": self.position,
            "hire_date": self.hire_date,
            "team": self.team,
            "employment_type": self.employment_type,
            "feishu_user_id": self.feishu_user_id,
            "company_trainer_name": self.company_trainer.name,
            "company_trainer_feishu_user_id": self.company_trainer.feishu_user_id,
            "department_trainer_name": self.department_trainer.name,
            "department_trainer_feishu_user_id": self.department_trainer.feishu_user_id,
            "department_manager_name": self.department_manager.name,
            "department_manager_feishu_user_id": self.department_manager.feishu_user_id,
            "current_level": Level.COMPANY.value,
            "overall_status": STATUS_PENDING_START,
            "issues": list(self.issues) or None,
        }


def _team_issue(suggestion: TeamTrainerSuggestion) -> Issue | None:
    if not suggestion.candidates:
        return Issue.TEAM_CANDIDATES_NOT_FOUND
    if suggestion.candidates[0].source_rule == SOURCE_DIRECT_MANAGER:
        return Issue.TEAM_CANDIDATE_FALLBACK_MANAGER
    return None


def plan_archive(
    employee: HrEmployeeBrief,
    *,
    profile: HrTrainingProfileBrief | None,
    hr_department: HrDepartmentBrief | None,
    safety_officer_name: str | None,
    company_trainer_name: str | None,
    default_officer_name: str | None,
    employees: Sequence[HrEmployeeBrief],
    resolver: IdentityResolver,
    content: Mapping[Level, ContentSnapshot],
) -> ArchivePlan:
    """算出一名新员工的档案：关键信息、三位培训师与部门经理、候选、异常标记。

    候选算法与身份解析不在这里实现（见 trainers / identity），这里只做编排：
    任何一项缺失或解析不到都只记异常标记，不让建档失败。
    部门没配分管安全员时由默认分管安全员（default_officer_name）代行，流程不停，
    同时标「代行」提醒安环科补配置；默认也没配才留空标「待补正」。
    employees 应只含在岗员工：离职的同名者会干扰培训师／经理的账号解析。
    """
    issues: list[IssueDict] = []
    by_name = index_employees_by_name(employees)

    employee_identity = resolver.resolve(
        name=employee.name,
        department=employee.department,
        employee_numbers=[employee.employee_number],
    )
    if employee_identity.feishu_user_id is None:
        issues.append(make_issue(Issue.EMPLOYEE_FEISHU_UNRESOLVED, "feishu_user_id"))

    def _person(
        name: str | None,
        *,
        missing_issue: Issue,
        unresolved_issue: Issue,
        name_field: str,
        fallback_department: str | None,
    ) -> PersonRef:
        """定位一位培训师／经理并解析其飞书账号。"""
        if not name:
            issues.append(make_issue(missing_issue, name_field))
            return PersonRef(None)
        feishu_user_id = resolve_named_person(
            resolver, by_name, name=name, fallback_department=fallback_department
        )
        if feishu_user_id is None:
            issues.append(make_issue(unresolved_issue, name_field))
        return PersonRef(name, feishu_user_id)

    company_trainer = _person(
        company_trainer_name,
        missing_issue=Issue.COMPANY_TRAINER_UNSET,
        unresolved_issue=Issue.COMPANY_TRAINER_FEISHU_UNRESOLVED,
        name_field="company_trainer_name",
        fallback_department=None,
    )
    # 没配安全员的部门由默认分管安全员代行，流程不停，同时提醒安环科补配置
    officer_name = safety_officer_name
    if officer_name is None and default_officer_name:
        issues.append(
            make_issue(Issue.DEPT_OFFICER_DELEGATED, "department_trainer_name")
        )
        officer_name = default_officer_name
    department_trainer = _person(
        officer_name,
        missing_issue=Issue.DEPT_OFFICER_MISSING,
        unresolved_issue=Issue.DEPT_OFFICER_FEISHU_UNRESOLVED,
        name_field="department_trainer_name",
        # 代行的人是公司层面的，不在新员工的部门里，没有部门线索可给
        fallback_department=(employee.department if safety_officer_name is not None else None),
    )
    department_manager = _person(
        hr_department.department_manager_name if hr_department is not None else None,
        missing_issue=Issue.DEPT_MANAGER_MISSING,
        unresolved_issue=Issue.DEPT_MANAGER_FEISHU_UNRESOLVED,
        name_field="department_manager_name",
        fallback_department=employee.department,
    )

    suggestion = find_team_trainer_candidates(employee, employees)
    team_issue = _team_issue(suggestion)
    if team_issue is not None:
        issues.append(make_issue(team_issue, "trainer_candidates"))
    if suggestion.manager_ambiguous:
        issues.append(make_issue(Issue.DIRECT_MANAGER_AMBIGUOUS, "trainer_candidates"))

    return ArchivePlan(
        archive_no=make_archive_no(employee.hire_date, employee.employee_number),
        employee_number=employee.employee_number,
        name=employee.name,
        department=employee.department,
        position=employee.position,
        hire_date=employee.hire_date,
        team=profile.team if profile is not None else None,
        employment_type=profile.status_category if profile is not None else None,
        feishu_user_id=employee_identity.feishu_user_id,
        company_trainer=company_trainer,
        department_trainer=department_trainer,
        department_manager=department_manager,
        issues=issues,
        team_suggestion=suggestion,
        content=content,
    )


async def create_archive(db: AsyncSession, plan: ArchivePlan) -> TrainingArchive:
    """写入一名新员工的档案、三行级次进度，并把最初的两张卡排进发卡出口表
    （欢迎卡、公司级确定培训时间卡）。不提交事务。

    M6：建档即按入职日预选三级培训日（存选中的天集合），级次直接置「待确认时间」。
    INSERT 后 flush 即可：PostgreSQL 方言的 INSERT 带 RETURNING，id 与时间戳自动回填。
    """
    archive = TrainingArchive(**plan.archive_columns())
    db.add(archive)
    await db.flush()

    scheduled = initial_scheduled_dates(plan.hire_date)
    for level in LEVEL_ORDER:
        snapshot = plan.content.get(level)
        is_team = level is Level.TEAM
        db.add(
            TrainingLevelProgress(
                archive_id=archive.id,
                level_code=level.value,
                level_status=LEVEL_PENDING_CONFIRM,
                required_hours=LEVEL_REQUIRED_HOURS[level],
                scheduled_dates=scheduled[level.value],
                training_content_version=snapshot.version if snapshot else None,
                training_content_snapshot=(
                    [dict(item) for item in snapshot.items] if snapshot else None
                ),
                trainer_candidates=(
                    [candidate.as_dict() for candidate in plan.team_suggestion.candidates]
                    if is_team
                    else None
                ),
            )
        )
    await db.flush()
    await queue_initial_cards(db, archive)
    # L3-01：建档完成即指派公司级（含通用）的线上必修课（同一事务；开关关着不动）
    await learn_auto_assign.auto_assign_for_level(
        db, archive=archive, level_code=Level.COMPANY.value
    )
    # R1（设计文档 §5.10）：建档完成即给新员工补签责任书（同一事务；开关关着零动作，
    # 钩子失败只留日志不影响建档）。建行/发卡由既有调度轮接手。
    await resp_onboarding.enroll_after_archive(db, archive)
    return archive
