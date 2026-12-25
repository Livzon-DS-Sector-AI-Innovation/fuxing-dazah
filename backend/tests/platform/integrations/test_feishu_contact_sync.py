"""通讯录同步（落库层）与登录恢复的业务规则测试。

直接调 apply_members / apply_departments，用回滚会话跑在开发库上：测试行用随机工号 /
user_id / 部门 ID，结束后整个会话回滚，不留数据也不碰真实账号（同步范围用随机部门 ID
圈定，真实账号的所属部门不会落进测试的树里）。
"""

import asyncio
import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.platform.identity.models import Department, User
from app.platform.identity.repository import UserRepository
from app.platform.identity.service import IdentityService
from app.platform.integrations.feishu import contact, sync
from app.platform.integrations.feishu.http import FeishuAPIError


def _tag() -> str:
    """随机后缀：工号、user_id、部门 ID 都带它，避开开发库里的真实数据和唯一约束。"""
    return uuid4().hex[:10].upper()


def _feishu_user(
    user_id: str,
    *,
    name: str = "飞书上的名字",
    employee_no: str = "",
    department_ids: tuple[str, ...] = (),
    dept_name: str = "",
    resigned: bool = False,
) -> dict[str, Any]:
    """_fetch_tree_users 产出的成员形态。"""
    return {
        "user_id": user_id,
        "open_id": f"ou-{user_id}",
        "name": name,
        "employee_no": employee_no,
        "email": "",
        "mobile": "",
        "position": "",
        "department_ids": list(department_ids),
        "dept_name": dept_name,
        "avatar_url": "",
        "resigned": resigned,
    }


async def _add_user(
    db: AsyncSession,
    *,
    user_id: str | None = None,
    employee_no: str | None = None,
    department: str | None = None,
    department_ids: tuple[str, ...] = (),
    is_deleted: bool = False,
) -> User:
    """在库里造一个账号。"""
    user = User(
        name="库里的名字",
        feishu_user_id=user_id,
        feishu_open_id=f"ou-{user_id}" if user_id else None,
        employee_no=employee_no,
        department=department,
        feishu_department_ids=(
            json.dumps(list(department_ids)) if department_ids else None
        ),
        is_deleted=is_deleted,
    )
    db.add(user)
    await db.flush()
    return user


async def _matched_group(
    db: AsyncSession, tree: set[str], count: int = 4,
) -> list[dict[str, Any]]:
    """造 count 个「在同步范围内、飞书里还在」的账号，返回对应的飞书成员。

    停用有覆盖率保护（拉到的人数低于在册的 80% 不处理离职），测停用要先垫够在册且
    匹配上的人。
    """
    dept = sorted(tree)[0]
    fetched: list[dict[str, Any]] = []
    for _ in range(count):
        number = f"T{_tag()}"
        user = await _add_user(
            db, user_id=f"tu_{_tag()}", employee_no=number, department_ids=(dept,),
        )
        assert user.feishu_user_id is not None
        fetched.append(_feishu_user(
            user.feishu_user_id, employee_no=number,
            department_ids=(dept,), dept_name="某部门",
        ))
    return fetched


# ── 成员：调岗 / 离职 / 恢复 / 工号撞车 ────────────────────────────────


async def test_transfer_updates_department_name(db_session: AsyncSession) -> None:
    """调岗后账号上的部门跟随主部门现名更新；新建的账号也写入部门。"""
    old_dept, new_dept = f"od-old-{_tag()}", f"od-new-{_tag()}"
    moved = await _add_user(
        db_session, user_id="tu_moved", employee_no=f"T{_tag()}",
        department="旧部门", department_ids=(old_dept,),
    )
    newcomer = _feishu_user(
        "tu_new", employee_no=f"T{_tag()}",
        department_ids=(new_dept,), dept_name="新部门",
    )

    stats = await sync.apply_members(
        db_session,
        [_feishu_user(
            "tu_moved", department_ids=(new_dept,), dept_name="新部门",
        ), newcomer],
        tree_ids={old_dept, new_dept},
    )

    assert moved.department == "新部门"
    assert json.loads(moved.feishu_department_ids or "") == [new_dept]
    created = await db_session.scalar(
        select(User).where(User.feishu_user_id == "tu_new"),
    )
    assert created is not None and created.department == "新部门"
    assert (stats["updated"], stats["created"]) == (1, 1)


