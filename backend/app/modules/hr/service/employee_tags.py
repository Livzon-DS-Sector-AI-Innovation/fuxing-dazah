"""员工标签服务。"""

from collections.abc import Sequence
from typing import Any

from fastapi import HTTPException
from sqlalchemy import Row
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.hr.deps import HrAccessContext, _ensure_ledger_employee_in_scope
from app.modules.hr.repository.employee_tags import EmployeeTagRepository
from app.modules.hr.schemas.employee_tags import EmployeeTagSave


class EmployeeTagService:
    """员工标签服务：打标 / 移除、按创建人统计、按员工查询。"""

    def __init__(self, session: AsyncSession) -> None:
        self.repo = EmployeeTagRepository(session)

    async def list_tag_counts(self, hr_scope: HrAccessContext) -> Sequence[Row[tuple[str, int]]]:
        """当前用户创建的标签清单（含每个标签下的人数）。"""
        creator = hr_scope.user.name or hr_scope.user.employee_no or ""
        return await self.repo.list_tag_counts(creator)

    async def save_tag(self, payload: EmployeeTagSave, hr_scope: HrAccessContext) -> None:
        """打标 / 移除标签。走培训名单范围校验，越界抛 403。"""
        creator = hr_scope.user.name or hr_scope.user.employee_no or ""
        emp_no = payload.employee_number
        tag_name = payload.tag_name
        action = payload.action
        if not emp_no or not tag_name:
            raise HTTPException(400, "员工工号和标签名不能为空")
        await _ensure_ledger_employee_in_scope(self.repo.session, hr_scope, emp_no)
        if action == "remove":
            removed = await self.repo.remove_employee_tag(
                emp_no=emp_no, tag_name=tag_name, creator=creator,
            )
            if removed == 0:
                # 本人没打过这个标签、但别的创建人打过（2026-12-22 用户口径）：
                # 不同创建人的标签互相不可删除，报出来而不是静默成功
                foreign = await self.repo.count_foreign_active_rows(
                    emp_no=emp_no, tag_name=tag_name, creator=creator,
                )
                if foreign:
                    raise HTTPException(
                        400,
                        "该标签由其他账号创建（分类按创建人隔离），当前账号不能移除："
                        "请用创建该标签的账号操作",
                    )
        else:
            await self.repo.add_employee_tag(emp_no=emp_no, tag_name=tag_name, creator=creator)
        await self.repo.commit()

    async def get_employee_tags(
        self, employee_number: str, hr_scope: HrAccessContext,
    ) -> Sequence[Row[Any]]:
        """查询某员工的全部活跃标签（含创建人）。

        范围校验：有员工档案走档案校验（ensure_can_access_employee），
        否则按培训名单校验（_ensure_ledger_employee_in_scope）。
        """
        emp = await self.repo.get_employee_by_number(employee_number)
        if emp:
            hr_scope.ensure_can_access_employee(emp)
            await hr_scope.ensure_person_visible(self.repo.session, emp.employee_number)
        else:
            await _ensure_ledger_employee_in_scope(self.repo.session, hr_scope, employee_number)
        return await self.repo.list_by_employee(employee_number)
