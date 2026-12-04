"""飞书身份三级解析（service/identity.py）。

纯函数接缝：只喂 identity.users 的行投影，不连库。三级顺序见任务书：
① 工号等于 identity.users.employee_number 且 feishu_user_id 非空；
② 按「姓名＋部门」唯一匹配；③ 留空并标「未解析」。
"""

from __future__ import annotations

from app.modules.safety.service.identity import (
    METHOD_EMPLOYEE_NUMBER,
    METHOD_NAME_DEPARTMENT,
    METHOD_UNRESOLVED,
    IdentityResolver,
    IdentityRow,
    ResolvedIdentity,
)


def _row(
    user_id: str,
    name: str,
    *,
    employee_number: str | None = None,
    department: str | None = None,
) -> IdentityRow:
    return IdentityRow(
        feishu_user_id=user_id,
        name=name,
        employee_number=employee_number,
        department=department,
    )


def test_resolves_by_employee_number_first() -> None:
    resolver = IdentityResolver(
        [
            # 工号对得上，但身份库里的姓名和部门都与员工表不同：仍然以工号为准
            _row("uid-by-number", "名字不同", employee_number="M1TEST-001", department="别的部门"),
            _row("uid-by-name", "张三", department="一车间"),
        ]
    )

    resolved = resolver.resolve(
        name="张三", department="一车间", employee_numbers=["M1TEST-001"]
    )

    assert resolved == ResolvedIdentity("uid-by-number", METHOD_EMPLOYEE_NUMBER)


def test_falls_back_to_name_and_department_when_number_has_no_account() -> None:
    resolver = IdentityResolver([_row("uid-1", "张三", department=" 一车间　")])

    resolved = resolver.resolve(
        name=" 张三 ", department="一车间", employee_numbers=["M1TEST-001"]
    )

    assert resolved == ResolvedIdentity("uid-1", METHOD_NAME_DEPARTMENT)


def test_ambiguous_name_and_department_is_unresolved() -> None:
    resolver = IdentityResolver(
        [
            _row("uid-1", "张三", department="一车间"),
            _row("uid-2", "张三", department="一车间"),
        ]
    )

    assert resolver.resolve(name="张三", department="一车间") == ResolvedIdentity(
        None, METHOD_UNRESOLVED
    )


def test_no_match_is_unresolved() -> None:
    resolver = IdentityResolver([_row("uid-1", "李四", department="二车间")])

    assert resolver.resolve(name="张三", department="一车间") == ResolvedIdentity(
        None, METHOD_UNRESOLVED
    )
    # 没有部门线索时不做纯姓名匹配：同名太多，不可靠
    assert resolver.resolve(name="李四") == ResolvedIdentity(None, METHOD_UNRESOLVED)


def test_same_name_people_are_narrowed_by_department() -> None:
    # 两位同名员工各有账号：按培训师所在部门收窄
    resolver = IdentityResolver(
        [
            _row("uid-a", "王五", employee_number="A1", department="一车间"),
            _row("uid-b", "王五", employee_number="B1", department="二车间"),
        ]
    )

    narrowed = resolver.resolve(
        name="王五", department="二车间", employee_numbers=["A1", "B1"]
    )
    not_narrowed = resolver.resolve(name="王五", employee_numbers=["A1", "B1"])

    assert narrowed == ResolvedIdentity("uid-b", METHOD_EMPLOYEE_NUMBER)
    # 不给部门就分不清是谁，宁可留空也不乱认
    assert not_narrowed == ResolvedIdentity(None, METHOD_UNRESOLVED)


def test_empty_employee_numbers_do_not_crash() -> None:
    resolver = IdentityResolver([_row("uid-1", "赵六", employee_number="A1")])

    assert resolver.resolve(name="赵六", employee_numbers=[]) == ResolvedIdentity(
        None, METHOD_UNRESOLVED
    )