async def test_user_missing_in_scope_is_deactivated(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """同步范围内消失的账号被软删；范围外的账号和管理员账号不动。"""
    root, dept_in, dept_out = (
        f"od-root-{_tag()}", f"od-in-{_tag()}", f"od-out-{_tag()}",
    )
    tree = {root, dept_in}
    monkeypatch.setattr(sync.settings, "ADMIN_EMPLOYEE_NOS", ["ADMIN-TEST-001"])
    left = await _add_user(
        db_session, user_id="tu_left", employee_no=f"T{_tag()}",
        department="某部门", department_ids=(dept_in,),
    )
    login_only = await _add_user(
        db_session, user_id="tu_login", employee_no=f"T{_tag()}",
    )  # 只登录建过号，没有部门记录
    other_tree = await _add_user(
        db_session, user_id="tu_other", employee_no=f"T{_tag()}",
        department_ids=(dept_out,),
    )
    admin = await _add_user(
        db_session, user_id="tu_admin", employee_no="ADMIN-TEST-001",
        department_ids=(dept_in,),
    )
    fetched = await _matched_group(db_session, tree)

    stats = await sync.apply_members(db_session, fetched, tree_ids=tree)

    assert left.is_deleted is True
    assert login_only.is_deleted is False
    assert other_tree.is_deleted is False
    assert admin.is_deleted is False
    assert stats["deactivated"] == 1
    assert left.employee_no is not None
    assert stats["to_deactivate"] == [f"{left.employee_no} {left.name}"]


async def test_low_coverage_skips_deactivation(db_session: AsyncSession) -> None:
    """拉到的人数远低于在册同步账号时视为拉取残缺：一个都不停用，并记一条错误。"""
    dept = f"od-in-{_tag()}"
    fetched = await _matched_group(db_session, {dept}, count=2)
    missing = [
        await _add_user(
            db_session, user_id=f"tu_{_tag()}", employee_no=f"T{_tag()}",
            department_ids=(dept,),
        )
        for _ in range(3)
    ]

    stats = await sync.apply_members(db_session, fetched, tree_ids={dept})

    assert stats["deactivated"] == 0
    assert len(stats["errors"]) == 1 and "疑似拉取残缺" in stats["errors"][0]
    assert all(user.is_deleted is False for user in missing)


async def test_dry_run_changes_nothing(db_session: AsyncSession) -> None:
    """dry-run 只统计：待停用的账号列在清单里，库里一个字段都不动。"""
    dept = f"od-in-{_tag()}"
    fetched = await _matched_group(db_session, {dept})
    left = await _add_user(
        db_session, user_id="tu_left", employee_no=f"T{_tag()}",
        department="某部门", department_ids=(dept,),
    )

    stats = await sync.apply_members(
        db_session, fetched, tree_ids={dept}, dry_run=True,
    )

    assert stats["deactivated"] == 1 and stats["dry_run"] is True
    assert stats["to_deactivate"] and left.employee_no in stats["to_deactivate"][0]
    assert left.is_deleted is False


async def test_user_reappearing_is_revived(db_session: AsyncSession) -> None:
    """已软删的账号在飞书里重新出现（回聘 / 上次误删）时恢复，资料照常更新。"""
    dept = f"od-in-{_tag()}"
    back = await _add_user(
        db_session, user_id="tu_back", employee_no=f"T{_tag()}",
        department="旧部门", department_ids=(dept,), is_deleted=True,
    )

    stats = await sync.apply_members(
        db_session,
        [_feishu_user(
            "tu_back", name="新名字", department_ids=(dept,), dept_name="新部门",
        )],
        tree_ids={dept},
    )

    assert back.is_deleted is False
    assert (back.name, back.department) == ("新名字", "新部门")
    assert (stats["revived"], stats["deactivated"]) == (1, 0)


async def test_new_feishu_account_claims_deleted_record_by_employee_no(
    db_session: AsyncSession,
) -> None:
    """回聘换了飞书账号、工号没变：认领被停用的旧记录（工号唯一约束含软删行，不能新建）。"""
    dept, number = f"od-in-{_tag()}", f"T{_tag()}"
    old = await _add_user(
        db_session, user_id="tu_old", employee_no=number,
        department_ids=(dept,), is_deleted=True,
    )

    stats = await sync.apply_members(
        db_session,
        [_feishu_user("tu_new", employee_no=number, department_ids=(dept,), dept_name="新部门")],
        tree_ids={dept},
    )

    assert old.is_deleted is False
    assert (old.feishu_user_id, old.feishu_open_id, old.department) == (
        "tu_new", "ou-tu_new", "新部门",
    )
    assert (stats["created"], stats["revived"]) == (0, 1)


async def test_employee_number_collision_skips_only_that_user(
    db_session: AsyncSession,
) -> None:
    """工号撞车只跳过撞的那个人并记错误，其余照常落库（以前整轮一个事务，一行撞约束全部回滚）。"""
    dept, number = f"od-in-{_tag()}", f"T{_tag()}"
    holder = await _add_user(
        db_session, user_id="tu_holder", employee_no=number, department_ids=(dept,),
    )
    changer = await _add_user(
        db_session, user_id="tu_chg", employee_no=f"T{_tag()}", department_ids=(dept,),
    )

    stats = await sync.apply_members(
        db_session,
        [
            _feishu_user("tu_holder", employee_no=number, department_ids=(dept,)),
            # 这个人在飞书里把工号填成了别人的
            _feishu_user("tu_chg", employee_no=number, department_ids=(dept,)),
            # 飞书里还有一个人也填了这个工号（库里还没有这个人）
            _feishu_user("tu_dup", employee_no=number, department_ids=(dept,)),
            # 正常的新人
            _feishu_user("tu_ok", employee_no=f"T{_tag()}", department_ids=(dept,)),
        ],
        tree_ids={dept},
    )

    dup = await db_session.scalar(select(User).where(User.feishu_user_id == "tu_dup"))
    ok = await db_session.scalar(select(User).where(User.feishu_user_id == "tu_ok"))
    assert dup is None and ok is not None
    assert len(stats["errors"]) == 2
    # 撞车的人本人还在飞书里：不能因为被跳过就算成离职
    assert holder.is_deleted is False and changer.is_deleted is False


async def test_resigned_user_listed_by_feishu_counts_as_gone(
    db_session: AsyncSession,
) -> None:
    """飞书保留了离职人员时接口仍会列出来：已标记离职的人不算「还在」，照常停用。"""
    dept = f"od-in-{_tag()}"
    resigned = await _add_user(
        db_session, user_id="tu_resigned", employee_no=f"T{_tag()}",
        department_ids=(dept,),
    )
    fetched = await _matched_group(db_session, {dept})
    fetched.append(_feishu_user("tu_resigned", department_ids=(dept,), resigned=True))

    stats = await sync.apply_members(db_session, fetched, tree_ids={dept})

    assert resigned.is_deleted is True
    assert stats["deactivated"] == 1


# ── 部门表 ───────────────────────────────────────────────────────────


def _dept(
    department_id: str, name: str, parent_id: str = "", *,
    leader: str = "", members: int = 0, order: int = 0,
) -> dict[str, Any]:
    """_bfs_departments_under 产出的部门形态。"""
    return {
        "department_id": department_id, "name": name,
        "parent_department_id": parent_id, "leader_user_id": leader,
        "member_count": members, "order": order,
    }


async def _departments(db: AsyncSession, ids: list[str]) -> dict[str, Department]:
    found = (await db.execute(
        select(Department).where(Department.feishu_department_id.in_(ids)),
    )).scalars().all()
    return {row.feishu_department_id: row for row in found}


async def test_departments_vanished_in_feishu_are_flagged(db_session: AsyncSession) -> None:
    """飞书已撤的部门标 status_is_deleted；别的树里的部门不动；在册部门的改名、换负责人照常更新。"""
    root, child, gone, outside = (
        f"od-root-{_tag()}", f"od-child-{_tag()}", f"od-gone-{_tag()}", f"od-out-{_tag()}",
    )
    db_session.add_all([
        Department(feishu_department_id=root, name="根", member_count=0, order=0),
        Department(feishu_department_id=child, name="旧名", parent_feishu_department_id=root),
        Department(feishu_department_id=gone, name="已撤", parent_feishu_department_id=child),
        Department(feishu_department_id=outside, name="别的树"),
    ])
    await db_session.flush()

    stats = await sync.apply_departments(db_session, [
        _dept(root, "根"),
        _dept(child, "新名", root, leader="leader-1", members=3, order=2),
    ])

    rows = await _departments(db_session, [root, child, gone, outside])
    assert rows[gone].status_is_deleted is True
    assert rows[outside].status_is_deleted is not True
    assert (rows[child].name, rows[child].leader_user_id, rows[child].order) == (
        "新名", "leader-1", 2,
    )
    assert (stats["removed"], stats["updated"]) == (1, 1)
    assert stats["removed_departments"] == ["已撤"]


async def test_removed_department_comes_back(db_session: AsyncSession) -> None:
    """之前被标撤的部门在飞书里重新出现时恢复，新部门照常新建。"""
    root, back, added = (
        f"od-root-{_tag()}", f"od-back-{_tag()}", f"od-new-{_tag()}",
    )
    db_session.add_all([
        Department(feishu_department_id=root, name="根"),
        Department(
            feishu_department_id=back, name="回归", parent_feishu_department_id=root,
            status_is_deleted=True,
        ),
    ])
    await db_session.flush()

    stats = await sync.apply_departments(db_session, [
        _dept(root, "根"), _dept(back, "回归", root), _dept(added, "新设", root),
    ])

    rows = await _departments(db_session, [root, back, added])
    assert rows[back].status_is_deleted is False
    assert added in rows and rows[added].status_is_deleted is False
    assert (stats["revived"], stats["created"]) == (1, 1)


# ── 拉取层 ───────────────────────────────────────────────────────────


async def test_fetch_aborts_when_a_page_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """任一页拉取失败就整轮抛错：出错那页不能当成空列表（否则会拿残缺名单判离职）。"""
    pages = iter([{
        "code": 0,
        "data": {"items": [{"user_id": "u1", "department_ids": ["d"]}],
                 "has_more": True, "page_token": "p2"},
    }])
    calls = 0

    async def fake_request(method: str, url: str, **kwargs: Any) -> dict[str, Any]:
        nonlocal calls
        calls += 1
        try:
            return next(pages)
        except StopIteration as exc:
            raise FeishuAPIError("飞书 API 失败 code=99991400") from exc

    monkeypatch.setattr(sync, "feishu_request", fake_request)
    monkeypatch.setattr(sync, "get_tenant_token", AsyncMock(return_value="token"))
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())  # 跳过重试退避

    with pytest.raises(FeishuAPIError):
        await sync._fetch_tree_users([{"department_id": "d", "name": "某部门"}])
    assert calls == 4  # 第 1 页成功，第 2 页重试 3 次仍失败


