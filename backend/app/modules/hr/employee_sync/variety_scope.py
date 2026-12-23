"""部门数据权限的「品种限定」：名单品种关联人员的可见性规则与查询辅助。

一条授权可以再限定「品种」（hr.user_department_access.varieties）：被授权人在授权部门里
只能看到/选择/操作这些品种关联的人员。口径（2026-12-11 用户拍板，2026-12-17 调整）：

- 匹配 = 名单「品种」∪「兼任品种」（顿号拆单项后取并集，与名单编辑/筛选拆法一致）；
- 限定的部门里只见匹配的人（2026-12-17 用户口径「只可见选中范围的人」，取代此前
  「没填品种的人恒可见」）：没填品种的人（两列都空或「——」）匹配不上任何限定品种，
  一并不可见——限定的部门不维护品种时就等于全员不可见，要放行个别人用授权上的
  「指定人员」。不在名单上的人（档案有、名单没有）同样没有品种信息，按档案部门判：
  落在限定的部门里不可见，落在不受限的范围部门里照常可见；
- 品种只收窄「人」：部门级对象（年度计划、SOP 目录等）不受影响。
- 2026-12-21 展示口径补充：二级转训/一级名单/二级表条目的人员快照是部门级产物，但快照按可见
  工号集屏蔽（mask_person_rows），人数按屏蔽后的算；培训师不屏蔽。只影响展示与导出，
  不写回快照、不动台账。
- 2026-12-22 口径升级（用户：连场次也要互相看不见，取代 12-21 的「记录本身照常可见」）：
  二级转训场次与 SOP 二级表条目按 session_visible 整行互相屏蔽——同部门不同品种的管理员
  看不到对方的场次（日期/培训师/场次名/标签/状态），整批保存不删对方场次、乐观锁只比对
  可见场次。空壳场次（还没排人）对所有人可见；混品种场次各方都可见，人员行照旧按
  mask_person_rows 只见自己的。部门级对象（批次/登记记录/年度计划）仍不受品种过滤。

2026-12-21 用户口径补充：授权品种限定允许选「——」（= 没填品种的行），但只在
培训人员名单页的管理口径生效（row_visible / person_visible / visible_employee_numbers
的 dash_matches_none=True 调用方）：管理员在名单页能看见并修改这类人（改品种或改
体现部门）。SOP 二级、厂级、花名册、通知等其他场景仍走严格口径（dash_matches_none
缺省 False），没填品种的人在这些场景依旧选不中，直到名单上把品种补上。

2026-12-22 用户口径再补：体现部门还没归位（「未分类」）的人不受品种限定——品种收窄
只作用于已归入部门的人，管理员要先把这类人归位（改体现部门/补品种），归位后品种
限定照常生效。豁免落在 row_visible 一处，名单页/档案/单人校验/各取人场景同口径。

- visible_employee_numbers：算「可见工号集」（授权带品种限定时才查库，无限定返回 None，
  调用方据此完全跳过品种过滤）；
- person_visible：单个工号的可见性（单人校验用）；
- roster_visible_condition / number_visible_condition：把可见集落成 SQL 条件
  （名单查询直接按工号 IN；员工档案查询还要处理「不在名单上的人」）。
"""

from collections.abc import Mapping, Sequence
from collections.abc import Set as AbstractSet
from typing import Any

from sqlalchemy import ColumnElement, and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute

from app.modules.hr.employee_sync.roster_varieties import split_varieties
from app.modules.hr.models import Employee, TrainingRosterProfile

