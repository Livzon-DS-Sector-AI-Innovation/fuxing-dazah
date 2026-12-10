"""编制（部门定编 / 在编统计）数据访问。"""

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.hr.models.employee import Employee
from app.modules.hr.models.organization import HeadcountPlan


class HeadcountRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def list_plans(self) -> list[HeadcountPlan]:
        """全部活跃定编计划（按排序号 + 部门名）。"""
        return list((await self.session.execute(
            select(HeadcountPlan)
            .where(HeadcountPlan.is_deleted.is_(False))
            .order_by(HeadcountPlan.sort_order, HeadcountPlan.department)
        )).scalars().all())

    async def active_counts_by_department(self, *, excluded_status: str) -> dict[str, int]:
        """在编统计：未软删且状态非 excluded_status（离职不计）的员工，按体现部门分组。"""
        active_rows = (await self.session.execute(
            select(Employee.department, func.count(Employee.id))
            .where(
                Employee.is_deleted.is_(False),
                Employee.status != excluded_status,
            )
            .group_by(Employee.department)
        )).all()
        return {dept: int(cnt) for dept, cnt in active_rows}

    async def known_departments(self) -> set[str]:
        """员工表全量部门名（含「只剩离职员工」的部门，用于 matched 判断）。"""
        return {
            str(row[0])
            for row in (await self.session.execute(
                select(Employee.department).where(
                    Employee.is_deleted.is_(False),
                    Employee.department.is_not(None),
                ).distinct()
            )).all()
            if row[0]
        }
