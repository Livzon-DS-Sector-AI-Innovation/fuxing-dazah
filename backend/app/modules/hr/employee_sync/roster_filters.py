"""培训人员名单的列头筛选：可筛选的字段、筛选条件、下拉选项聚合。

名单页的列头筛选仿员工档案：选项是这一列在名单上出现过的取值（后端聚合，跟随数据变化），
筛选在服务端做——名单是服务端分页的，antd 的本地筛选只筛得到当前页。列表、总数、
「下载名单」共用同一组条件（导出 = 列表当前筛选结果）。

- 体现部门不在这里：名单页的部门页签已经按它筛（前缀匹配），口径不同不混用。
- 报表用职级是计算列，筛选用同一规则的 SQL 表达式（report_level_sql）。
- 「资格」是多选列，按「包含其中一项」筛，选项是出现过的单项。
"""

from collections import Counter
from collections.abc import Mapping
from datetime import date
from typing import Any

from sqlalchemy import ColumnElement, cast, or_, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.hr.employee_sync.config import ROSTER_WORK_STATUSES
from app.modules.hr.employee_sync.report_level import (
    LEVEL_DIRECTOR,
    LEVEL_GM,
    LEVEL_MANAGER,
    LEVEL_OTHER,
    REPORT_LEVEL_FIELD,
    compute_report_level,
    report_level_sql,
)
from app.modules.hr.employee_sync.variety_scope import roster_visible_condition
from app.modules.hr.models import TrainingRosterProfile
from app.modules.hr.service.training_department_order import sort_training_departments

# 下拉精确匹配的列。字段名 = 名单行上的 key = 前端的列 key；report_level 是计算列
ROSTER_EXACT_FILTER_FIELDS: tuple[str, ...] = (
    "actual_department", "team", "position", "duty", "report_level", "job_category",
    "variety", "concurrent_variety", "education", "status_category", "work_status",
    "certificates", "training_id", "dept_head_trainer", "safety_training_score",
)
# 「资格」列（qualifications）的筛选参数名：按包含其中一项筛
ROSTER_QUALIFICATION_FILTER_FIELD = "qualification"
# 日期区间的列：筛选参数是 <字段>_after / <字段>_before（都含端点）
ROSTER_DATE_FILTER_FIELDS: tuple[str, ...] = (
    "graduation_date", "hire_date", "departure_date",
    "safety_training_date", "culture_training_date", "gmp_training_date",
)

# 筛选值：键 = 上面的字段名（日期区间为 <字段>_after / <字段>_before），值为空表示不筛
RosterFieldFilters = Mapping[str, "str | date"]

# 报表用职级下拉的顺序（高 → 低）
_REPORT_LEVEL_ORDER: tuple[str, ...] = (LEVEL_GM, LEVEL_DIRECTOR, LEVEL_MANAGER, LEVEL_OTHER)

# 取选项时按库里的值聚合的列（计算列 report_level 不在其中）
_OPTION_COLUMNS: tuple[str, ...] = tuple(
    field for field in ROSTER_EXACT_FILTER_FIELDS if field != REPORT_LEVEL_FIELD
)


def roster_filter_conditions(
    filters: RosterFieldFilters | None,
) -> list[ColumnElement[bool]]:
    """把筛选值翻成名单查询条件（值为空的跳过）；列表、总数、导出共用。"""
    if not filters:
        return []
    conds: list[ColumnElement[bool]] = []
    for field in ROSTER_EXACT_FILTER_FIELDS:
        value = filters.get(field)
        if not value:
            continue
        if field == REPORT_LEVEL_FIELD:
            conds.append(report_level_sql(
                TrainingRosterProfile.level,
                TrainingRosterProfile.duty,
                TrainingRosterProfile.job_category,
            ) == value)
        else:
            conds.append(getattr(TrainingRosterProfile, field) == value)
    qualification = filters.get(ROSTER_QUALIFICATION_FILTER_FIELD)
    if qualification:
        # 列是 json（没有包含运算符）：转成 jsonb 后按「数组包含这一项」判。
        # 历史数据里有 JSON null / 字符串 / 空数组，转出来都不包含任何项，不用先判类型
        conds.append(
            cast(TrainingRosterProfile.qualifications, JSONB).contains([qualification]),
        )
    for field in ROSTER_DATE_FILTER_FIELDS:
        column = getattr(TrainingRosterProfile, field)
        after = filters.get(f"{field}_after")
        before = filters.get(f"{field}_before")
        if after:
            conds.append(column >= after)
        if before:
            conds.append(column <= before)
    return conds


