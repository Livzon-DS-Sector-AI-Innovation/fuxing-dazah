"""多部门访问授权与培训管理员候选服务。"""

from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.hr.grant_scopes import normalize_grant_varieties, normalize_scopes
from app.modules.hr.models import HrUserDepartmentAccess
from app.modules.hr.repository.user_department_access import (
    UserDepartmentAccessRepository,
)
from app.modules.hr.schemas.user_department_access import (
    UserDepartmentAccessCreate,
    UserDepartmentAccessUpdate,
)


class UserDepartmentAccessService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.repo = UserDepartmentAccessRepository(session)

    async def list_training_admins(self) -> list[dict[str, str | None]]:
        """培训管理员候选：identity.users 中名字出现在培训人员表 training_admin 文本里的用户。"""
        # 查出所有非空 training_admin 值并拼接为一个长字符串用于匹配
        all_admin_text = "".join(await self.repo.list_training_admin_names())

        # 查出 identity.users 中名字出现在 training_admin 文本中的用户
        users = await self.repo.list_active_users_by_name()

        data = [
            {"id": str(u.id), "name": u.name, "employee_no": u.employee_no}
            for u in users
            if u.name in all_admin_text
        ]
        return data

    async def list_access(
        self, page: int, page_size: int,
    ) -> tuple[list[dict[str, Any]], int]:
        """授权记录分页，附用户姓名与创建时间。"""
        rows, total = await self.repo.list_page(page, page_size)
        data = [
            {
                "id": str(row[0].id),
                "user_id": str(row[0].user_id),
                "user_name": row[1],
                "department": row[0].department,
                # 空 = 全部内容；回空数组，前端不用判 null
                "scopes": row[0].scopes or [],
                # 空 = 不限定品种
                "varieties": row[0].varieties or [],
                "created_at": str(row[0].created_at) if row[0].created_at else None,
            }
            for row in rows
        ]
        return data, total

    async def create(self, payload: UserDepartmentAccessCreate) -> None:
        """添加授权；同一用户同一部门重复授权报错，可管理内容不在目录里也报错。"""
        # 先于查重校验入参：可管理内容非法时不必等到查重
        scopes = normalize_scopes(payload.scopes)
        varieties = normalize_grant_varieties(payload.varieties)
        existing = await self.repo.find_active(payload.user_id, payload.department)
        if existing:
            raise ValueError("该用户已拥有此部门的访问权限")

        self.repo.add(HrUserDepartmentAccess(
            user_id=payload.user_id,
            department=payload.department,
            scopes=scopes,
            varieties=varieties,
        ))
        await self.session.commit()

    async def update_grant(
        self, mapping_id: UUID, payload: UserDepartmentAccessUpdate,
    ) -> dict[str, Any] | None:
        """改「可管理内容」与「品种限定」：都传空 = 全部内容 + 不限定。要换人或换部门，移除后重新授权。

        授权记录不存在返回 None；可管理内容不在目录里抛 ValueError。
        """
        # 先于查记录校验入参：可管理内容非法时不必等到查记录
        scopes = normalize_scopes(payload.scopes)
        varieties = normalize_grant_varieties(payload.varieties)
        record = await self.repo.find_active_by_id(mapping_id)
        if not record:
            return None
        record.scopes = scopes
        record.varieties = varieties
        await self.session.commit()
        # UPDATE 后重新查询再返回：flush 不回填 updated_at，响应阶段读属性会触发懒加载
        refreshed = await self.repo.find_by_id(mapping_id)
        return {
            "id": str(refreshed.id),
            "scopes": refreshed.scopes or [],
            "varieties": refreshed.varieties or [],
        }

    async def delete(self, mapping_id: UUID) -> None:
        """移除授权（软删）；记录不存在报错。"""
        record = await self.repo.find_active_by_id(mapping_id)
        if not record:
            raise ValueError("授权记录不存在")
        record.is_deleted = True
        await self.session.commit()
