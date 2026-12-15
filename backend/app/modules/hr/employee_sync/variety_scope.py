"""部门数据权限的「品种限定」：名单品种关联人员的可见性规则与查询辅助。

一条授权可以再限定「品种」（hr.user_department_access.varieties）：被授权人在授权部门里
只能看到/选择/操作这些品种关联的人员。口径（2026-12-11 用户拍板）：

- 匹配 = 名单「品种」∪「兼任品种」（顿号拆单项后取并集，与名单编辑/筛选拆法一致）；
- 没填品种的人（两列都空或「——」）恒可见——品种只在提炼等车间维护，全厂 800+ 个「——」
  不该被任何品种限定误伤；不在名单上的人（档案有、名单没有）没有品种信息，同理恒可见；
- 品种只收窄「人」：部门级对象（年度计划、SOP 目录等）不受影响。

- visible_employee_numbers：算「可见工号集」（授权带品种限定时才查库，无限定返回 None，
  调用方据此完全跳过品种过滤）；
- person_visible：单个工号的可见性（单人校验用）；
- roster_visible_condition / number_visible_condition：把可见集落成 SQL 条件
  （名单查询直接按工号 IN；员工档案查询要放行「不在名单上的人」）。
"""

from collections.abc import Mapping

from sqlalchemy import ColumnElement, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute

from app.modules.hr.employee_sync.roster_varieties import split_varieties
from app.modules.hr.models import TrainingRosterProfile

NO_VARIETY_MARK = "——"  # 名单上「没有品种」的既成写法，见 roster_varieties


def person_varieties(*cells: object) -> set[str]:
    """人员的品种集合：若干个单元格按顿号拆单项后取并集；「——」表示没填，不算品种。"""
    return {item for item in split_varieties(*cells) if item != NO_VARIETY_MARK}


def row_visible(
    *,
    department: str | None,
    actual_department: str | None,
    variety: str | None,
    concurrent_variety: str | None,
    scoped_departments: frozenset[str],
    restrictions: Mapping[str, frozenset[str]],
) -> bool:
    """一行名单在品种限定下是否可见。

    restrictions 是部门 → 限定品种集的映射（只含有限定的部门，缺失 = 不限定）。
    先按部门判：行的体现部门/实际部门与范围的交集为空 → 不可见（正常链路里部门
    过滤先行，这里兜底保持一致）。再按品种判：本行没填品种 → 恒可见；任一命中
    部门不受限定 → 可见；任一命中部门的限定品种与本行品种并集有交集 → 可见。
    """
    matched = {d for d in (department, actual_department) if d and d in scoped_departments}
    if not matched:
        return False
    row_varieties = person_varieties(variety, concurrent_variety)
    if not row_varieties:
        return True
    for dept in matched:
        allowed = restrictions.get(dept)
        if allowed is None or row_varieties & allowed:
            return True
    return False


async def visible_employee_numbers(
    session: AsyncSession,
    scoped_departments: frozenset[str],
    restrictions: Mapping[str, frozenset[str]],
) -> frozenset[str] | None:
    """品种限定下的可见工号集；没有品种限定（或范围为空）返回 None。

    只在授权带品种限定时调用：拉范围内名单行（体现部门或实际部门命中），按行可见
    规则算工号集。返回 None 时调用方完全跳过品种过滤，未限定用户零额外开销。
    """
    if not restrictions or not scoped_departments:
        return None
    rows = (await session.execute(
        select(
            TrainingRosterProfile.employee_number,
            TrainingRosterProfile.department,
            TrainingRosterProfile.actual_department,
            TrainingRosterProfile.variety,
            TrainingRosterProfile.concurrent_variety,
        ).where(
            TrainingRosterProfile.is_deleted.is_(False),
            or_(
                TrainingRosterProfile.department.in_(scoped_departments),
                TrainingRosterProfile.actual_department.in_(scoped_departments),
            ),
        )
    )).all()
    return frozenset({
        row.employee_number
        for row in rows
        if row.employee_number and row_visible(
            department=row.department,
            actual_department=row.actual_department,
            variety=row.variety,
            concurrent_variety=row.concurrent_variety,
            scoped_departments=scoped_departments,
            restrictions=restrictions,
        )
    })


async def person_visible(
    session: AsyncSession,
    employee_number: str | None,
    scoped_departments: frozenset[str],
    restrictions: Mapping[str, frozenset[str]],
) -> bool:
    """单个工号在品种限定下是否可见。

    没有品种限定、没填工号、或名单上没有这个人（档案有名单没有 → 没有品种信息）
    都恒可见；在名单上则按行可见规则判定。
    """
    if not restrictions or not employee_number:
        return True
    row = (await session.execute(
        select(
            TrainingRosterProfile.department,
            TrainingRosterProfile.actual_department,
            TrainingRosterProfile.variety,
            TrainingRosterProfile.concurrent_variety,
        ).where(
            TrainingRosterProfile.employee_number == employee_number,
            TrainingRosterProfile.is_deleted.is_(False),
        )
    )).first()
    if row is None:
        return True
    return row_visible(
        department=row.department,
        actual_department=row.actual_department,
        variety=row.variety,
        concurrent_variety=row.concurrent_variety,
        scoped_departments=scoped_departments,
        restrictions=restrictions,
    )


def roster_visible_condition(visible: frozenset[str]) -> ColumnElement[bool]:
    """名单查询的品种可见条件：名单行自己带品种信息，直接按工号限定在可见集内。"""
    return TrainingRosterProfile.employee_number.in_(visible)


def number_visible_condition(
    number_column: InstrumentedAttribute[str] | ColumnElement[str],
    visible: frozenset[str],
) -> ColumnElement[bool]:
    """员工档案类查询的品种可见条件（列由调用方给，适配 join 别名）。

    不在名单上的人没有品种信息，恒可见（含工号为空的兜底——NULL NOT IN 语义
    是 NULL，不显式放行会被整行过滤掉）。
    """
    roster_numbers = (
        select(TrainingRosterProfile.employee_number)
        .where(TrainingRosterProfile.is_deleted.is_(False))
    )
    return or_(
        number_column.in_(visible),
        number_column.is_(None),
        number_column.notin_(roster_numbers),
    )
