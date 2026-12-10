"""职位（编制）数据访问。"""

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.hr.models.organization import HrPosition
from app.modules.hr.models.training import PositionTraining


class PositionRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def list_positions(
        self,
        *,
        department: str | None = None,
        scoped_departments: list[str] | None = None,
        empty_scope: bool = False,
    ) -> list[HrPosition]:
        """活跃职位列表，可按部门 / 授权部门集合收敛（empty_scope 表示无部门口径，返回空列表）。"""
        q = select(HrPosition).where(HrPosition.is_deleted.is_(False))
        if department:
            q = q.where(HrPosition.department == department)
        elif scoped_departments:
            q = q.where(HrPosition.department.in_(scoped_departments))
        elif empty_scope:
            q = q.where(HrPosition.id.is_(None))  # self_only 等无部门口径：空列表
        q = q.order_by(HrPosition.sort_order)

        result = await self.session.execute(q)
        return list(result.scalars().all())

    async def list_training_categories(self) -> list[PositionTraining]:
        """全部活跃且非空的岗位培训配置（service 按「部门×岗位」过滤组装）。"""
        pt_q = select(PositionTraining).where(
            PositionTraining.is_deleted == False,  # noqa: E712
            PositionTraining.training_category != "",
        )
        return list((await self.session.execute(pt_q)).scalars().all())

    async def get_active_by_department_and_name(
        self, department: str, name: str,
    ) -> HrPosition | None:
        """按部门 + 职位名取一行活跃职位（新建时做同名唯一性校验）。"""
        result = await self.session.execute(
            select(HrPosition).where(
                HrPosition.department == department,
                HrPosition.name == name,
                HrPosition.is_deleted == False,  # noqa: E712
            )
        )
        return result.scalars().first()

    async def list_active_by_department_and_name(
        self, department: str, name: str,
    ) -> list[HrPosition]:
        """按部门 + 职位名取全部活跃职位行（历史数据可能有重复活跃行）。"""
        result = await self.session.execute(
            select(HrPosition).where(
                HrPosition.department == department,
                HrPosition.name == name,
                HrPosition.is_deleted == False,  # noqa: E712
            )
        )
        return list(result.scalars().all())

    async def create(self, position: HrPosition) -> HrPosition:
        self.session.add(position)
        await self.session.flush()
        return position

    async def update_headcounts(
        self, positions: list[HrPosition], headcount: int | None,
    ) -> None:
        """把同一「部门 + 职位名」的全部活跃行统一更新编制人数后 flush。"""
        for pos in positions:
            pos.headcount = headcount
        await self.session.flush()

    async def soft_delete_linked(self, department: str, position_name: str) -> None:
        """按部门 + 职位名软删岗位培训配置与 SOP 目录条目（不做物理删除）。"""
        await self.session.execute(
            text("UPDATE hr.position_trainings SET is_deleted = true WHERE department = :d AND position_name = :p AND is_deleted = false"),
            {"d": department, "p": position_name},
        )
        await self.session.execute(
            text("UPDATE hr.sop_catalog SET is_deleted = true WHERE department = :d AND position_name = :p AND is_deleted = false"),
            {"d": department, "p": position_name},
        )

    async def soft_delete(self, positions: list[HrPosition]) -> None:
        """软删给定职位行后 flush（保留历史可恢复）。"""
        for pos in positions:
            pos.is_deleted = True
        await self.session.flush()

    async def list_active_departments(self) -> set[str]:
        """活跃职位涉及的部门名集合（去重、按名称排序交给 service）。"""
        depts = {row[0] for row in (await self.session.execute(
            select(HrPosition.department).where(HrPosition.is_deleted == False).distinct().order_by(HrPosition.department)  # noqa: E712
        )).all()}
        return depts
