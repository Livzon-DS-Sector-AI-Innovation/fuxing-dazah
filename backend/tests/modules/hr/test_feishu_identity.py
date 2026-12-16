"""员工飞书身份（按工号对齐通讯录账号）：发消息收件人与头像的取数规则。

员工档案来自飞书多维表、账号来自通讯录同步（identity.users），两边靠工号对齐，
读的时候现查、不落库。用真实库事务验证业务口径：
- 收件人通讯录优先、档案登记值兜底（通讯录与发卡片同一个应用，ID 才一定可发）
- 头像只认账号表；没对齐到账号的人没有 open_id 也没有头像
- 按姓名对不上（档案姓名带尾号）不影响按工号对齐
"""

from datetime import date
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.hr import feishu_identity
from app.modules.hr.models import Employee
from app.platform.identity.models import User

AVATAR = "https://s1-imfile.feishucdn.com/static-resource/v1/avatar.png"


def _number() -> str:
    """6 位测试工号：真实工号是 9 位，不会和库里已有的人撞上。"""
    return str(810000 + uuid4().int % 89999)


async def _employee(
    db: AsyncSession, *, number: str | None = None, name: str | None = None,
    open_id: str | None = None,
) -> Employee:
    employee = Employee(
        employee_number=number or _number(), name=name or f"对齐{uuid4().hex[:4]}",
        department=f"工号对齐{uuid4().hex[:6]}", position="专员",
        status="在职", hire_date=date.today(), feishu_open_id=open_id,
    )
    db.add(employee)
    await db.flush()
    return employee


def _account(employee: Employee, *, name: str | None = None,
             open_id: str | None = None, avatar: str | None = None) -> User:
    """通讯录账号：工号与员工档案一致；姓名 / ID / 头像由用例指定。"""
    return User(
        name=name or employee.name, employee_no=employee.employee_number,
        feishu_open_id=open_id, avatar_url=avatar,
    )


@pytest.mark.asyncio
async def test_open_id_and_avatar_come_from_contact_account_by_employee_number(db_session: AsyncSession) -> None:
    """员工档案没登记飞书账号、姓名也和通讯录对不上（档案带尾号）：只凭同工号就能取到
    通讯录里的 open_id 和头像——按工号对齐，不看姓名。"""
    employee = await _employee(db_session, name="陈刚1016")
    db_session.add(_account(employee, name="陈刚", open_id="ou_contact", avatar=AVATAR))
    await db_session.flush()

    open_ids = await feishu_identity.resolve_employee_open_ids(db_session, [employee])
    avatars = await feishu_identity.load_feishu_profiles(db_session, [employee.employee_number])

    assert open_ids == {employee.employee_number: "ou_contact"}
    assert feishu_identity.avatar_url_of(avatars, employee.employee_number) == AVATAR


@pytest.mark.asyncio
async def test_contact_account_wins_and_archived_open_id_is_fallback(db_session: AsyncSession) -> None:
    """两边都有且不同 → 用通讯录的（档案值来自多维表，读表若用了别的应用则 ID 不可发）；
    档案有登记值、通讯录没有同工号账号 → 用档案值兜底。"""
    both = await _employee(db_session, open_id="ou_archived")
    db_session.add(_account(both, open_id="ou_contact"))
    only_archived = await _employee(db_session, open_id="ou_archived_only")
    await db_session.flush()

    open_ids = await feishu_identity.resolve_employee_open_ids(db_session, [both, only_archived])

    assert open_ids == {
        both.employee_number: "ou_contact",
        only_archived.employee_number: "ou_archived_only",
    }


@pytest.mark.asyncio
async def test_employee_without_any_feishu_account_is_simply_unresolved(db_session: AsyncSession) -> None:
    """档案和通讯录都没有飞书账号的员工不在结果里、没有头像；同批里对齐到的照常取到。"""
    offline = await _employee(db_session)
    matched = await _employee(db_session)
    db_session.add(_account(matched, open_id="ou_matched", avatar=AVATAR))
    await db_session.flush()

    open_ids = await feishu_identity.resolve_employee_open_ids(db_session, [offline, matched])
    avatars = await feishu_identity.load_feishu_profiles(db_session, [offline.employee_number, None])

    assert open_ids == {matched.employee_number: "ou_matched"}
    assert avatars == {}
    assert feishu_identity.avatar_url_of(avatars, offline.employee_number) is None
    assert feishu_identity.avatar_url_of(avatars, None) is None


@pytest.mark.asyncio
async def test_bulk_load_ignores_blank_and_duplicate_numbers(db_session: AsyncSession) -> None:
    """列表页按整页工号批量取头像：重复工号只算一个、空工号被忽略、空输入不查库。"""
    employee = await _employee(db_session)
    db_session.add(_account(employee, avatar=AVATAR))
    await db_session.flush()

    avatars = await feishu_identity.load_feishu_profiles(
        db_session, [employee.employee_number, employee.employee_number, None, ""],
    )

    assert set(avatars) == {employee.employee_number}
    assert await feishu_identity.load_feishu_profiles(db_session, []) == {}
