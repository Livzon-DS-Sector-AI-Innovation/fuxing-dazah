"""邮件通知记录数据访问。"""

from typing import TYPE_CHECKING, Any
from uuid import UUID

from sqlalchemy import Select, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.hr.models.employee import Employee
from app.modules.hr.models.settings import EmailLog

if TYPE_CHECKING:
    from app.modules.hr.deps import HrAccessContext


class EmailLogRepository:
    """email_logs 查询 / 软删除（通知记录页）。"""

    @staticmethod
    def _visible(hr_scope: "HrAccessContext | None" = None) -> "Select[tuple[EmailLog]]":
        """未删除的通知记录；范围受限时再按员工归属部门收敛。

        范围受限：离职证明按 employee_id 关联员工部门过滤；
        offer 邮件无员工归属（employee_id 为空），对受限用户隐藏。
        列表与删除共用这一口径——列表里看得到的记录才能删。
        """
        stmt = select(EmailLog).where(EmailLog.is_deleted.is_(False))
        if hr_scope is not None and not hr_scope.is_unrestricted:
            stmt = hr_scope.apply_list_scope(stmt, Employee).where(
                EmailLog.employee_id == Employee.id
            )
        return stmt

    @staticmethod
    async def list_logs(
        session: AsyncSession,
        page: int,
        page_size: int,
        hr_scope: "HrAccessContext | None" = None,
    ) -> tuple[int, list[EmailLog]]:
        stmt = EmailLogRepository._visible(hr_scope)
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

    @staticmethod
    async def soft_delete(
        session: AsyncSession,
        ids: list[UUID],
        hr_scope: "HrAccessContext | None" = None,
    ) -> list[dict[str, Any]]:
        """软删除给定的通知记录，返回被删记录的摘要（接口层据此写审计日志）。

        已删除、不存在、不在数据范围内的 id 直接跳过。
        """
        rows = (await session.execute(
            EmailLogRepository._visible(hr_scope).where(EmailLog.id.in_(ids))
        )).scalars().all()
        # 改动前先取摘要：flush 后再读 ORM 属性会触发回读
        summary = [
            {
                "id": str(row.id),
                "email_type": row.email_type,
                "employee_name": row.employee_name,
                "recipient": row.recipient,
                "subject": row.subject,
                "status": row.status,
                "created_at": row.created_at.isoformat() if row.created_at else None,
            }
            for row in rows
        ]
        for row in rows:
            row.is_deleted = True
        await session.flush()
        return summary
