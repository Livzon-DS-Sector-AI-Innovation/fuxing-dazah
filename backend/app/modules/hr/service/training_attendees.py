"""受训人员口径：培训材料取人、病假 / 产假人数统一读培训人员名单的「员工状态」。

2026-12-11 用户口径：利用名单的「员工状态」，非在岗的人（病假 / 产假 / 事假等）自动排除在
培训材料（通知 / 签到表 / SOP / 厂级名单）的受训名单之外，人数关联写入培训效果评估表的
「缺席原因」栏。2026-12-16 用户补充：「员工花名册」不走这里——只剔除离职的人，非在岗的
照常在册、「备注」列写员工状态（见 training_downloads.download_roster）。

2026-12-18 用户口径（品种/分类收窄后的归口）：培训范围被品种/分类/点选收窄时，请假人数按
「拉取的人员」统计（query_scoped_leave_counts），厂级二级与 SOP 二级的材料、台账都按快照
工号再过滤当前请假状态（on_duty_trainees）——保存后转病产假的人既不进名单、也算缺席。

- 能出席 = 名单上的非离职 / 非待审批人员里，员工状态为在岗的；
- 病假 / 产假 / 事假人数 = 同样范围内员工状态对应的人数（离职的人不算请假）；
- 评估表「事假」栏 = 名单上标了事假的人 + 应到而未到的人（应到人数里本来就不含请假的人）。

此前这些统计读的是「人员状态」里的病假 / 产假：那一列恒跟随员工档案、名单上改不了，
同步启用后没有入口能标成病假 / 产假，统计一直是 0。培训通知 / 签到表 / 评估表（通知页、
SOP 全套材料、厂级一二级材料）都从这里取口径；前端同口径的实现在
lib/hr/trainingAttendees.ts，改规则两边一起改。
"""

from __future__ import annotations

import logging
from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from sqlalchemy import ColumnElement, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.hr.deps import HrAccessContext
from app.modules.hr.employee_sync.config import DEFAULT_WORK_STATUS
from app.modules.hr.models import TrainingRosterProfile

logger = logging.getLogger(__name__)

# 厂级培训取全厂名单时的部门参数（与培训通知、名单接口的写法一致）
FACTORY_LEVEL_DEPARTMENT = "厂级"
# 不是体现部门、不参与厂级培训的同步兜底占位
UNCATEGORIZED_DEPARTMENT = "未分类"

# 能出席的人，员工状态必须是这个值
ON_DUTY_WORK_STATUS = DEFAULT_WORK_STATUS
# 不出席培训的人员状态（随员工档案同步的那一列，与员工状态无关）
_NON_ATTENDEE_STATUSES = ("离职", "待审批")
SICK_WORK_STATUS = "病假"
MATERNITY_WORK_STATUS = "产假"
PERSONAL_WORK_STATUS = "事假"
# 请假（非在岗）的员工状态 → LeaveCounts 的字段
_LEAVE_FIELDS = {
    SICK_WORK_STATUS: "sick",
    MATERNITY_WORK_STATUS: "maternity",
    PERSONAL_WORK_STATUS: "personal",
}


@dataclass(frozen=True)
class LeaveCounts:
    """名单上的请假人数：写培训效果评估表「缺席原因」栏的病假 / 产假 / 事假。"""

    sick: int = 0
    maternity: int = 0
    personal: int = 0

    def __add__(self, other: LeaveCounts) -> LeaveCounts:
        return LeaveCounts(
            sick=self.sick + other.sick,
            maternity=self.maternity + other.maternity,
            personal=self.personal + other.personal,
        )


def is_on_duty(work_status: str | None) -> bool:
    """员工状态是不是在岗（没写的按在岗：名单列非空、默认在岗，接口上的行一定有值）。"""
    return (work_status or ON_DUTY_WORK_STATUS) == ON_DUTY_WORK_STATUS


def is_attendee(status: str | None, work_status: str | None) -> bool:
    """这个人算不算能出席受训名单：非离职 / 待审批，且员工状态为在岗。"""
    return (status or "") not in _NON_ATTENDEE_STATUSES and is_on_duty(work_status)


def on_duty_sql(alias: str = "") -> str:
    """「员工状态为在岗」的 SQL 条件，给 text() 手写查询拼；alias 是表别名（如 "p"），可省。"""
    prefix = f"{alias}." if alias else ""
    return f"{prefix}work_status = '{ON_DUTY_WORK_STATUS}'"


