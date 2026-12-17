"""培训管理统一的取人口径：培训人员名单（脱敏表）为数据源。

培训管理里凡是要「按人取数」的地方——个人培训登记表、新员工入职培训的候选人员与
各类文档、单人培训台账的表头（页面与导出共用）——一律读培训人员名单：人在不在名单、
体现部门、职位、入职日期、学历都以名单为准，与培训通知 / 签到表同口径（部门只认体现部门）。

名单是脱敏数据集，刻意不带性别 / 出生年 / 毕业院校 / 专业 / 人员分类，这几个字段按
工号回查员工档案补齐：只补字段、不决定人——档案里有、名单里没有的人不会出现在任何
培训数据里。异动记录按员工档案主键关联，同样只是补充信息。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Any
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import ColumnElement, Exists, ScalarSelect, and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import ForbiddenException
from app.modules.hr.deps import HrAccessContext
from app.modules.hr.employee_sync.variety_scope import roster_visible_condition
from app.modules.hr.models import (
    Employee,
    TrainingLedger,
    TrainingRosterProfile,
    TransferRecord,
)


@dataclass(frozen=True)
class ArchiveSupplement:
    """名单没有、按工号从员工档案补的字段；档案里查不到时全为空值。"""

    employee_id: UUID | None = None
    gender: str = ""
    birth_year: int | None = None
    school: str | None = None
    major: str | None = None
    classification: str | None = None
    transfer_history: str | None = None


@dataclass(frozen=True)
class TrainingPerson:
    """名单上的一个人：名单字段为准，档案补充字段挂在 archive 上。

    文档生成器原先按员工档案的同名属性取值（name / gender / department / position /
    hire_date / education …），这里保持同名，生成器不用区分数据从哪来。
    """

    employee_number: str
    name: str
    department: str  # 名单的体现部门
    position: str
    job_category: str | None
    status: str
    hire_date: date | None
    education: str | None
    graduation_date: date | None
    actual_department: str | None = None
    factory_entry_date: date | None = None
    certificates: str | None = None
    qualifications: list[str] | str | None = None  # 名单的「资格」列：职称／职业资格（多选）
    # 员工状态（在岗/产假/病假/事假）：只在名单维护，「员工花名册」的备注列写它
    work_status: str = "在岗"
    archive: ArchiveSupplement = field(default_factory=ArchiveSupplement)

    @property
    def id(self) -> UUID | None:
        """员工档案主键：异动记录按它关联（不是名单的字段，档案里查不到为 None）。"""
        return self.archive.employee_id

    @property
    def gender(self) -> str:
        return self.archive.gender

    @property
    def birth_year(self) -> int | None:
        return self.archive.birth_year

    @property
    def school(self) -> str | None:
        return self.archive.school

    @property
    def major(self) -> str | None:
        return self.archive.major

    @property
    def classification(self) -> str | None:
        return self.archive.classification

    @property
    def transfer_history(self) -> str | None:
        return self.archive.transfer_history

    @property
    def qualification_text(self) -> str:
        """职称／职业资格连成一行（个人培训登记表的「职 称」栏）；没填的是空串。"""
        if isinstance(self.qualifications, str):
            return self.qualifications.strip()
        return "、".join(
            str(item).strip() for item in (self.qualifications or []) if str(item).strip()
        )


def build_training_person(
    profile: TrainingRosterProfile, archive: ArchiveSupplement | None = None
) -> TrainingPerson:
    return TrainingPerson(
        employee_number=profile.employee_number,
        name=profile.name,
        department=profile.department,
        position=profile.position,
        job_category=profile.job_category,
        status=profile.status,
        hire_date=profile.hire_date,
        education=profile.education,
        graduation_date=profile.graduation_date,
        actual_department=profile.actual_department,
        factory_entry_date=profile.factory_entry_date,
        certificates=profile.certificates,
        qualifications=profile.qualifications,
        work_status=profile.work_status or "在岗",
        archive=archive or ArchiveSupplement(),
    )


async def load_archive_supplements(
    session: AsyncSession, employee_numbers: list[str]
) -> dict[str, ArchiveSupplement]:
    """按工号批量回查员工档案，取名单没有的那几个字段。"""
    numbers = [n for n in dict.fromkeys(employee_numbers) if n]
    if not numbers:
        return {}
    rows = (await session.execute(
        select(
            Employee.employee_number,
            Employee.id,
            Employee.gender,
            Employee.birth_year,
            Employee.school,
            Employee.major,
            Employee.classification,
            Employee.transfer_history,
        ).where(
            Employee.employee_number.in_(numbers),
            Employee.is_deleted.is_(False),
        )
    )).all()
    return {
        number: ArchiveSupplement(
            employee_id=employee_id, gender=gender or "", birth_year=birth_year,
            school=school, major=major, classification=classification,
            transfer_history=transfer_history,
        )
        for number, employee_id, gender, birth_year, school, major, classification, transfer_history in rows
    }


async def load_training_person(
    session: AsyncSession, employee_number: str
) -> TrainingPerson | None:
    """按工号取名单上的一个人（不在名单上 = 培训数据里没有这个人）。"""
    profile = (await session.execute(
        select(TrainingRosterProfile).where(
            TrainingRosterProfile.employee_number == employee_number,
            TrainingRosterProfile.is_deleted.is_(False),
        )
    )).scalar_one_or_none()
    if profile is None:
        return None
    supplement = (await load_archive_supplements(session, [employee_number])).get(employee_number)
    return build_training_person(profile, supplement)


def person_from_roster_row(
    row: dict[str, Any], archive: ArchiveSupplement | None = None
) -> TrainingPerson:
    """由名单查询返回的行（ORM 字段名为 key 的 dict）组装人员。"""
    return TrainingPerson(
        employee_number=row["employee_number"],
        name=row["name"],
        department=row["department"],
        position=row["position"],
        job_category=row["job_category"],
        status=row["status"],
        hire_date=row["hire_date"],
        education=row["education"],
        graduation_date=row["graduation_date"],
        actual_department=row["actual_department"],
        factory_entry_date=row["factory_entry_date"],
        certificates=row["certificates"],
        qualifications=row["qualifications"],
        work_status=row.get("work_status") or "在岗",
        archive=archive or ArchiveSupplement(),
    )


async def load_export_people(
    session: AsyncSession, hr_scope: HrAccessContext, department: str | None
) -> tuple[list[TrainingPerson], str | None]:
    """资料下载类文档（花名册 / 个人培训登记表）的取人：名单上该数据范围内的非离职人员。

    部门参数按数据范围收敛（受限用户只能导出授权部门），查询与培训人员名单页是同一个，
    部门口径与数据范围自动跟随；行的先后即名单页的顺序（部门顺序 + 职位由高到低，同小组排在一起）。
    花名册与个人培训登记表同用这批人：只剔除离职，员工状态非在岗的照常在册（花名册备注列写员工状态）。
    返回 (人员, 实际使用的部门参数)。
    """
    from app.modules.hr.employee_sync.service import EmployeeSyncService

    resolved = hr_scope.resolve_export_department(department)
    rows, _total = await EmployeeSyncService(session).training_roster(
        department=resolved,
        page=1,
        page_size=1_000_000,  # 导出全量，不受列表分页上限约束（同名单导出）
        scoped_departments=(
            None if hr_scope.is_unrestricted else set(hr_scope.scoped_departments)
        ),
        visible_employee_numbers=hr_scope.visible_employee_numbers,
        named_employee_numbers=hr_scope.named_employee_numbers,
        # 这条授权部门里指定的人算这个部门的成员：按部门导出的花名册 / 登记表也带上
        named_by_department=hr_scope.named_by_department,
    )
    rows = [row for row in rows if row["status"] != "离职"]
    supplements = await load_archive_supplements(
        session, [row["employee_number"] for row in rows]
    )
    people = [
        person_from_roster_row(row, supplements.get(row["employee_number"]))
        for row in rows
    ]
    return people, resolved


def ensure_training_person_in_scope(hr_scope: HrAccessContext, person: TrainingPerson) -> None:
    """按人取数前的数据范围校验，口径同培训人员名单：体现部门或实际部门在授权范围内即可；
    授权带品种限定时再按可见工号集收窄（与名单列表同一规则）；
    授权里「指定人员」的人恒放行。"""
    if hr_scope.is_unrestricted or hr_scope.is_named_person(person.employee_number):
        return
    if hr_scope.data_scope == "self_only":
        if person.employee_number != hr_scope.employee_number:
            raise ForbiddenException("数据范围限制：仅可访问本人记录")
        return
    if hr_scope.scoped_departments:
        if not any(d in hr_scope.scoped_departments for d in (person.department, person.actual_department) if d):
            raise ForbiddenException(f"数据范围限制：仅可访问授权部门人员（{person.department}）")
    elif person.department != hr_scope.department:
        raise ForbiddenException("数据范围限制：仅可访问本部门人员")
    if hr_scope.visible_employee_numbers is not None and (
        person.employee_number not in hr_scope.visible_employee_numbers
    ):
        raise ForbiddenException("数据范围限制：仅可访问授权品种关联的人员")


async def require_training_person(
    session: AsyncSession, hr_scope: HrAccessContext, employee_number: str,
) -> TrainingPerson:
    """按工号取名单上的人并做数据范围校验（培训文档按人取数的统一入口）。

    培训人员名单上没有这个工号 = 培训数据里没有这个人（不回落员工档案）→ 404；
    不在数据范围内 → 403（口径见 ensure_training_person_in_scope）。
    """
    person = await load_training_person(session, employee_number)
    if person is None:
        raise HTTPException(status_code=404, detail=f"培训人员名单里没有工号 {employee_number}")
    ensure_training_person_in_scope(hr_scope, person)
    return person


def roster_scope_condition(hr_scope: HrAccessContext) -> ColumnElement[bool] | None:
    """名单查询的数据范围条件（与名单页同口径）；不受限时返回 None。

    授权带品种限定时叠加可见工号集（与名单列表同一规则，见 variety_scope）；
    授权带「指定人员」时这些人不受部门范围限制（OR 在部门条件上）。
    """
    if hr_scope.is_unrestricted:
        return None
    if hr_scope.data_scope == "self_only":
        return TrainingRosterProfile.employee_number == hr_scope.employee_number
    conditions: list[ColumnElement[bool]] = []
    if hr_scope.scoped_departments:
        dept_cond: ColumnElement[bool] = or_(
            TrainingRosterProfile.department.in_(list(hr_scope.scoped_departments)),
            TrainingRosterProfile.actual_department.in_(list(hr_scope.scoped_departments)),
        )
        named_cond = hr_scope.named_person_condition(TrainingRosterProfile.employee_number)
        conditions.append(dept_cond if named_cond is None else or_(dept_cond, named_cond))
    else:
        conditions.append(TrainingRosterProfile.department == hr_scope.department)
    if hr_scope.visible_employee_numbers is not None:
        conditions.append(roster_visible_condition(hr_scope.visible_employee_numbers))
    return and_(*conditions) if len(conditions) > 1 else conditions[0]


def _archive_id_sq() -> ScalarSelect[Any]:
    """名单行对应的员工档案主键（异动记录按它关联）。"""
    return (
        select(Employee.id)
        .where(
            Employee.employee_number == TrainingRosterProfile.employee_number,
            Employee.is_deleted.is_(False),
        )
        .correlate(TrainingRosterProfile)
        .scalar_subquery()
    )


def _last_transfer_date_sq() -> ScalarSelect[Any]:
    """该人最近一次职位变动（晋升/转岗/产假复岗，不筛类型）的生效日期；无异动为 NULL。"""
    return (
        select(func.max(TransferRecord.effective_date))
        .where(
            TransferRecord.employee_id == _archive_id_sq(),
            TransferRecord.is_deleted.is_(False),
        )
        .correlate(TrainingRosterProfile)
        .scalar_subquery()
    )


def _prejob_completed_exists() -> Exists:
    """该人培训台账存在入职培训记录表导出写入的记录（即入职培训已完成）。

    转岗/晋升等职位变动后需重新培训：完成记录的培训日期不得早于最近一次职位变动
    生效日期（异动当日重训也算完成）；无异动者兜底到 1900-01-01。
    """
    return (
        select(TrainingLedger.id)
        .where(
            TrainingLedger.employee_number == TrainingRosterProfile.employee_number,
            TrainingLedger.is_deleted.is_(False),
            TrainingLedger.source_type == TrainingLedger.SOURCE_PREJOB_EXPORT,
            TrainingLedger.training_date >= func.coalesce(
                _last_transfer_date_sq(), date(1900, 1, 1),
            ),
        )
        .correlate(TrainingRosterProfile)
        .exists()
    )


def _training_candidate_conditions(
    hr_scope: HrAccessContext, *, include_completed: bool,
) -> list[ColumnElement[bool]]:
    """候选人的基础条件：名单上的非离职人员 + 数据范围，默认只要未完成入职培训的。

    候选列表和它的年份选项共用这一份条件——两边的「有哪些人」走散了，选项里就会出现
    选了却查不出人的年份。
    """
    conditions: list[ColumnElement[bool]] = [
        TrainingRosterProfile.is_deleted.is_(False),
        or_(TrainingRosterProfile.status != "离职", TrainingRosterProfile.status.is_(None)),
    ]
    if not include_completed:
        conditions.append(~_prejob_completed_exists())
    scope_cond = roster_scope_condition(hr_scope)
    if scope_cond is not None:
        conditions.append(scope_cond)
    return conditions


async def list_training_candidates(
    session: AsyncSession,
    *,
    hr_scope: HrAccessContext,
    keyword: str | None = None,
    year: int | None = None,
    include_completed: bool = False,
) -> tuple[list[tuple[TrainingPerson, bool]], dict[str, list[dict[str, Any]]]]:
    """入职培训下拉候选：培训人员名单上的非离职人员，每人附带是否已完成入职培训。

    已完成的默认不返回。转岗/晋升等职位变动后需重新培训：完成判定只认最近一次异动
    生效日期之后的完成记录（见 _prejob_completed_exists），异动过的老员工会重新进入
    待培训名单；year 命中入职年份或最近异动年份。第二个返回值是按工号聚合的异动记录。
    """
    stmt = select(
        TrainingRosterProfile, _prejob_completed_exists().label("prejob_completed")
    ).where(*_training_candidate_conditions(hr_scope, include_completed=include_completed))
    if year:
        # 年份命中入职年份或最近异动年份：按异动年份重训的老员工（hire_date 在往年）
        # 也能进入默认「当年」视图
        stmt = stmt.where(or_(
            func.extract("year", TrainingRosterProfile.hire_date) == year,
            func.extract("year", _last_transfer_date_sq()) == year,
        ))
    if keyword:
        like = f"%{keyword}%"
        stmt = stmt.where(or_(
            TrainingRosterProfile.name.ilike(like),
            TrainingRosterProfile.employee_number.ilike(like),
        ))
    # 最近活动时间（入职或最近异动，取较晚者）倒序：当年异动的老员工不沉底
    last_activity = func.greatest(
        TrainingRosterProfile.hire_date,
        func.coalesce(_last_transfer_date_sq(), TrainingRosterProfile.hire_date),
    )
    rows = (await session.execute(
        stmt.order_by(last_activity.desc().nulls_last(), TrainingRosterProfile.employee_number)
    )).all()
    profiles = [row[0] for row in rows]
    supplements = await load_archive_supplements(
        session, [p.employee_number for p in profiles]
    )
    candidates = [
        (build_training_person(p, supplements.get(p.employee_number)), bool(row[1]))
        for p, row in zip(profiles, rows, strict=True)
    ]

    number_by_archive_id = {
        person.archive.employee_id: person.employee_number
        for person, _ in candidates
        if person.archive.employee_id is not None
    }
    transfer_map: dict[str, list[dict[str, Any]]] = {}
    if number_by_archive_id:
        transfers = (await session.execute(
            select(TransferRecord).where(
                TransferRecord.employee_id.in_(list(number_by_archive_id)),
                TransferRecord.is_deleted.is_(False),
            ).order_by(TransferRecord.effective_date.desc())
        )).scalars().all()
        for t in transfers:
            employee_number = number_by_archive_id.get(t.employee_id)
            if employee_number:
                transfer_map.setdefault(employee_number, []).append({
                    "id": str(t.id), "transfer_type": t.transfer_type,
                    "from_department": t.from_department, "to_department": t.to_department,
                    "from_position": t.from_position, "to_position": t.to_position,
                    "effective_date": str(t.effective_date) if t.effective_date else None,
                    "reason": t.reason,
                })
    return candidates, transfer_map


async def list_training_candidate_years(
    session: AsyncSession,
    *,
    hr_scope: HrAccessContext,
    include_completed: bool = False,
) -> list[int]:
    """候选人的年份选项（降序）：入职年份 ∪ 最近异动年份，与年份筛选同一口径、同一批人。

    不看关键字和年份筛选本身——否则选了年份之后，选项就只剩被选中的那一个。
    """
    rows = (await session.execute(
        select(TrainingRosterProfile.hire_date, _last_transfer_date_sq())
        .where(*_training_candidate_conditions(hr_scope, include_completed=include_completed))
    )).all()
    years: set[int] = set()
    for hire_date, last_transfer in rows:
        for value in (hire_date, last_transfer):
            if value:
                years.add(value.year)
    return sorted(years, reverse=True)
