"""身份平台的稳定只读公共接口。

业务模块需要引用组织架构时，只依赖本文件中的摘要契约，不直接依赖
``identity.repository`` 或 ``identity.models`` 的实现细节。部门以飞书部门 ID
为外部稳定身份；返回的 ``name``/``path`` 是查询时的当前值，业务模块如需
历史追溯应自行保存快照。
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from app.platform.identity.models import Department, User
from app.platform.identity.repository import active_department_filters
from app.shared.sql import escape_like


@dataclass(frozen=True, slots=True)
class DepartmentBrief:
    """飞书组织部门摘要，供业务模块做选择和存在性校验。"""

    id: uuid.UUID
    feishu_department_id: str
    name: str
    parent_feishu_department_id: str | None = None
    path: str | None = None
    status_is_deleted: bool = False
    is_deleted: bool = False

    @property
    def department_id(self) -> uuid.UUID:
        """兼容调用方使用 ``department_id`` 的命名。"""
        return self.id

    @property
    def code(self) -> str:
        """部门的跨模块可读编码采用飞书部门 ID。"""
        return self.feishu_department_id

    @property
    def is_active(self) -> bool:
        return not self.is_deleted and not self.status_is_deleted


def _department_brief(row: Department) -> DepartmentBrief:
    return DepartmentBrief(
        id=row.id,
        feishu_department_id=row.feishu_department_id,
        name=row.name,
        parent_feishu_department_id=row.parent_feishu_department_id,
        path=row.path,
        status_is_deleted=bool(row.status_is_deleted),
        is_deleted=bool(row.is_deleted),
    )


def _try_uuid(value: object) -> uuid.UUID | None:
    """将字符串形式的本地 UUID 安全解析出来。

    飞书 ID 通常不是 UUID；对 UUID 字符串做解析可以让 ``get_department_briefs``
    同时兼容本地 UUID 和飞书 ID 输入，而不会把任意字符串绑定到 UUID 列导致
    asyncpg 类型转换错误。
    """
    if isinstance(value, uuid.UUID):
        return value
    if not isinstance(value, str):
        return None
    try:
        return uuid.UUID(value)
    except (ValueError, AttributeError):
        return None


def _ordered_briefs(
    selectors: Sequence[object],
    rows: Iterable[DepartmentBrief],
) -> list[DepartmentBrief]:
    """按传入选择器顺序返回部门，并去掉重复项。"""
    by_id = {row.id: row for row in rows}
    by_feishu = {row.feishu_department_id: row for row in rows}
    result: list[DepartmentBrief] = []
    seen: set[uuid.UUID] = set()
    for selector in selectors:
        row: DepartmentBrief | None = None
        parsed = _try_uuid(selector)
        if parsed is not None:
            row = by_id.get(parsed)
        if row is None and isinstance(selector, str):
            row = by_feishu.get(selector)
        if row is not None and row.id not in seen:
            seen.add(row.id)
            result.append(row)
    return result


def _selector_values(value: Sequence[uuid.UUID | str] | uuid.UUID | str | None) -> list[object]:
    """将单值或序列统一为选择器列表。"""
    if value is None:
        return []
    if isinstance(value, (uuid.UUID, str)):
        return [value]
    return list(value)


async def get_department_briefs(
    db: AsyncSession,
    ids: Sequence[uuid.UUID | str] | uuid.UUID | str | None = None,
    *,
    feishu_ids: Sequence[str] | str | None = None,
    feishu_department_ids: Sequence[str] | str | None = None,
    include_deleted: bool = False,
) -> list[DepartmentBrief]:
    """按本地 UUID 或飞书部门 ID 批量获取部门摘要。

    ``ids`` 可传 ``uuid.UUID``、本地 UUID 字符串或飞书部门 ID 字符串；也可
    使用显式的 ``feishu_ids``/``feishu_department_ids`` 参数。默认只返回当前
    可用部门，不存在或已删除的选择器会被省略，便于调用方做整批存在性校验。
    """
    selectors = _selector_values(ids)
    selectors.extend(_selector_values(feishu_ids))
    selectors.extend(_selector_values(feishu_department_ids))
    if not selectors:
        return []

    local_ids: list[uuid.UUID] = []
    external_ids: list[str] = []
    for selector in selectors:
        parsed = _try_uuid(selector)
        if parsed is not None:
            local_ids.append(parsed)
        elif isinstance(selector, str) and selector:
            external_ids.append(selector)

    predicates = active_department_filters(include_deleted=include_deleted)
    identity_filter: list[ColumnElement[bool]] = []
    if local_ids:
        identity_filter.append(Department.id.in_(local_ids))
    if external_ids:
        identity_filter.append(
            Department.feishu_department_id.in_(external_ids)
        )
    if not identity_filter:
        return []

    stmt = select(Department).where(or_(*identity_filter), *predicates)
    rows = [_department_brief(row) for row in (await db.execute(stmt)).scalars()]
    return _ordered_briefs(selectors, rows)


async def get_department_brief(
    db: AsyncSession,
    department_id: uuid.UUID | str,
    *,
    include_deleted: bool = False,
) -> DepartmentBrief | None:
    """按本地 UUID 或飞书部门 ID 获取单个摘要。"""
    rows = await get_department_briefs(
        db, [department_id], include_deleted=include_deleted,
    )
    return rows[0] if rows else None


async def list_departments(
    db: AsyncSession,
    keyword: str | None = None,
    page: int = 1,
    page_size: int = 100,
    *,
    include_deleted: bool = False,
) -> tuple[list[DepartmentBrief], int]:
    """按名称/飞书 ID 搜索部门摘要并返回 ``(items, total)``。"""
    page = max(page, 1)
    page_size = max(page_size, 1)
    predicates = active_department_filters(include_deleted=include_deleted)
    value = keyword.strip() if keyword else ""
    if value:
        # 用户输入的 % / _ 是字面量；不转义时 keyword="%" 会命中全表。
        pattern = f"%{escape_like(value)}%"
        predicates.append(
            or_(
                Department.name.ilike(pattern, escape="\\"),
                Department.feishu_department_id.ilike(pattern, escape="\\"),
                Department.path.ilike(pattern, escape="\\"),
            )
        )

    count_stmt = select(func.count(Department.id)).select_from(Department)
    if predicates:
        count_stmt = count_stmt.where(*predicates)
    total = int((await db.execute(count_stmt)).scalar_one())

    stmt = select(Department)
    if predicates:
        stmt = stmt.where(*predicates)
    stmt = (
        stmt.order_by(Department.order, Department.name, Department.id)
        .offset((page - 1) * page_size)
        .limit(page_size)
    )
    rows = [_department_brief(row) for row in (await db.execute(stmt)).scalars()]
    return rows, total


async def list_department_briefs(
    db: AsyncSession,
    keyword: str | None = None,
    *,
    include_deleted: bool = False,
) -> list[DepartmentBrief]:
    """返回部门摘要列表（不分页），适合表单下拉和引用选择器。"""
    items, _ = await list_departments(
        db,
        keyword=keyword,
        page=1,
        page_size=10000,
        include_deleted=include_deleted,
    )
    return items


async def get_user_names(
    db: AsyncSession, user_ids: Iterable[uuid.UUID | str | None]
) -> dict[uuid.UUID, str]:
    """按 ID 批量取用户姓名。

    列表页展示操作者/负责人时用，一次查完避免逐行查库。查不到的 ID（已删除或
    不存在）不出现在结果里，调用方自行回退到显示 ID。
    """
    wanted = {uid for uid in (_try_uuid(value) for value in user_ids) if uid is not None}
    if not wanted:
        return {}
    result = await db.execute(select(User.id, User.name).where(User.id.in_(wanted)))
    return {row.id: row.name for row in result}


def _primary_department_id(raw: object) -> str | None:
    """账号上 feishu_department_ids（JSON 数组文本）的第一个 = 主部门的飞书部门 ID；没有或解析不了返回 None。"""
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except (json.JSONDecodeError, TypeError):
            return None
    if isinstance(raw, (list, tuple)) and raw:
        first = str(raw[0] or "").strip()
        return first or None
    return None


async def _current_department_names(
    db: AsyncSession, rows: Iterable[tuple[uuid.UUID, str | None, str | None]],
) -> dict[uuid.UUID, str | None]:
    """(用户 ID, 账号上的 department, feishu_department_ids) → 每个人的主部门当前名称。

    账号上的 department 每轮通讯录同步都写主部门现名（调岗会跟随；2026-12-23 之前只在建号时
    写一次），但 SSO 登录建号的账号要到下一轮同步才有值；feishu_department_ids 每次同步都刷新。
    所以拿它的第一个（主部门）去部门表换当前名称；换不到（部门表里没有这个 ID、老数据没存
    ID、部门已删除）回落到账号上的 department。只认当前有效的部门：已删除的部门不能再代表
    「现在的部门」，否则主部门撤编的账号照样换出旧部门名，按部门圈人的模块会继续把他算进去。
    """
    result: dict[uuid.UUID, str | None] = {}
    primary: dict[uuid.UUID, str] = {}
    for user_id, department, dept_ids in rows:
        result[user_id] = department
        first = _primary_department_id(dept_ids)
        if first:
            primary[user_id] = first
    if primary:
        department_rows = (await db.execute(
            select(Department.feishu_department_id, Department.name).where(
                Department.feishu_department_id.in_(set(primary.values())),
                *active_department_filters(),
            )
        )).all()
        names: dict[str, str] = {row[0]: row[1] for row in department_rows}
        for user_id, dept_id in primary.items():
            name = names.get(dept_id)
            if name:
                result[user_id] = name
    return result


async def get_user_departments(
    db: AsyncSession, user_ids: Iterable[uuid.UUID | str | None]
) -> dict[uuid.UUID, str | None]:
    """按 ID 批量取用户所属部门名（主部门当前的名称，调岗后按新部门算，见 _current_department_names）。

    业务模块按部门收窄人员范围时用（如质量模块的排班班组只收质量控制部）。
    已删除或查不到的 ID 不出现在结果里，调用方按「部门不明」处理。
    """
    wanted = {uid for uid in (_try_uuid(value) for value in user_ids) if uid is not None}
    if not wanted:
        return {}
    rows = await db.execute(
        select(User.id, User.department, User.feishu_department_ids)
        .where(User.id.in_(wanted), User.is_deleted.is_(False))
    )
    return await _current_department_names(db, ((r[0], r[1], r[2]) for r in rows))


@dataclass(frozen=True, slots=True)
class UserDepartmentBrief:
    """一个人的 (ID, 姓名, 主部门当前名称)。"""

    id: uuid.UUID
    name: str
    department: str | None


async def list_user_departments(db: AsyncSession) -> list[UserDepartmentBrief]:
    """全部在册用户及其主部门当前名称。

    业务模块要按「现在的部门」圈人、又不想整份拉人员名单（/personnel 带着邮箱手机号等一堆字段，
    且 department 是建号时的旧值）时用；页面圈人的规则放在后端，前端只消费结果。
    """
    rows = await db.execute(
        select(User.id, User.name, User.department, User.feishu_department_ids)
        .where(User.is_deleted.is_(False))
        .order_by(User.name)
    )
    fetched = rows.all()
    departments = await _current_department_names(db, ((r[0], r[2], r[3]) for r in fetched))
    return [
        UserDepartmentBrief(id=r[0], name=r[1], department=departments.get(r[0]))
        for r in fetched
    ]


@dataclass(frozen=True, slots=True)
class FeishuProfile:
    """账号表里一个人的飞书身份摘要。

    由通讯录同步写入：``feishu_open_id`` 属主应用域（与平台发消息的应用一致），
    ``avatar_url`` 是飞书 CDN 上的固定地址，可直接给页面展示。
    """

    employee_no: str
    name: str
    feishu_open_id: str | None = None
    avatar_url: str | None = None


async def get_feishu_profiles_by_employee_numbers(
    db: AsyncSession, employee_numbers: Iterable[str | None],
) -> dict[str, FeishuProfile]:
    """按工号批量取飞书身份（open_id、头像），返回 ``{工号: FeishuProfile}``。

    业务模块的人员数据以工号为键、要与通讯录同步的账号对齐时用（如 HR 的员工档案）。
    工号按原值精确匹配；查不到或账号已删除的工号不出现在结果里，调用方按「未对齐」处理。
    """
    wanted = {number for number in employee_numbers if number}
    if not wanted:
        return {}
    rows = await db.execute(
        select(User).where(User.employee_no.in_(wanted), User.is_deleted.is_(False))
    )
    return {
        row.employee_no: FeishuProfile(
            employee_no=row.employee_no,
            name=row.name,
            feishu_open_id=row.feishu_open_id or None,
            avatar_url=row.avatar_url or None,
        )
        for row in rows.scalars()
        if row.employee_no
    }


__all__ = [
    "DepartmentBrief",
    "FeishuProfile",
    "get_department_briefs",
    "get_department_brief",
    "get_feishu_profiles_by_employee_numbers",
    "get_user_departments",
    "get_user_names",
    "list_departments",
    "list_department_briefs",
    "list_user_departments",
    "UserDepartmentBrief",
]
