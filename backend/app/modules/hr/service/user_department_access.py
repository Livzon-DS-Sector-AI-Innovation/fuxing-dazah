"""多部门访问授权与培训管理员候选服务。"""

from typing import Any
from uuid import UUID

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.hr.grant_scopes import (
    normalize_grant_employee_numbers,
    normalize_grant_varieties,
    normalize_scopes,
)
from app.modules.hr.models import HrUserDepartmentAccess, TrainingRosterProfile
from app.modules.hr.repository.user_department_access import (
    UserDepartmentAccessRepository,
)
from app.modules.hr.schemas.user_department_access import (
    UserDepartmentAccessCreate,
    UserDepartmentAccessUpdate,
)
from app.modules.hr.service.training_roster_order import apply_training_roster_order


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
        """授权记录分页，附用户姓名、创建时间与指定人员的姓名。"""
        rows, total = await self.repo.list_page(page, page_size)
        people = await self.repo.roster_people([
            number for row in rows for number in (row[0].employee_numbers or [])
        ])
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
                # 空 = 没有指定人员；people 把工号带成姓名给页面显示
                # （工号后来不在名单上了就只剩工号，姓名与部门为空串）
                "employee_numbers": row[0].employee_numbers or [],
                "people": [
                    {"employee_number": number, **self._person_brief(people, number)}
                    for number in (row[0].employee_numbers or [])
                ],
                "created_at": str(row[0].created_at) if row[0].created_at else None,
            }
            for row in rows
        ]
        return data, total

    @staticmethod
    def _person_brief(people: dict[str, tuple[str, str]], number: str) -> dict[str, str]:
        name, department = people.get(number, ("", ""))
        return {"name": name, "department": department}

    async def search_people(self, keyword: str | None, limit: int) -> list[dict[str, str]]:
        """「指定人员」的候选：培训人员名单上未离职的人，按姓名 / 工号子串搜。

        不按部门限制——兼任在别处体现的人正是要从授权部门以外选进来。顺序同培训人员
        名单（部门顺序 + 职位由高到低）；不传关键词时给出前 limit 个，下拉一打开不至于是空的。
        """
        stmt = select(
            TrainingRosterProfile.employee_number,
            TrainingRosterProfile.name,
            TrainingRosterProfile.department,
        ).where(
            TrainingRosterProfile.is_deleted.is_(False),
            TrainingRosterProfile.status != "离职",
        )
        if keyword:
            like = f"%{keyword.strip()}%"
            stmt = stmt.where(or_(
                TrainingRosterProfile.name.ilike(like),
                TrainingRosterProfile.employee_number.ilike(like),
            ))
        stmt = apply_training_roster_order(stmt).limit(limit)
        rows = (await self.session.execute(stmt)).all()
        return [
            {"employee_number": number, "name": name, "department": department or ""}
            for number, name, department in rows
        ]

    async def _checked_employee_numbers(self, values: list[str] | None) -> list[str] | None:
        """收敛指定人员入参并校验每个工号都在培训人员名单上，不在的抛 ValueError（接口转 400）。

        指定人员靠工号匹配名单 / 档案 / 台账，名单上没有的工号指定了也不会生效，
        静默收下会让人以为已经放行，所以这里拦下并报出是哪几个工号。
        """
        named = normalize_grant_employee_numbers(values)
        if not named:
            return None
        known = await self.repo.roster_people(named)
        unknown = [number for number in named if number not in known]
        if unknown:
            raise ValueError(f"工号 {'、'.join(unknown)} 不在培训人员名单中，不能指定")
        return named

    async def create(self, payload: UserDepartmentAccessCreate) -> None:
        """添加授权；同一用户同一部门重复授权报错，可管理内容不在目录里、指定人员不在名单上也报错。"""
        # 先于查重校验入参：可管理内容非法时不必等到查重
        scopes = normalize_scopes(payload.scopes)
        varieties = normalize_grant_varieties(payload.varieties)
        employee_numbers = await self._checked_employee_numbers(payload.employee_numbers)
        existing = await self.repo.find_active(payload.user_id, payload.department)
        if existing:
            raise ValueError("该用户已拥有此部门的访问权限")

        self.repo.add(HrUserDepartmentAccess(
            user_id=payload.user_id,
            department=payload.department,
            scopes=scopes,
            varieties=varieties,
            employee_numbers=employee_numbers,
        ))
        await self.session.commit()

    async def update_grant(
        self, mapping_id: UUID, payload: UserDepartmentAccessUpdate,
    ) -> dict[str, Any] | None:
        """改「可管理内容」「品种限定」「指定人员」：都传空 = 全部内容 + 不限定 + 没有指定人员。

        要换人或换部门，移除后重新授权。授权记录不存在返回 None；
        可管理内容不在目录里、指定人员不在名单上抛 ValueError。
        """
        # 先于查记录校验入参：可管理内容非法时不必等到查记录
        scopes = normalize_scopes(payload.scopes)
        varieties = normalize_grant_varieties(payload.varieties)
        employee_numbers = await self._checked_employee_numbers(payload.employee_numbers)
        record = await self.repo.find_active_by_id(mapping_id)
        if not record:
            return None
        record.scopes = scopes
        record.varieties = varieties
        record.employee_numbers = employee_numbers
        await self.session.commit()
        # UPDATE 后重新查询再返回：flush 不回填 updated_at，响应阶段读属性会触发懒加载
        refreshed = await self.repo.find_by_id(mapping_id)
        numbers = refreshed.employee_numbers or []
        people = await self.repo.roster_people(numbers)
        return {
            "id": str(refreshed.id),
            "scopes": refreshed.scopes or [],
            "varieties": refreshed.varieties or [],
            "employee_numbers": numbers,
            "people": [
                {"employee_number": number, **self._person_brief(people, number)}
                for number in numbers
            ],
        }

    async def delete(self, mapping_id: UUID) -> None:
        """移除授权（软删）；记录不存在报错。"""
        record = await self.repo.find_active_by_id(mapping_id)
        if not record:
            raise ValueError("授权记录不存在")
        record.is_deleted = True
        await self.session.commit()
