"""邮件通知记录数据访问。"""

from typing import TYPE_CHECKING

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.hr.models.employee import Employee
from app.modules.hr.models.settings import EmailLog

if TYPE_CHECKING:
    from app.modules.hr.deps import HrAccessContext


class EmailLogRepository:
    """email_logs 查询（通知记录页）。"""

    @staticmethod
    async def list_logs(
        session: AsyncSession,
        page: int,
        page_size: int,
        hr_scope: "HrAccessContext | None" = None,
    ) -> tuple[int, list[EmailLog]]:
        stmt = select(EmailLog).where(EmailLog.is_deleted.is_(False))
        if hr_scope is not None and not hr_scope.is_unrestricted:
            # 范围受限：离职证明按 employee_id 关联员工部门过滤；
            # offer 邮件无员工归属（employee_id 为空），对受限用户隐藏
            stmt = hr_scope.apply_list_scope(stmt, Employee).where(
                EmailLog.employee_id == Employee.id
            )
        total = (
            await session.execute(select(func.count()).select_from(stmt.subquery()))
        ).scalar() or 0
        rows = list(
            (await session.execute(
                stmt.order_by(EmailLog.created_at.desc())
                .offset((page - 1) * page_size)
                .limit(page_size)
            )).scalars().all()
        )
        return total, rows
