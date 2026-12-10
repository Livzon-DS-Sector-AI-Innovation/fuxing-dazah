"""员工自定义分类服务。"""

from collections.abc import Sequence
from typing import Any
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import Row
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.hr.deps import HrAccessContext
from app.modules.hr.models import EmployeeClassification
from app.modules.hr.repository.employee_classifications import (
    EmployeeClassificationRepository,
)
from app.modules.hr.schemas.employee_classifications import (
    EmployeeClassificationCreate,
    EmployeeClassificationRemoveMembers,
    EmployeeClassificationRename,
)


class EmployeeClassificationService:
    """员工自定义分类服务：清单维护与成员管理（成员 = 同名标签）。"""

    def __init__(self, session: AsyncSession) -> None:
        self.repo = EmployeeClassificationRepository(session)

    async def list_classifications(
        self, hr_scope: HrAccessContext,
    ) -> tuple[list[EmployeeClassification], dict[str, int]]:
        """当前用户的分类清单与名下各标签的人数。"""
        creator = hr_scope.user.name or hr_scope.user.employee_no or ""
        rows = await self.repo.list_by_creator(creator)
        counts = await self.repo.list_tag_counts(creator)
        return rows, counts

    async def create_classification(
        self, payload: EmployeeClassificationCreate, hr_scope: HrAccessContext,
    ) -> EmployeeClassification:
        """新增分类。名称去空白后必填；同名分类只允许一条。"""
        creator = hr_scope.user.name or hr_scope.user.employee_no or ""
        name = payload.name.strip()
        if not name:
            raise HTTPException(400, "分类名称不能为空")
        exist = await self.repo.find_active_by_name(creator, name)
        if exist:
            raise HTTPException(400, "该分类已存在")
        return await self.repo.create(name, creator)

    async def rename_classification(
        self,
        class_id: UUID,
        payload: EmployeeClassificationRename,
        hr_scope: HrAccessContext,
    ) -> tuple[dict[str, str], bool]:
        """分类改名。标签只按名称关联（无外键），同名标签须一并改，否则成员全部失联。

        返回 (响应 data, 是否实际改名)：名称未变化时只回显不落库。
        """
        creator = hr_scope.user.name or hr_scope.user.employee_no or ""
        c = await self.repo.get_by_id(class_id, creator)
        if not c:
            raise HTTPException(404, "分类不存在")
        new_name = payload.name.strip()
        if not new_name:
            raise HTTPException(400, "分类名称不能为空")
        if len(new_name) > 64:
            raise HTTPException(400, "分类名称不能超过 64 个字符")
        if new_name == c.name:
            return {"id": str(c.id), "name": c.name}, False
        exist = await self.repo.find_active_by_name(creator, new_name)
        if exist:
            raise HTTPException(400, "该分类已存在")
        await self.repo.soft_delete_conflicting_new_tags(old=c.name, new=new_name, cb=creator)
        await self.repo.rename_tags(old=c.name, new=new_name, cb=creator)
        c.name = new_name
        await self.repo.commit()
        return {"id": str(c.id), "name": new_name}, True

    async def list_members(
        self, class_id: UUID, hr_scope: HrAccessContext,
    ) -> Sequence[Row[Any]]:
        """查看某分类下收纳的具体人员。"""
        creator = hr_scope.user.name or hr_scope.user.employee_no or ""
        c = await self.repo.get_by_id(class_id, creator)
        if not c:
            raise HTTPException(404, "分类不存在")
        return await self.repo.list_members(tn=c.name, cb=creator)

    async def remove_members(
        self,
        class_id: UUID,
        payload: EmployeeClassificationRemoveMembers,
        hr_scope: HrAccessContext,
    ) -> int:
        """把选中的人员从该分类中移除（仅解除分类，不影响员工档案）。"""
        creator = hr_scope.user.name or hr_scope.user.employee_no or ""
        c = await self.repo.get_by_id(class_id, creator)
        if not c:
            raise HTTPException(404, "分类不存在")
        emp_nos = [str(x).strip() for x in payload.employee_numbers if str(x).strip()]
        if not emp_nos:
            raise HTTPException(400, "请选择要移除的人员")
        removed = await self.repo.soft_delete_member_tags(tn=c.name, cb=creator, nos=emp_nos)
        await self.repo.commit()
        return removed

    async def delete_classification(
        self, class_id: UUID, hr_scope: HrAccessContext,
    ) -> None:
        """删除分类清单项，同时解除该分类下所有员工的标签。"""
        creator = hr_scope.user.name or hr_scope.user.employee_no or ""
        c = await self.repo.get_by_id(class_id, creator)
        if not c:
            raise HTTPException(404, "分类不存在")
        self.repo.mark_deleted(c)
        await self.repo.soft_delete_tags_by_name(tn=c.name, cb=creator)
        await self.repo.commit()
