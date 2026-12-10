"""职位（编制）服务。"""

from typing import Any

from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.hr.deps import HrAccessContext
from app.modules.hr.models.organization import HrPosition
from app.modules.hr.repository.positions import PositionRepository
from app.modules.hr.schemas.positions import PositionCreate


class PositionService:
    def __init__(self, session: AsyncSession) -> None:
        self.repo = PositionRepository(session)

    async def list_positions(
        self, department: str | None, hr_scope: HrAccessContext,
    ) -> list[dict[str, Any]]:
        """返回职位列表，可按部门筛选，包含关联的培训大类（受限用户仅见授权部门）。"""
        # 数据范围收敛：受限用户只看到授权部门的岗位（否则岗位管理页
        # 能浏览全公司岗位/编制，写操作却被 403）
        if department:
            rows = await self.repo.list_positions(department=department)
        elif hr_scope.is_unrestricted:
            rows = await self.repo.list_positions()
        elif hr_scope.scoped_departments:
            rows = await self.repo.list_positions(
                scoped_departments=list(hr_scope.scoped_departments),
            )
        elif hr_scope.department:
            rows = await self.repo.list_positions(department=hr_scope.department)
        else:
            rows = await self.repo.list_positions(empty_scope=True)

        # 批量查询所有岗位关联的培训大类
        dept_pos_keys = {(r.department, r.name) for r in rows}
        pt_map: dict[tuple[str, str], list[str]] = {}
        if dept_pos_keys:
            for pt in await self.repo.list_training_categories():
                key = (pt.department, pt.position_name)
                if key in dept_pos_keys:
                    pt_map.setdefault(key, []).append(pt.training_category)

        return [
            {
                "id": str(r.id),
                "department": r.department,
                "name": r.name,
                "headcount": r.headcount,
                "categories": list(dict.fromkeys(pt_map.get((r.department, r.name), []))),
            }
            for r in rows
        ]

    async def create_position(self, data: PositionCreate) -> HrPosition:
        """手动新建一个职位，写入 hr.positions 表。"""
        # 服务端唯一性校验：客户端校验基于过期列表，两个管理员并发/删除后重建
        # 都可能产生第二行活跃同名岗位，按名删除/改编制会 MultipleResultsFound
        existing = await self.repo.get_active_by_department_and_name(data.department, data.name)
        if existing:
            raise HTTPException(409, "该部门下已存在同名职位")

        return await self.repo.create(
            HrPosition(department=data.department, name=data.name, headcount=data.headcount),
        )

    async def update_headcount(
        self, department: str, position_name: str, headcount: int | None,
    ) -> HrPosition:
        """更新职位编制人数（人力看板编制达成率数据源），返回第一行用于回显。"""
        # 历史数据可能存在重复活跃行：全部行统一更新（只改任意一行会让
        # 岗位管理页按 id 分行展示的重复行出现「改了 A 行刷新看 B 行变了」）
        positions = await self.repo.list_active_by_department_and_name(department, position_name)
        if not positions:
            raise HTTPException(404, "职位不存在")
        await self.repo.update_headcounts(positions, headcount)
        return positions[0]

    async def delete_by_name(self, department: str, position_name: str) -> None:
        """删除指定部门和名称的职位，同时清除关联的 SOP 目录条目。"""
        # 历史数据可能存在重复活跃行：全部软删（关联清理本来就是按名全量），
        # 不用 scalar_one_or_none 以免 MultipleResultsFound 500
        positions = await self.repo.list_active_by_department_and_name(department, position_name)
        if not positions:
            raise HTTPException(404, "职位不存在")
        # 软删除职位及关联培训内容（不做物理删除，保留历史可恢复）
        await self.repo.soft_delete_linked(department, position_name)
        await self.repo.soft_delete(positions)

    async def list_departments(self, hr_scope: HrAccessContext) -> list[str]:
        """职位表中所有部门；数据范围受限时与授权部门取交集。"""
        depts = await self.repo.list_active_departments()
        if hr_scope.scoped_departments:
            depts = depts & hr_scope.scoped_departments
        return sorted(depts)
