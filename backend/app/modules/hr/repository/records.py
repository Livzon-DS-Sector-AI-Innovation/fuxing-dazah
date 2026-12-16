"""老厂三张台账的数据访问。"""

from typing import TYPE_CHECKING, Any
from uuid import UUID

from sqlalchemy import asc, desc, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.modules.hr.models.employee import Employee
from app.modules.hr.models.records import (
    DepartureRecord,
    OffboardingRecord,
    OnboardingRecord,
)

if TYPE_CHECKING:
    from app.modules.hr.deps import HrAccessContext


class OffboardingRecordRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get_by_id(self, record_id: UUID) -> OffboardingRecord | None:
        result = await self.session.execute(
            select(OffboardingRecord)
            .where(OffboardingRecord.id == record_id, OffboardingRecord.is_deleted.is_(False))
            .options(selectinload(OffboardingRecord.employee))
        )
        return result.scalar_one_or_none()

    async def list_records(
        self,
        *,
        employee_id: UUID | None = None,
        keyword: str | None = None,
        page: int = 1,
        page_size: int = 20,
    ) -> tuple[list[OffboardingRecord], int]:
        stmt = (
            select(OffboardingRecord)
            .where(OffboardingRecord.is_deleted.is_(False))
            .options(selectinload(OffboardingRecord.employee))
        )

        if employee_id:
            stmt = stmt.where(OffboardingRecord.employee_id == employee_id)
        if keyword:
            stmt = stmt.join(Employee).where(
                Employee.name.ilike(f"%{keyword}%")
                | Employee.employee_number.ilike(f"%{keyword}%")
            )

        count_stmt = select(func.count()).select_from(stmt.subquery())
        total_result = await self.session.execute(count_stmt)
        total = total_result.scalar() or 0

        stmt = stmt.order_by(desc(OffboardingRecord.created_at))
        stmt = stmt.offset((page - 1) * page_size).limit(page_size)

        result = await self.session.execute(stmt)
        return list(result.scalars().all()), total

    async def list_records_scoped(
        self,
        *,
        hr_scope: "HrAccessContext",
        employee_id: UUID | None = None,
        keyword: str | None = None,
        page: int = 1,
        page_size: int = 20,
    ) -> tuple[list[OffboardingRecord], int]:
        """数据范围受限的离职记录列表：join 员工表强制收敛到授权部门/本人。"""
        # 数据范围受限：离职记录无部门字段，join 员工表强制收敛到本部门/本人
        stmt = (
            select(OffboardingRecord)
            .where(OffboardingRecord.is_deleted == False)  # noqa: E712
            .options(selectinload(OffboardingRecord.employee))
            .join(Employee, OffboardingRecord.employee_id == Employee.id)
        )
        if employee_id:
            stmt = stmt.where(OffboardingRecord.employee_id == employee_id)
        if keyword:
            stmt = stmt.where(Employee.name.ilike(f"%{keyword}%") | Employee.employee_number.ilike(f"%{keyword}%"))
        stmt = hr_scope.apply_list_scope(stmt, Employee)
        total = (await self.session.execute(select(func.count()).select_from(stmt.subquery()))).scalar() or 0
        records = list((await self.session.execute(
            stmt.order_by(OffboardingRecord.created_at.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )).scalars().all())
        return records, total

    async def create(self, record: OffboardingRecord) -> OffboardingRecord:
        self.session.add(record)
        await self.session.flush()
        return record

    async def update(self, record: OffboardingRecord) -> OffboardingRecord:
        await self.session.flush()
        result = await self.session.execute(select(OffboardingRecord).where(OffboardingRecord.id == record.id))
        return result.scalar_one()

    async def soft_delete(self, record: OffboardingRecord) -> None:
        record.is_deleted = True
        await self.session.flush()


class OnboardingRecordRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get_by_id(self, record_id: UUID) -> OnboardingRecord | None:
        result = await self.session.execute(
            select(OnboardingRecord).where(
                OnboardingRecord.id == record_id,
                OnboardingRecord.is_deleted.is_(False),
            )
        )
        return result.scalar_one_or_none()

    async def list_records(
        self,
        *,
        department: str | None = None,
        position: str | None = None,
        is_employed: str | None = None,
        year: int | None = None,
        keyword: str | None = None,
        page: int = 1,
        page_size: int = 20,
        sort_by: str = "hire_date",
        sort_order: str = "desc",
    ) -> tuple[list[Any], int]:
        """入职台账列表视图：数据源=员工档案（飞书全量镜像，按入职年份自动归类），
        台账表只按工号补充 source（系统审批/飞书同步/招聘入职）。"""
        stmt = select(Employee).where(Employee.is_deleted.is_(False))

        # 年份归类：按入职日期所在年份筛选
        if year:
            stmt = stmt.where(func.extract("year", Employee.hire_date) == year)

        if department:
            stmt = stmt.where(Employee.department == department)
        if position:
            stmt = stmt.where(Employee.position.ilike(f"%{position}%"))
        if is_employed:
            # 员工档案无 is_employed 列，按 status 派生：非「离职」即在职
            if is_employed == "是":
                stmt = stmt.where(or_(Employee.status != "离职", Employee.status.is_(None)))
            else:
                stmt = stmt.where(Employee.status == "离职")
        if keyword:
            stmt = stmt.where(
                Employee.name.ilike(f"%{keyword}%")
                | Employee.employee_number.ilike(f"%{keyword}%")
            )

        count_stmt = select(func.count()).select_from(stmt.subquery())
        sort_column = getattr(Employee, sort_by, Employee.hire_date)
        order_func = desc if sort_order == "desc" else asc
        data_stmt = (
            stmt.order_by(order_func(sort_column).nulls_last())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )

        total_result = await self.session.execute(count_stmt)
        total = total_result.scalar() or 0

        data_result = await self.session.execute(data_stmt)
        employees = list(data_result.scalars().all())
        return employees, total

    async def ledger_sources(self, employee_numbers: list[str]) -> dict[str, str]:
        """按工号聚合台账记录的 source（每工号取 created_at 最新一条）。"""
        if not employee_numbers:
            return {}
        latest = (
            select(
                OnboardingRecord.employee_number,
                OnboardingRecord.source,
            )
            .where(
                OnboardingRecord.is_deleted.is_(False),
                OnboardingRecord.employee_number.in_(employee_numbers),
            )
            .order_by(OnboardingRecord.employee_number, OnboardingRecord.created_at.desc())
            .subquery()
        )
        result = await self.session.execute(
            select(latest.c.employee_number, latest.c.source).distinct(latest.c.employee_number)
        )
        return {row[0]: row[1] for row in result.all() if row[1]}

    async def create(self, record: OnboardingRecord) -> OnboardingRecord:
        self.session.add(record)
        await self.session.flush()
        return record

    async def update(self, record: OnboardingRecord) -> OnboardingRecord:
        await self.session.flush()
        result = await self.session.execute(select(OnboardingRecord).where(OnboardingRecord.id == record.id))
        return result.scalar_one()

    async def list_hire_years(self, departments: set[str] | None = None) -> list[int]:
        """聚合员工档案中入职日期的可用年份（降序），供筛选下拉。"""
        stmt = select(func.extract("year", Employee.hire_date).label("year")).where(
            Employee.is_deleted.is_(False),
            Employee.hire_date.isnot(None),
        )
        if departments is not None:
            stmt = stmt.where(Employee.department.in_(departments))
        stmt = stmt.distinct().order_by(func.extract("year", Employee.hire_date).desc())
        result = await self.session.execute(stmt)
        return [int(row.year) for row in result.all()]

    async def count_total(self) -> int:
        result = await self.session.execute(
            select(func.count()).where(OnboardingRecord.is_deleted.is_(False))
        )
        return result.scalar() or 0

    async def soft_delete(self, record: OnboardingRecord) -> None:
        record.is_deleted = True
        await self.session.flush()


class DepartureRecordRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get_by_id(self, record_id: UUID) -> DepartureRecord | None:
        result = await self.session.execute(
            select(DepartureRecord).where(
                DepartureRecord.id == record_id,
                DepartureRecord.is_deleted.is_(False),
            )
        )
        return result.scalar_one_or_none()

    async def find_unique_employee_by_name(self, name: str) -> Employee | None:
        """按姓名查唯一在职/离职未删员工：同名多人或查不到都返回 None（证明字段不做猜测）。"""
        emp_rows = list((await self.session.execute(
            select(Employee).where(Employee.name == name, Employee.is_deleted == False)  # noqa: E712
        )).scalars().all())
        return emp_rows[0] if len(emp_rows) == 1 else None

    async def list_records(
        self,
        *,
        department: str | None = None,
        departments: set[str] | None = None,
        offboarding_type: str | None = None,
        keyword: str | None = None,
        page: int = 1,
        page_size: int = 20,
        sort_by: str = "offboarding_date",
        sort_order: str = "desc",
    ) -> tuple[list[DepartureRecord], int]:
        stmt = select(DepartureRecord).where(DepartureRecord.is_deleted.is_(False))

        if departments:
            # 多部门数据范围：SQL 层过滤（先过滤后分页）
            stmt = stmt.where(DepartureRecord.department.in_(departments))
        elif department:
            stmt = stmt.where(DepartureRecord.department == department)
        if offboarding_type:
            stmt = stmt.where(DepartureRecord.offboarding_type == offboarding_type)
        if keyword:
            stmt = stmt.where(
                DepartureRecord.name.ilike(f"%{keyword}%")
                | DepartureRecord.department.ilike(f"%{keyword}%")
                | DepartureRecord.position.ilike(f"%{keyword}%")
            )

        count_stmt = select(func.count()).select_from(stmt.subquery())
        sort_column = getattr(DepartureRecord, sort_by, DepartureRecord.offboarding_date)
        order_func = desc if sort_order == "desc" else asc
        data_stmt = (
            stmt.order_by(order_func(sort_column))
            .offset((page - 1) * page_size)
            .limit(page_size)
        )

        total_result = await self.session.execute(count_stmt)
        total = total_result.scalar() or 0

        data_result = await self.session.execute(data_stmt)
        return list(data_result.scalars().all()), total

    async def get_filter_options(
        self, *, departments: set[str] | None = None
    ) -> dict[str, list[str]]:
        """聚合部门/离职类型的现有取值，作为筛选下拉选项（跟随飞书源表变化）。"""
        stmt = (
            select(DepartureRecord.department, DepartureRecord.offboarding_type)
            .where(DepartureRecord.is_deleted.is_(False))
        )
        if departments:
            stmt = stmt.where(DepartureRecord.department.in_(departments))
        rows = (await self.session.execute(stmt)).all()
        dept_values = {r.department for r in rows} - {None, ""}
        type_values = {r.offboarding_type for r in rows} - {None, ""}
        return {
            "departments": sorted(dept_values),
            "offboarding_types": sorted(type_values),
        }

    async def create(self, record: DepartureRecord) -> DepartureRecord:
        self.session.add(record)
        await self.session.flush()
        return record

    async def update(self, record: DepartureRecord) -> DepartureRecord:
        await self.session.flush()
        result = await self.session.execute(select(DepartureRecord).where(DepartureRecord.id == record.id))
        return result.scalar_one()

    async def count_total(self) -> int:
        result = await self.session.execute(
            select(func.count()).where(DepartureRecord.is_deleted.is_(False))
        )
        return result.scalar() or 0

    async def soft_delete(self, record: DepartureRecord) -> None:
        record.is_deleted = True
        await self.session.flush()