NO_VARIETY_MARK = "——"  # 名单上「没有品种」的既成写法，见 roster_varieties
UNCATEGORIZED_DEPARTMENT = "未分类"  # 体现部门「还没归位」的同步兜底占位（见 employee_sync/service）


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
    dash_matches_none: bool = False,
) -> bool:
    """一行名单在品种限定下是否可见。

    restrictions 是部门 → 限定品种集的映射（只含有限定的部门，缺失 = 不限定）。
    先按部门判：行的体现部门/实际部门与范围的交集为空 → 不可见（正常链路里部门
    过滤先行，这里兜底保持一致）。体现部门还没归位（未分类/空，2026-12-22 用户口径）
    的人不受品种限定，直接可见——品种收窄只作用于已归入部门的人，这类人先归位，
    归位后照常生效。再按品种判：任一命中部门不受限定 → 可见；任一命中
    部门的限定品种与本行品种并集有交集 → 可见；命中的部门都带限定且都对不上
    （含本行没填品种）→ 不可见。

    dash_matches_none（2026-12-21 用户口径，仅培训人员名单页的管理口径用）：
    限定里选了「——」时，没填品种的行（两列空或「——」）也视为命中——名单页上管理员
    要把这类人改成有品种/改体现部门。其他场景（SOP 二级、厂级、花名册、通知等）不传
    此参数，品种取人规则不变。
    """
    matched = {d for d in (department, actual_department) if d and d in scoped_departments}
    if not matched:
        return False
    if not department or department == UNCATEGORIZED_DEPARTMENT:
        return True
    row_varieties = person_varieties(variety, concurrent_variety)
    for dept in matched:
        allowed = restrictions.get(dept)
        if allowed is None:
            return True
        if dash_matches_none and NO_VARIETY_MARK in allowed and not row_varieties:
            return True
        if row_varieties & allowed:
            return True
    return False


async def visible_employee_numbers(
    session: AsyncSession,
    scoped_departments: frozenset[str],
    restrictions: Mapping[str, frozenset[str]],
    dash_matches_none: bool = False,
) -> frozenset[str] | None:
    """品种限定下的可见工号集；没有品种限定（或范围为空）返回 None。

    只在授权带品种限定时调用：拉范围内名单行（体现部门或实际部门命中），按行可见
    规则算工号集。返回 None 时调用方完全跳过品种过滤，未限定用户零额外开销。
    dash_matches_none 见 row_visible：仅名单页管理口径传 True。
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
            dash_matches_none=dash_matches_none,
        )
    })


async def _archive_visible(
    session: AsyncSession,
    employee_number: str,
    scoped_departments: frozenset[str],
    restrictions: Mapping[str, frozenset[str]],
) -> bool:
    """不在名单上的人（只看档案）：档案的体现部门落在不受品种限定的范围部门里才可见。"""
    unrestricted = frozenset(d for d in scoped_departments if d not in restrictions)
    if not unrestricted:
        return False
    department = (await session.execute(
        select(Employee.department).where(
            Employee.employee_number == employee_number,
            Employee.is_deleted.is_(False),
        )
    )).scalars().first()
    return department is not None and department in unrestricted


async def person_visible(
    session: AsyncSession,
    employee_number: str | None,
    scoped_departments: frozenset[str],
    restrictions: Mapping[str, frozenset[str]],
    dash_matches_none: bool = False,
) -> bool:
    """单个工号在品种限定下是否可见。

    没有品种限定、没填工号都恒可见；在名单上按行可见规则判定；名单上没有的人
    （档案有、名单没有）没有品种信息，按档案的体现部门判——落在不受限的范围部门里
    才可见。dash_matches_none 见 row_visible：仅名单页管理口径传 True。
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
        return await _archive_visible(
            session, employee_number, scoped_departments, restrictions,
        )
    return row_visible(
        department=row.department,
        actual_department=row.actual_department,
        variety=row.variety,
        concurrent_variety=row.concurrent_variety,
        scoped_departments=scoped_departments,
        restrictions=restrictions,
        dash_matches_none=dash_matches_none,
    )


def session_visible(
    *,
    trainees: Sequence[Mapping[str, Any]] | Sequence[object] | None,
    manual_personnel: Sequence[Mapping[str, Any]] | Sequence[object] | None,
    visible: frozenset[str] | None,
) -> bool:
    """一场转训（厂级场次 / SOP 二级表条目）在品种限定下是否可见（2026-12-22 用户口径）。

    场次按它的人员快照归品种：trainees ∪ manual_personnel 的工号集与可见工号集有交集即可见。
    空壳场次（还没排任何人）没有品种信息可泄露，对所有人可见——谁先排上人就归谁的品种，
    另一品种从此看不见它。visible=None（没有品种限定）恒可见。快照行不是 dict 的按空跳过。
    SOP 条目的 personnel 是 JSON 文本，调用方先 _json_loads 再传进来。
    """
    if visible is None:
        return True
    numbers: set[str] = set()
    for row in [*(trainees or []), *(manual_personnel or [])]:
        if isinstance(row, Mapping):
            number = str(row.get("employee_number") or "").strip()
            if number:
                numbers.add(number)
    if not numbers:
        return True
    return bool(numbers & visible)