def attendee_sql(alias: str = "") -> str:
    """is_attendee 的 SQL 条件（两句 AND 连接，前后自行留空格），给 text() 手写查询拼。"""
    prefix = f"{alias}." if alias else ""
    quoted = ", ".join(f"'{status}'" for status in _NON_ATTENDEE_STATUSES)
    return f"{prefix}status NOT IN ({quoted}) AND {on_duty_sql(alias)}"


def attendee_conditions() -> list[ColumnElement[bool]]:
    """is_attendee 的 SQLAlchemy 条件，拼进 ORM / Core 查询的 where。"""
    return [
        TrainingRosterProfile.status.notin_(_NON_ATTENDEE_STATUSES),
        TrainingRosterProfile.work_status == ON_DUTY_WORK_STATUS,
    ]


def name_lookup_scope(
    hr_scope: HrAccessContext, department: str | None,
) -> tuple[str, dict[str, Any]]:
    """「按姓名在这场培训的部门里反查工号」的范围条件（成绩单没带工号的人写台账前用）。

    体现部门或实际部门是它的人 ∪ 这条授权（这个部门）里指定的人员——兼任的人在这场的
    名单里，得能反查到工号。部门为空时按名单全量反查。返回 (SQL 片段, 绑定参数)：
    片段以 AND 开头、自带结尾空格，直接接在 text() 查询的 WHERE 后面。
    """
    if not department:
        return "", {}
    dept_sql, dept_params = hr_scope.department_member_sql(department)
    return f"AND ({dept_sql} OR actual_department = :dept) ", {**dept_params, "dept": department}


def leave_counts_by_status(counts: Mapping[str | None, int]) -> LeaveCounts:
    """{员工状态: 人数} → 请假人数；在岗和认不出的取值不计入。"""
    return LeaveCounts(**{
        field: counts.get(status, 0) for status, field in _LEAVE_FIELDS.items()
    })


def count_leave(work_statuses: Iterable[str | None]) -> LeaveCounts:
    """一行行员工状态数出请假人数（名单行已经取回来时用）。"""
    return leave_counts_by_status(Counter(work_statuses))


async def query_leave_counts(
    session: AsyncSession, department: str | None = None, *,
    employee_numbers: list[str] | None = None,
    hr_scope: HrAccessContext | None = None,
) -> LeaveCounts:
    """按体现部门（或给定工号）统计名单上的病假 / 产假 / 事假人数，没人是 0。

    只认体现部门；「厂级」= 全厂培训，取写了真实体现部门的人（「未分类」不算）。
    employee_numbers 提供时只统计名单内的人——厂级一级培训的应出席名单是合成名单
    （勾选部门全员 + 三角色），按全厂统计口径不再适用。部门、工号都没给时不去查，返回 0。
    hr_scope 提供时，这条授权（这个部门）里指定的人员算这个部门的成员，一并统计。

    人数栏只是文档上的附注：统计出错不连累文档导出（记日志、按 0 写）。
    """
    conditions: list[ColumnElement[Any]] = [
        TrainingRosterProfile.is_deleted.is_(False),
        TrainingRosterProfile.status.notin_(_NON_ATTENDEE_STATUSES),
        TrainingRosterProfile.work_status.in_(list(_LEAVE_FIELDS)),
    ]
    if employee_numbers:
        conditions.append(TrainingRosterProfile.employee_number.in_(employee_numbers))
    elif department == FACTORY_LEVEL_DEPARTMENT:
        conditions += [
            TrainingRosterProfile.department.isnot(None),
            TrainingRosterProfile.department != "",
            TrainingRosterProfile.department != UNCATEGORIZED_DEPARTMENT,
        ]
    elif department:
        if hr_scope is not None:
            conditions.append(hr_scope.department_member_condition(
                department,
                department_column=TrainingRosterProfile.department,
                number_column=TrainingRosterProfile.employee_number,
            ))
        else:
            conditions.append(TrainingRosterProfile.department == department)
    else:
        return LeaveCounts()
    try:
        rows = (await session.execute(
            select(TrainingRosterProfile.work_status, func.count()).where(*conditions)
            .group_by(TrainingRosterProfile.work_status)
        )).all()
    except Exception:
        logger.warning("统计请假人数失败，文档上按 0 写", exc_info=True)
        return LeaveCounts()
    return leave_counts_by_status({work_status: count for work_status, count in rows})