async def test_transient_feishu_error_is_retried(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """限流这类瞬时错误先重试，重试成功就不算失败。"""
    calls = 0

    async def flaky_request(method: str, url: str, **kwargs: Any) -> dict[str, Any]:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise FeishuAPIError("飞书 API 失败 code=99991400")
        return {"code": 0, "data": {"items": [], "has_more": False}}

    monkeypatch.setattr(sync, "feishu_request", flaky_request)
    monkeypatch.setattr(sync, "get_tenant_token", AsyncMock(return_value="token"))
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())

    assert await sync._paged("/departments", department_id_type="open_department_id") == []
    assert calls == 2


# ── 登录：软删账号的恢复 ──────────────────────────────────────────────


def _login_client(**body: Any) -> Any:
    """假的飞书 OAuth 客户端：exchange_code 直接返回给定的用户信息。"""
    resp = SimpleNamespace(success=lambda: True, data=SimpleNamespace(**body))
    return SimpleNamespace(exchange_code=AsyncMock(return_value=resp))


async def _login(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, **body: Any,
) -> str:
    """走一遍 SSO 回调；不去飞书补全部门/职位。"""
    monkeypatch.setattr(contact, "get_user_detail", AsyncMock(return_value=None))
    service = IdentityService(get_settings(), _login_client(**body), UserRepository())
    return await service.handle_callback(db, "code")


