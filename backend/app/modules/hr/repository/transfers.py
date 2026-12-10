"""员工异动记录数据访问。"""

from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.hr.models import Employee, TransferRecord


class TransferRepository:
    """员工异动记录（hr.transfer_records）的查询与写入。"""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get_employee(self, employee_id: UUID) -> Employee | None:
        """按 ID 查询未删除员工（异动的数据范围校验用）。"""
        return (await self.session.execute(
            select(Employee).where(Employee.id == employee_id, Employee.is_deleted == False)  # noqa: E712
        )).scalar_one_or_none()

    async def list_by_employee(
        self, *, employee_id: UUID, page: int, page_size: int,
    ) -> tuple[list[TransferRecord], int]:
        """按员工查询异动记录（按生效日期倒序分页）。"""
        base = select(TransferRecord).where(
            TransferRecord.employee_id == employee_id, TransferRecord.is_deleted == False  # noqa: E712
        )
        total = (await self.session.execute(select(func.count()).select_from(base.subquery()))).scalar() or 0
        r = await self.session.execute(
            base.order_by(TransferRecord.effective_date.desc()).offset((page - 1) * page_size).limit(page_size)
        )
        return list(r.scalars().all()), total

    async def create(self, record: TransferRecord) -> TransferRecord:
        self.session.add(record)
        await self.session.flush()
        return record
