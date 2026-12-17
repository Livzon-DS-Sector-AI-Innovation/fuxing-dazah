"""多部门访问授权与培训管理员候选的数据访问。"""

from collections.abc import Sequence
from typing import Any
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.hr.models import HrUserDepartmentAccess, TrainingRosterProfile
from app.platform.identity.models import User


class UserDepartmentAccessRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def list_training_admin_names(self) -> list[str]:
        """部门培训人员表中所有非空的 training_admin 值。"""
        from app.modules.hr.models import DeptTrainingPersonnel

        rows = (await self.session.execute(
            select(DeptTrainingPersonnel.training_admin).where(
                DeptTrainingPersonnel.is_deleted == False,  # noqa: E712
                DeptTrainingPersonnel.training_admin.isnot(None),
                DeptTrainingPersonnel.training_admin != "",
            )
        )).scalars().all()
        return [name for name in rows if name is not None]

    async def list_active_users_by_name(self) -> list[User]:
        """identity.users 全部未删除用户，按姓名排序。"""
        users = (await self.session.execute(
            select(User).where(
                User.is_deleted == False,  # noqa: E712
            ).order_by(User.name)
        )).scalars().all()
        return list(users)

    async def roster_people(self, employee_numbers: Sequence[str]) -> dict[str, tuple[str, str]]:
        """工号 → (姓名, 体现部门)，取自培训人员名单；名单上没有的工号不在返回里。

        授权列表把「指定人员」的工号显示成姓名、新增/修改授权时校验工号在名单上，都读这一份。
        """
        if not employee_numbers:
            return {}
        rows = (await self.session.execute(
            select(
                TrainingRosterProfile.employee_number,
                TrainingRosterProfile.name,
                TrainingRosterProfile.department,
            ).where(
                TrainingRosterProfile.employee_number.in_(employee_numbers),
                TrainingRosterProfile.is_deleted.is_(False),
            )
        )).all()
        return {number: (name, department or "") for number, name, department in rows}

    async def list_page(
        self, page: int, page_size: int,
    ) -> tuple[list[Any], int]:
        """授权记录分页（外连 identity 用户取姓名），返回（行列表, 总数）。"""
        base = (
            select(HrUserDepartmentAccess, User.name)
            .outerjoin(User, HrUserDepartmentAccess.user_id == User.id)
            .where(HrUserDepartmentAccess.is_deleted == False)  # noqa: E712
            .order_by(HrUserDepartmentAccess.created_at.desc())
        )
        total = (await self.session.execute(
            select(func.count()).select_from(base.subquery())
        )).scalar() or 0
        rows = (await self.session.execute(
            base.offset((page - 1) * page_size).limit(page_size)
        )).all()
        return list(rows), total

    async def find_active(self, user_id: UUID, department: str) -> HrUserDepartmentAccess | None:
        """同一用户同一部门的未删除授权（重复授权校验用）。"""
        return (await self.session.execute(
            select(HrUserDepartmentAccess).where(
                HrUserDepartmentAccess.user_id == user_id,
                HrUserDepartmentAccess.department == department,
                HrUserDepartmentAccess.is_deleted == False,  # noqa: E712
            )
        )).scalar_one_or_none()

    async def find_active_by_id(self, mapping_id: UUID) -> HrUserDepartmentAccess | None:
        return (await self.session.execute(
            select(HrUserDepartmentAccess).where(
                HrUserDepartmentAccess.id == mapping_id,
                HrUserDepartmentAccess.is_deleted == False,  # noqa: E712
            )
        )).scalar_one_or_none()

    async def find_by_id(self, mapping_id: UUID) -> HrUserDepartmentAccess:
        """按主键取授权记录（UPDATE 后重新查询再返回用）。"""
        return (await self.session.execute(
            select(HrUserDepartmentAccess).where(HrUserDepartmentAccess.id == mapping_id)
        )).scalar_one()

    def add(self, record: HrUserDepartmentAccess) -> None:
        self.session.add(record)
