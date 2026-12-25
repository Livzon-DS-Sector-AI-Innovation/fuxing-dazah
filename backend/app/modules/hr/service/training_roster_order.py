"""培训人员名单的排序：部门按培训系统的部门顺序，部门内按职位由高到低、同小组排在一起。

2026-12-11 用户口径（附了人事排好序的员工总台账作参照，当天两轮）：名单按职位由高到低排；
部门内分多个小组的（如 QC 分仪器组、理化组等），同一个组的要排在一起，组长排在各组最前面。依次：

1. 培训部门的顺序（training_department_order，不变）；
2. 部门内手动顺序（sort_order，2026-12-25「调整顺序」抽屉整部门快照写入）：调过的部门
   按快照 1..N 排，快照之外的人（新同步进名单、改部门过来、复活，都是 NULL）排部门末尾、
   彼此再按下面的自动序；没调过的部门整列 NULL，落到自动序、与历史行为完全一致；
3. 报表用职级：总经理级及以上 → 总监级 → 经理级 → 其他人员（部门领导仍在最前）；
4. 小组（名单「岗位类别」）：同一组连在一起；组与组之间按「组里职位最高的人」排
   （部门领导所在的「管理」组自然靠前），一样高时按组的名称；
5. 组内：组长 / 班长（副职在后）排最前，其余按职级（M 序列在 S 序列之前，同序列数字大的在前，
   实习生 / 没填的最后）；
6. 工号。

排序在数据库侧做（名单分页）：名单页、下载名单、花名册 / 个人培训登记表取人都走同一个
名单查询，共用这个顺序。

review 8（性能）：第 3 键「组里职位最高的人」此前是关联子查询——外层每一行都回查一次
整组（1291 行名单实测 2407ms，执行计划逐行子计划，分页躲不开）。改为 GROUP BY 派生表
（部门 + 岗位类别 → 组内最高排序位）一次聚合，名单查询 LEFT JOIN 上它。
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import Select, and_, func, select
from sqlalchemy.sql.selectable import Subquery

from app.modules.hr.employee_sync.report_level import (
    group_leader_rank_sql,
    level_rank_sql,
    position_rank_sql,
    report_level_rank_sql,
    report_level_sql,
)
from app.modules.hr.models import TrainingRosterProfile
from app.modules.hr.service.training_department_order import (
    training_department_order_sql,
)


def _group_position_rank_table() -> Subquery:
    """小组排序位派生表：一次 GROUP BY 算出「部门 + 岗位类别 → 组内最高排序位」。

    按部门 + 岗位类别聚合名单上整个组的人，不受当前筛选影响——筛掉领导、只看某一职级时，
    小组之间的先后和完整名单保持一致。没填岗位类别的算一组。
    """
    rank = position_rank_sql(
        report_level_rank_sql(report_level_sql(
            TrainingRosterProfile.level, TrainingRosterProfile.duty,
            TrainingRosterProfile.job_category,
        )),
        level_rank_sql(TrainingRosterProfile.level),
    )
    # coalesce 表达式必须 SELECT / GROUP BY 复用同一个对象：分开构造会生成两个不同绑参名，
    # PostgreSQL 按语法匹配 GROUP BY 表达式时对不上，报 job_category 未聚合
    job_category = func.coalesce(TrainingRosterProfile.job_category, "")
    return (
        select(
            TrainingRosterProfile.department.label("department"),
            job_category.label("job_category"),
            func.max(rank).label("group_rank"),
        )
        .where(TrainingRosterProfile.is_deleted.is_(False))
        .group_by(TrainingRosterProfile.department, job_category)
        .subquery()
    )


def apply_training_roster_order(stmt: Select[Any]) -> Select[Any]:
    """名单查询：LEFT JOIN 小组排序位派生表，并按完整顺序排序（键依次生效，见模块说明）。"""
    group_rank = _group_position_rank_table()
    stmt = stmt.outerjoin(
        group_rank,
        and_(
            group_rank.c.department == TrainingRosterProfile.department,
            group_rank.c.job_category == func.coalesce(TrainingRosterProfile.job_category, ""),
        ),
    )
    report_level = report_level_sql(
        TrainingRosterProfile.level, TrainingRosterProfile.duty, TrainingRosterProfile.job_category,
    )
    return stmt.order_by(
        training_department_order_sql(TrainingRosterProfile.department),
        # 手动顺序优先于职位自动序：调整是整部门快照（1..N），NULL 的人（快照之后
        # 新进名单 / 改部门过来 / 复活）排部门末尾、再按自动序；没调过的部门整列
        # NULL，全部落到自动序、与历史行为一致（PG 的 ASC 本就把 NULL 排最后，
        # 这里显式声明）
        TrainingRosterProfile.sort_order.asc().nulls_last(),
        report_level_rank_sql(report_level).desc(),
        func.coalesce(group_rank.c.group_rank, 0).desc(),
        TrainingRosterProfile.job_category.asc(),
        group_leader_rank_sql(TrainingRosterProfile.duty).asc(),
        level_rank_sql(TrainingRosterProfile.level).desc(),
        TrainingRosterProfile.employee_number.asc(),
    )
