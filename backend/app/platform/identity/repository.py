from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from app.platform.identity.models import Department, User


class UserRepository:
    async def get_by_id(
        self, session: AsyncSession, user_id: UUID,
    ) -> User | None:
        result = await session.execute(
            select(User).where(
                User.id == user_id,
                User.is_deleted == False,  # noqa: E712
            ),
        )
        return result.scalar_one_or_none()

    async def get_by_feishu_open_id(
        self, session: AsyncSession, open_id: str, *,
        include_deleted: bool = False,
    ) -> User | None:
        """include_deleted=True 时连软删行一起找（登录回调用它恢复被通讯录同步停用的账号）。"""
        stmt = select(User).where(User.feishu_open_id == open_id)
        if not include_deleted:
            stmt = stmt.where(User.is_deleted == False)  # noqa: E712
        result = await session.execute(stmt)
        return result.scalar_one_or_none()

    async def get_by_feishu_user_id(
        self, session: AsyncSession, user_id: str, *,
        include_deleted: bool = False,
    ) -> User | None:
        stmt = select(User).where(User.feishu_user_id == user_id)
        if not include_deleted:
            stmt = stmt.where(User.is_deleted == False)  # noqa: E712
        result = await session.execute(stmt)
        return result.scalar_one_or_none()

    async def get_deleted_by_employee_no(
        self, session: AsyncSession, employee_no: str,
    ) -> User | None:
        """按工号找被停用（软删）的账号：回聘的人换了飞书账号时用来认领旧记录。"""
        result = await session.execute(
            select(User).where(
                User.employee_no == employee_no,
                User.is_deleted == True,  # noqa: E712
            ),
        )
        return result.scalar_one_or_none()

    async def create(
        self,
        session: AsyncSession,
        *,
        name: str,
        feishu_user_id: str,
        feishu_open_id: str,
        employee_no: str | None = None,
        email: str | None = None,
        mobile: str | None = None,
        avatar_url: str | None = None,
        department: str | None = None,
        position: str | None = None,
        feishu_department_ids: str | None = None,
    ) -> User:
        user = User(
            name=name,
            feishu_user_id=feishu_user_id,
            feishu_open_id=feishu_open_id,
            employee_no=employee_no,
            email=email,
            mobile=mobile,
            avatar_url=avatar_url,
            department=department,
            position=position,
            feishu_department_ids=feishu_department_ids,
        )
        session.add(user)
        await session.flush()
        return user

    async def list_all(
        self,
        session: AsyncSession,
        *,
        department_id: str | None = None,
        keyword: str | None = None,
        offset: int = 0,
        limit: int = 100,
    ) -> tuple[list[User], int]:
        """分页查询所有用户，支持按部门/关键词筛选。"""
        base = select(User).where(User.is_deleted == False)  # noqa: E712

        if department_id:
            base = base.where(
                User.feishu_department_ids.contains(department_id),
            )
        if keyword:
            base = base.where(
                User.name.ilike(f"%{keyword}%"),
            )

        count_stmt = select(User.id).where(User.is_deleted == False)  # noqa: E712
        if department_id:
            count_stmt = count_stmt.where(
                User.feishu_department_ids.contains(department_id),
            )
        if keyword:
            count_stmt = count_stmt.where(
                User.name.ilike(f"%{keyword}%"),
            )
        total_result = await session.execute(count_stmt)
        total = len(total_result.scalars().all())

        stmt = base.order_by(User.name).offset(offset).limit(limit)
        result = await session.execute(stmt)
        users = list(result.scalars().all())
        return users, total


def active_department_filters(
    *, include_deleted: bool = False,
) -> list[ColumnElement[bool]]:
    """部门「当前有效」的统一口径。

    identity.departments 同时有平台软删除 ``is_deleted`` 和飞书同步删除
    ``status_is_deleted`` 两个标记。仓储层和 ``public_api`` 必须共用这一份
    条件：各写一份的话，同一个部门会在组织架构树里可见、在跨模块引用里不可见
    （或反过来），排查起来没有任何线索。
    """
    if include_deleted:
        return []
    return [
        Department.is_deleted == False,  # noqa: E712
        Department.status_is_deleted == False,  # noqa: E712
    ]


class DepartmentRepository:
    async def get_by_feishu_id(
        self, session: AsyncSession, feishu_dept_id: str,
    ) -> Department | None:
        result = await session.execute(
            select(Department).where(
                Department.feishu_department_id == feishu_dept_id,
            ),
        )
        return result.scalar_one_or_none()

    async def list_all(
        self, session: AsyncSession,
        *, include_deleted: bool = False,
    ) -> list[Department]:
        stmt = select(Department).where(
            *active_department_filters(include_deleted=include_deleted),
        )
        stmt = stmt.order_by(Department.order, Department.name)
        result = await session.execute(stmt)
        return list(result.scalars().all())

    async def get_children(
        self, session: AsyncSession, parent_id: str,
    ) -> list[Department]:
        stmt = (
            select(Department)
            .where(
                Department.parent_feishu_department_id == parent_id,
                *active_department_filters(),
            )
            .order_by(Department.order, Department.name)
        )
        result = await session.execute(stmt)
        return list(result.scalars().all())
