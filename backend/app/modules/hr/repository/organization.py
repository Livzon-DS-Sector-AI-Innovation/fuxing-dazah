"""部门数据访问。"""

from uuid import UUID

from sqlalchemy import asc, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.hr.models.organization import HrDepartment


class DepartmentRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get_by_id(self, department_id: UUID) -> HrDepartment | None:
        result = await self.session.execute(
            select(HrDepartment).where(HrDepartment.id == department_id, HrDepartment.is_deleted.is_(False))
        )
        return result.scalar_one_or_none()

    async def get_by_code(self, code: str) -> HrDepartment | None:
        # 包含已删除记录，确保唯一性检查覆盖软删除数据
        result = await self.session.execute(
            select(HrDepartment).where(HrDepartment.code == code)
        )
        return result.scalar_one_or_none()

    async def list_departments(
        self,
        *,
        keyword: str | None = None,
        page: int = 1,
        page_size: int = 20,
    ) -> tuple[list[HrDepartment], int]:
        stmt = select(HrDepartment).where(HrDepartment.is_deleted.is_(False))

        if keyword:
            stmt = stmt.where(
                HrDepartment.name.ilike(f"%{keyword}%")
                | HrDepartment.code.ilike(f"%{keyword}%")
            )

        count_stmt = select(func.count()).select_from(stmt.subquery())
        total_result = await self.session.execute(count_stmt)
        total = total_result.scalar() or 0

        stmt = stmt.order_by(asc(HrDepartment.created_at))
        stmt = stmt.offset((page - 1) * page_size).limit(page_size)

        result = await self.session.execute(stmt)
        return list(result.scalars().all()), total

    async def create(self, department: HrDepartment) -> HrDepartment:
        self.session.add(department)
        await self.session.flush()
        return department

    async def update(self, department: HrDepartment) -> HrDepartment:
        await self.session.flush()
        result = await self.session.execute(select(HrDepartment).where(HrDepartment.id == department.id))
        return result.scalar_one()

    async def soft_delete(self, department: HrDepartment) -> None:
        department.is_deleted = True
        await self.session.flush()
