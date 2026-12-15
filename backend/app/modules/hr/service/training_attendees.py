"""受训人员口径：培训材料取人、病假 / 产假人数统一读培训人员名单的「员工状态」。

2026-12-11 用户口径：利用名单的「员工状态」，非在岗的人（病假 / 产假 / 事假等）自动排除在
花名册（受训名单）之外，人数关联写入培训效果评估表的「缺席原因」栏。

- 能出席 = 名单上的非离职 / 非待审批人员里，员工状态为在岗的；
- 病假 / 产假 / 事假人数 = 同样范围内员工状态对应的人数（离职的人不算请假）；
- 评估表「事假」栏 = 名单上标了事假的人 + 应到而未到的人（应到人数里本来就不含请假的人）。

此前这些统计读的是「人员状态」里的病假 / 产假：那一列恒跟随员工档案、名单上改不了，
同步启用后没有入口能标成病假 / 产假，统计一直是 0。名单页、花名册、培训通知 / 签到表 /
评估表（通知页、SOP 全套材料、厂级一二级材料）都从这里取口径；前端同口径的实现在
lib/hr/trainingAttendees.ts，改规则两边一起改。
"""

from __future__ import annotations

import logging
from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from sqlalchemy import ColumnElement, func, select
from sqlalchemy.ext.asyncio import AsyncSession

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
) -> LeaveCounts:
    """按体现部门（或给定工号）统计名单上的病假 / 产假 / 事假人数，没人是 0。

    只认体现部门；「厂级」= 全厂培训，取写了真实体现部门的人（「未分类」不算）。
    employee_numbers 提供时只统计名单内的人——厂级一级培训的应出席名单是合成名单
    （勾选部门全员 + 三角色），按全厂统计口径不再适用。部门、工号都没给时不去查，返回 0。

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