def mask_person_rows(
    rows: Sequence[Mapping[str, Any]] | None,
    visible: frozenset[str] | None,
) -> list[dict[str, Any]]:
    """品种限定下的人员快照屏蔽（展示口径，2026-12-21 用户）：只留可见工号的行。

    二级转训/一级名单/二级表条目的人员快照是部门级产物，记录本身照常可见
    （部门级转训内容不受品种过滤），只有快照里「对方品种」的人被屏蔽；
    visible=None（没有品种限定）原样返回。人数统计按屏蔽后的名单算——
    每个品种互相独立，口径同「不同的部门」。培训师（授课人）不在此列。
    """
    if visible is None:
        return [dict(row) for row in rows or []]
    return [
        dict(row)
        for row in rows or []
        if str(row.get("employee_number") or "").strip() in visible
    ]


def preserve_invisible_rows(
    existing: Sequence[Mapping[str, Any]] | None,
    new_numbers: set[str],
    visible: frozenset[str] | None,
    valid_numbers: AbstractSet[str] | None = None,
) -> list[dict[str, Any]]:
    """保存时保留「对方品种」的存量人员（2026-12-21 用户：不可覆盖别人的信息）。

    品种限定下的编辑器看不到这些人（响应里已屏蔽），保存不能把他们覆盖掉：
    已有快照里、不在本次提交的工号里、且对编辑器不可见的人原样带回去。
    valid_numbers 给定时只保留仍在有效池里的人（部门在册在岗名单）——与不受限
    保存的重算口径一致（离职/调走的人不受限保存本来就会剔除）；不给定时
    （跨部门的补充/移出名单）原样保留。visible=None 返回空列表。
    """
    if visible is None:
        return []
    out: list[dict[str, Any]] = []
    for row in existing or []:
        number = str(row.get("employee_number") or "").strip()
        if not number or number in visible or number in new_numbers:
            continue
        if valid_numbers is not None and number not in valid_numbers:
            continue
        out.append(dict(row))
    return out


def roster_visible_condition(visible: frozenset[str]) -> ColumnElement[bool]:
    """名单查询的品种可见条件：名单行自己带品种信息，直接按工号限定在可见集内。"""
    return TrainingRosterProfile.employee_number.in_(visible)


def number_visible_condition(
    number_column: InstrumentedAttribute[str] | ColumnElement[str],
    visible: frozenset[str],
    *,
    department_column: InstrumentedAttribute[str] | ColumnElement[str] | None = None,
    restricted_departments: frozenset[str] = frozenset(),
    scoped_departments: frozenset[str] | None = None,
) -> ColumnElement[bool]:
    """员工档案类查询的品种可见条件（列由调用方给，适配 join 别名）。

    工号在可见集里即可见。不在名单上的人没有品种信息：档案部门落在不受限的范围部门里
    照常可见，落在限定的部门里一并收窄（含工号为空的兜底——NULL NOT IN 语义是 NULL，
    不显式处理会被整行过滤掉）。调用方不给部门列时无从判断归属，按最严处理：只认可见集。

    scoped_departments（review 2nd-2）：查询行的部门列不等于档案部门时（合同台账的合同行
    带的是签约时的部门快照），名单外分支必须同时要求档案部门落在范围内——只判「不在限定
    部门」会把档案已调出范围的人留在列表里，点详情 `_archive_visible` 却 403。传了就与
    单人校验同源：档案部门 ∈ scoped 且 ∉ restricted。不传 = 查询本身已按范围部门过滤
    （apply_list_scope 那批调用方），维持只判 restricted。
    """
    in_visible: ColumnElement[bool] = number_column.in_(visible)
    if department_column is None or not restricted_departments:
        return in_visible
    roster_numbers = (
        select(TrainingRosterProfile.employee_number)
        .where(TrainingRosterProfile.is_deleted.is_(False))
    )
    outside = or_(number_column.is_(None), number_column.notin_(roster_numbers))
    if scoped_departments is not None:
        outside = and_(outside, department_column.in_(scoped_departments))
    return or_(
        in_visible,
        and_(outside, department_column.notin_(restricted_departments)),
    )
