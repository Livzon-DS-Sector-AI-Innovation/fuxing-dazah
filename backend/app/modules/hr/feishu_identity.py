"""员工飞书身份：按工号从通讯录同步的账号表取 open_id 与头像。

员工档案来自飞书多维表，账号来自通讯录同步（identity.users，每天同步一次），两边靠工号对齐。
对齐不落库、不加关联字段，读的时候现查：头像随通讯录同步自动更新；取到的 open_id 与发卡片
的应用同域，一定可发。员工一律按工号找——按姓名不可靠（档案姓名可能带尾号、账号表有重名）。
部门负责人 / 直属上级这类只存姓名的收件人不在这里解析，仍按姓名匹配（见 title_review.notify）。
其它业务要给员工发飞书消息，用 resolve_employee_open_ids 取收件人即可。
取到的 open_id 属主应用域：只用于平台发消息（send_user_card 缺省应用）；换成别的飞书应用
（如 HR 审批应用）发起审批时这个 ID 不可用。
"""

from collections.abc import Iterable

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.hr.models import Employee
from app.platform.identity.public_api import (
    FeishuProfile,
    get_feishu_profiles_by_employee_numbers,
)

# 调用方用的名字：按工号批量取飞书身份（open_id、头像），实现在平台 public_api
load_feishu_profiles = get_feishu_profiles_by_employee_numbers

__all__ = [
    "FeishuProfile",
    "avatar_url_of",
    "load_feishu_profiles",
    "resolve_employee_open_ids",
]


def avatar_url_of(profiles: dict[str, FeishuProfile], employee_number: str | None) -> str | None:
    """某工号的头像地址；没对齐到账号或账号没有头像时为 None。"""
    profile = profiles.get(employee_number) if employee_number else None
    return profile.avatar_url if profile else None


async def resolve_employee_open_ids(
    db: AsyncSession, employees: Iterable[Employee],
) -> dict[str, str]:
    """员工本人 open_id（键为工号）：通讯录按工号优先，档案里已登记的 feishu_open_id 兜底。

    通讯录与发卡片是同一个应用，取到的 ID 一定可发；档案值来自多维表「员工账号」列，
    读表若用了别的应用则 ID 不同域，所以只作兜底。两边都取不到的员工不在结果里。
    """
    people = list(employees)
    profiles = await load_feishu_profiles(db, [e.employee_number for e in people])
    resolved: dict[str, str] = {}
    for employee in people:
        profile = profiles.get(employee.employee_number)
        open_id = (profile.feishu_open_id if profile else None) or employee.feishu_open_id or None
        if open_id:
            resolved[employee.employee_number] = open_id
    return resolved