def _by_frequency(counter: Counter[str]) -> list[str]:
    """人数多的取值排前面，并列按名称：长列表（职位一百多种）常用的在最上面。"""
    return sorted(counter, key=lambda value: (-counter[value], value))


def _qualification_items(value: Any) -> list[str]:
    """「资格」列里的单项：正常是字符串数组，历史数据里也有 JSON null / 字符串。"""
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, str) and item.strip()]


async def roster_filter_options(
    session: AsyncSession, *, scoped_departments: set[str] | None = None,
    visible_employee_numbers: frozenset[str] | None = None,
    named_employee_numbers: frozenset[str] = frozenset(),
) -> dict[str, list[str]]:
    """各可筛选列的选项 = 这一列在名单上出现过的取值（去空）。

    scoped_departments 非空时与名单列表同口径（体现部门或实际部门在授权范围内的行）；
    visible_employee_numbers 非空时再按品种限定收窄（与名单列表同口径）；
    named_employee_numbers 是授权里「指定人员」，不受部门范围限制（同名单列表）。
    只按数据范围收敛、不随其它筛选条件变：下拉里看得到全貌，换着筛不用等选项重取。
    返回 {字段名: [取值]}，日期列没有选项（不在此列）。
    """
    columns = [getattr(TrainingRosterProfile, field) for field in _OPTION_COLUMNS]
    stmt = select(
        *columns, TrainingRosterProfile.level, TrainingRosterProfile.qualifications,
    ).where(TrainingRosterProfile.is_deleted.is_(False))
    if scoped_departments is not None:
        scope_conds: list[ColumnElement[bool]] = [
            TrainingRosterProfile.department.in_(scoped_departments),
            TrainingRosterProfile.actual_department.in_(scoped_departments),
        ]
        if named_employee_numbers:
            scope_conds.append(
                TrainingRosterProfile.employee_number.in_(named_employee_numbers)
            )
        stmt = stmt.where(or_(*scope_conds))
    if visible_employee_numbers is not None:
        stmt = stmt.where(roster_visible_condition(visible_employee_numbers))
    rows = (await session.execute(stmt)).all()

    counts: dict[str, Counter[str]] = {field: Counter() for field in _OPTION_COLUMNS}
    level_counts: Counter[str] = Counter()
    qualification_counts: Counter[str] = Counter()
    for row in rows:
        for field in _OPTION_COLUMNS:
            value = getattr(row, field)
            # 选项原样取库里的值（筛选按原值精确匹配）；空串 / 纯空白不成选项
            if value is not None and value.strip():
                counts[field][value] += 1
        # 分级与名单行用同一个函数算：行上显示的就是它
        level_counts[compute_report_level(row.level, row.duty, row.job_category)] += 1
        for item in _qualification_items(row.qualifications):
            qualification_counts[item] += 1

    options = {field: _by_frequency(counter) for field, counter in counts.items()}
    options["actual_department"] = sort_training_departments(counts["actual_department"])
    options[REPORT_LEVEL_FIELD] = [
        level for level in _REPORT_LEVEL_ORDER if level_counts[level]
    ]
    # 员工状态是固定的四种：没人处于某种状态时也给这一项（筛出「没有人」也是个答案）
    other_work_statuses = Counter({
        value: count for value, count in counts["work_status"].items()
        if value not in ROSTER_WORK_STATUSES
    })
    options["work_status"] = [*ROSTER_WORK_STATUSES, *_by_frequency(other_work_statuses)]
    options[ROSTER_QUALIFICATION_FILTER_FIELD] = _by_frequency(qualification_counts)
    return options
