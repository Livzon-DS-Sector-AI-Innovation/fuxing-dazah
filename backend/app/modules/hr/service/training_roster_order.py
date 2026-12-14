"""培训人员名单的排序：部门按培训系统的部门顺序，部门内按职位由高到低、同小组排在一起。

2026-12-11 用户口径（附了人事排好序的员工总台账作参照，当天两轮）：名单按职位由高到低排；
部门内分多个小组的（如 QC 分仪器组、理化组等），同一个组的要排在一起，组长排在各组最前面。依次：

1. 培训部门的顺序（training_department_order，不变）；
2. 报表用职级：总经理级及以上 → 总监级 → 经理级 → 其他人员（部门领导仍在最前）；
3. 小组（名单「岗位类别」）：同一组连在一起；组与组之间按「组里职位最高的人」排
   （部门领导所在的「管理」组自然靠前），一样高时按组的名称；
4. 组内：组长 / 班长（副职在后）排最前，其余按职级（M 序列在 S 序列之前，同序列数字大的在前，
   实习生 / 没填的最后）；
5. 工号。

排序在数据库侧做（名单分页）：名单页、下载名单、花名册 / 个人培训登记表取人都走同一个
名单查询，共用这个顺序。
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from sqlalchemy import ColumnElement, ScalarSelect, func, select
from sqlalchemy.orm import aliased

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


def _group_position_rank() -> ScalarSelect[Any]:
    """小组的排序位：这个部门里同岗位类别的人中，最高的「报表用职级 + 职级」。

    按部门 + 岗位类别回查名单上整个组的人，不受当前筛选影响——筛掉领导、只看某一职级时，
    小组之间的先后和完整名单保持一致。没填岗位类别的算一组。
    """
    member = aliased(TrainingRosterProfile)
    rank = position_rank_sql(
        report_level_rank_sql(report_level_sql(member.level, member.duty, member.job_category)),
        level_rank_sql(member.level),
    )
    return (
        select(func.max(rank))
        .where(
            member.department == TrainingRosterProfile.department,
            func.coalesce(member.job_category, "") == func.coalesce(TrainingRosterProfile.job_category, ""),
            member.is_deleted.is_(False),
        )
        .correlate(TrainingRosterProfile)
        .scalar_subquery()
    )


def training_roster_order() -> Sequence[ColumnElement[Any]]:
    """名单查询的 order_by 键（依次生效），见模块说明。"""
    report_level = report_level_sql(
        TrainingRosterProfile.level, TrainingRosterProfile.duty, TrainingRosterProfile.job_category,
    )
    return [
        training_department_order_sql(TrainingRosterProfile.department),
        report_level_rank_sql(report_level).desc(),
        func.coalesce(_group_position_rank(), 0).desc(),
        TrainingRosterProfile.job_category.asc(),
        group_leader_rank_sql(TrainingRosterProfile.duty).asc(),
        level_rank_sql(TrainingRosterProfile.level).desc(),
        TrainingRosterProfile.employee_number.asc(),
    ]