async def test_login_revives_soft_deleted_account(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """被通讯录同步停用的账号还能完成飞书登录，说明人还在：登录即恢复。"""
    user = await _add_user(
        db_session, user_id="tu_back", employee_no=f"T{_tag()}", is_deleted=True,
    )

    token = await _login(
        db_session, monkeypatch,
        open_id=user.feishu_open_id, user_id="tu_back",
        name="飞书上的名字", employee_no=user.employee_no,
    )

    assert token  # 拿到了登录态
    assert user.is_deleted is False
    assert user.name == "飞书上的名字"


async def test_login_claims_deleted_record_by_employee_no(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """回聘换了飞书账号、工号没变：登录时认领被停用的旧记录，而不是新建撞唯一约束。"""
    number = f"T{_tag()}"
    old = await _add_user(
        db_session, user_id="tu_old", employee_no=number, is_deleted=True,
    )

    await _login(
        db_session, monkeypatch, open_id="ou-new", user_id="tu_new",
        name="回聘", employee_no=number,
    )

    assert old.is_deleted is False
    assert (old.feishu_user_id, old.feishu_open_id) == ("tu_new", "ou-new")
    assert await db_session.scalar(
        select(User).where(User.employee_no == number),
    ) is old


async def test_soft_deleted_account_is_rejected_by_regular_lookups(
    db_session: AsyncSession,
) -> None:
    """默认查找仍然过滤软删账号（鉴权据此让停用的人立即失效），只有显式要求才连软删行一起找。"""
    user = await _add_user(
        db_session, user_id="tu_gone", employee_no=f"T{_tag()}", is_deleted=True,
    )
    repo = UserRepository()

    assert await repo.get_by_feishu_open_id(db_session, "ou-tu_gone") is None
    assert await repo.get_by_feishu_user_id(db_session, "tu_gone") is None
    assert await repo.get_by_feishu_open_id(
        db_session, "ou-tu_gone", include_deleted=True,
    ) is user
    assert await repo.get_deleted_by_employee_no(db_session, str(user.employee_no)) is user


# ── 手动接口 ─────────────────────────────────────────────────────────


async def test_dry_run_endpoint_returns_stats(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """POST /identity/sync/members?dry_run=true 同步返回统计（上线前先看会停用谁），不落库。"""
    fake_sync = AsyncMock(return_value={"created": 0, "deactivated": 3, "dry_run": True})
    monkeypatch.setattr(sync, "sync_members", fake_sync)

    resp = await client.post("/api/v1/identity/sync/members?dry_run=true")

    assert resp.status_code == 200
    assert resp.json()["data"]["deactivated"] == 3
    assert fake_sync.await_count == 1
    call = fake_sync.await_args
    assert call is not None and call.kwargs == {"dry_run": True}
