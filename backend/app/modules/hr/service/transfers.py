"""员工异动记录服务。"""

from uuid import UUID

from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.hr.deps import HrAccessContext
from app.modules.hr.models import TransferRecord
from app.modules.hr.repository.transfers import TransferRepository
from app.modules.hr.schemas.employee import TransferCreate


class TransferService:
    """员工异动记录服务：创建前校验数据范围，受限用户仅可操作授权范围内员工。"""

    def __init__(self, session: AsyncSession) -> None:
        self.repo = TransferRepository(session)

    async def list_for_employee(
        self,
        *,
        employee_id: UUID,
        page: int,
        page_size: int,
        hr_scope: HrAccessContext,
    ) -> tuple[list[TransferRecord], int]:
        """查询某员工的异动记录（分页）。受限用户须能访问该员工，否则 404 / 403。"""
        if not hr_scope.is_unrestricted:
            emp = await self.repo.get_employee(employee_id)
            if not emp:
                raise HTTPException(404, "员工不存在")
            hr_scope.ensure_can_access_employee(emp)
            await hr_scope.ensure_person_visible(self.repo.session, emp.employee_number)
        return await self.repo.list_by_employee(
            employee_id=employee_id, page=page, page_size=page_size,
        )

    async def create_transfer(
        self, payload: TransferCreate, hr_scope: HrAccessContext,
    ) -> TransferRecord:
        """新增异动记录。员工存在时先校验数据范围；历史员工补录允许员工不存在。"""
        emp = await self.repo.get_employee(payload.employee_id)
        if emp:
            hr_scope.ensure_can_access_employee(emp)
            await hr_scope.ensure_person_visible(self.repo.session, emp.employee_number)
        t = TransferRecord(
            employee_id=payload.employee_id,
            transfer_type=payload.transfer_type,
            from_department=payload.from_department,
            to_department=payload.to_department,
            from_position=payload.from_position,
            to_position=payload.to_position,
            effective_date=payload.effective_date,
            reason=payload.reason,
        )
        return await self.repo.create(t)
