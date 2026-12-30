"""移动端网关冒烟端点：员工下拉选项与表单回显都要求登录，未登录时拿不到任何员工信息。"""

from collections.abc import AsyncIterator, Iterator
from contextlib import contextmanager

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.main import app  # noqa: A001
from app.platform.identity.deps import get_current_user
from app.platform.identity.models import User
from app.platform.identity.repository import UserRepository

OPTIONS = "/api/v1/identity/staff-options"
SMOKE = "/api/v1/identity/smoke-test"


@pytest.fixture
async def staff(db_session: AsyncSession) -> AsyncIterator[User]:
    """从库里取一个真实员工作为登录用户。

    测试跑在共享的开发库上，所以不新造数据，直接用现有员工。
    """
    users, _total = await UserRepository().list_all(db_session, offset=0, limit=1)
    assert users, "开发库里没有任何员工，测试无法进行"
    yield users[0]


@contextmanager
def as_user(user: User) -> Iterator[None]:
    """把「当前用户」固定为指定员工。"""

    async def _override() -> User:
        return user

    app.dependency_overrides[get_current_user] = _override
    try:
        yield
    finally:
        app.dependency_overrides.pop(get_current_user, None)


async def test_staff_options_require_login(client: AsyncClient) -> None:
    """未登录时拿不到员工选项：这个端点会经网关暴露到公网，不能向匿名访客公开通讯录。"""
    resp = await client.get(OPTIONS)

    assert resp.status_code == 401


async def test_staff_options_cover_logged_in_user_without_contact_info(
    client: AsyncClient,
    staff: User,
) -> None:
    """已登录时返回全体在职员工，其中有当前用户本人，且每项只有工号、姓名、部门。"""
    with as_user(staff):
        resp = await client.get(OPTIONS)

    assert resp.status_code == 200
    data = resp.json()["data"]
    mine = [item for item in data if item.get("employee_no") == staff.employee_no]
    assert mine, "返回的员工里没有当前登录用户"
    assert mine[0]["name"] == staff.name
    assert all(set(item) == {"employee_no", "name", "department"} for item in data)


async def test_smoke_test_require_login(client: AsyncClient) -> None:
    """未登录时表单提交被拒，不会有任何回显。"""
    resp = await client.post(
        SMOKE, json={"employee_no": "100000000", "note": "移动端冒烟"}
    )

    assert resp.status_code == 401


async def test_smoke_test_echoes_submission_with_actor(
    client: AsyncClient,
    staff: User,
) -> None:
    """已登录时原样回显提交内容，并带上提交人和服务器时间。"""
    payload = {"employee_no": staff.employee_no or "0", "note": "移动端冒烟"}

    with as_user(staff):
        resp = await client.post(SMOKE, json=payload)

    assert resp.status_code == 200
    data = resp.json()["data"]
    assert data["received"] == payload
    assert data["user"] == {"name": staff.name, "employee_no": staff.employee_no}
    assert data["server_time"]


async def test_smoke_test_rejects_blank_note(client: AsyncClient, staff: User) -> None:
    """空备注被入参校验拦下，到不了处理逻辑。"""
    with as_user(staff):
        resp = await client.post(SMOKE, json={"employee_no": "100000000", "note": ""})

    assert resp.status_code == 422