async def query_scoped_leave_counts(
    session: AsyncSession, department: str | None = None, *,
    scoped_numbers: list[str] | None = None,
    hr_scope: HrAccessContext | None = None,
) -> LeaveCounts:
    """按「拉取的人员」归口统计请假人数（2026-12-18 用户口径）。

    培训范围被品种/分类/点选收窄时（scoped_numbers 给拉取工号快照），请假人数按快照里的人
    统计：保存时在岗、之后转病假/产假/事假的人算缺席；保存时就请着假的人本就不在快照里，
    不算这场培训的缺席。scoped_numbers 为 None（部门全量口径）时维持按部门统计；
    快照为空列表（标签下没有任何成员）直接 0，不退化回按部门统计（2026-12-21 评审修复）。
    """
    if scoped_numbers is not None:
        if not scoped_numbers:
            return LeaveCounts()
        return await query_leave_counts(
            session, employee_numbers=scoped_numbers, hr_scope=hr_scope,
        )
    return await query_leave_counts(session, department, hr_scope=hr_scope)


async def on_duty_trainees(
    session: AsyncSession, trainees: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """剔除非在岗（病假/产假/事假）的人：生成材料与写台账共用这一份名单，两边永远是同一批人。

    按工号对培训名单的「员工状态」判（名单上查不到的照留，没工号的人无从判断）。
    没工号的人写不了台账，调用方自行跳过。SOP 二级与厂级二级共用（原 sop_training._on_duty_trainees）。
    """
    numbers = [str(p.get("employee_number") or "").strip() for p in trainees if isinstance(p, dict)]
    numbers = [n for n in numbers if n]
    if not numbers:
        return trainees
    excluded = {
        r[0] for r in (await session.execute(text(
            "SELECT employee_number FROM hr.training_roster_profiles "
            "WHERE employee_number = ANY(:nos) AND is_deleted = false "
            f"AND NOT ({attendee_sql()})"
        ), {"nos": numbers})).fetchall()
    }
    return [
        p for p in trainees
        if str(p.get("employee_number") or "").strip() not in excluded
    ]


async def absent_trainees(
    session: AsyncSession, trainees: list[dict[str, Any]],
) -> list[dict[str, str]]:
    """名单里当前非在岗（病假/产假/事假等员工状态）的人：缺席人员名单用，与 on_duty_trainees 互补。

    按工号查培训名单的员工状态与体现部门（名单上查不到的人无从判断、不列入），
    离职/待审批的不算这场培训的缺席。返回 [{name, department, reason}]，
    工号去重、按姓名排序；reason 是员工状态原文（病假/产假/事假等）。
    """
    numbers = [str(p.get("employee_number") or "").strip() for p in trainees if isinstance(p, dict)]
    numbers = [n for n in numbers if n]
    if not numbers:
        return []
    rows = (await session.execute(text(
        "SELECT employee_number, name, department, work_status FROM hr.training_roster_profiles "
        "WHERE employee_number = ANY(:nos) AND is_deleted = false "
        f"AND status NOT IN ({', '.join(f"'{s}'" for s in _NON_ATTENDEE_STATUSES)}) "
        f"AND NOT ({on_duty_sql()})"
    ), {"nos": numbers})).fetchall()
    by_number: dict[str, dict[str, str]] = {}
    for employee_number, name, department, work_status in rows:
        key = str(employee_number or "").strip()
        if not key or key in by_number:
            continue
        by_number[key] = {
            "name": str(name or "").strip(),
            "department": str(department or "").strip(),
            "reason": str(work_status or "").strip(),
        }
    return sorted(by_number.values(), key=lambda p: p["name"])


async def absent_department_members(
    session: AsyncSession, department: str, hr_scope: HrAccessContext | None,
) -> list[dict[str, str]]:
    """部门全量口径的缺席人员（2026-12-24 缺席人员名单）：该部门当前非在岗
    （病假/产假/事假等）的人。hr_scope 提供时含这条授权里指定的人员、并按可见
    工号收窄（品种限定），与请假人数的部门口径同一份归口。
    """
    if hr_scope is not None:
        dept_sql, dept_params = hr_scope.department_member_sql(department)
        visible = hr_scope.visible_employee_numbers
    else:
        dept_sql, dept_params = "department = :dept", {"dept": department}
        visible = None
    rows = (await session.execute(text(
        "SELECT employee_number, name FROM hr.training_roster_profiles "
        f"WHERE {dept_sql} AND is_deleted = false"
    ), dept_params)).fetchall()
    pairs = [
        {"employee_number": str(r[0] or ""), "name": str(r[1] or "")}
        for r in rows
        if not (visible is not None and r[0] and str(r[0]) not in visible)
    ]
    return await absent_trainees(session, pairs)
