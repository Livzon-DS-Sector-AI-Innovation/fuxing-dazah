"""排班班组成员部门校验的数据源：按通讯录同步的最新部门算，调岗后跟着变。

业务背景（2026-12-16 用户口径「限定死」）：排班班组成员只收质量控制部的人。账号上的
department 只在通讯录同步第一次建号时写入，之后调岗不刷新（SSO 登录也不写）；而
feishu_department_ids 每次同步都刷新。此前规则读的是旧的那一列：调入质量控制部的人仍被判为
原部门（前端下拉里没有、保存被 400），调出去的人还能被加回。

PR #77 评审指出：原单测把「按 ID 取部门名」打了桩，覆盖不到数据源。这里连真实库验证：
department 是旧值、feishu_department_ids 是新值时，取出来的是主部门的当前名称。
（人员与部门都是随机值，事务结束回滚，不在共享库留数据。）
"""

from __future__ import annotations

import json
import uuid
from types import SimpleNamespace
from typing import cast

import pytest
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

import app.modules.quality.repository as quality_repository
import app.modules.quality.repository._env as quality_repository_env
from app.modules.quality.api import _env as api
from app.platform.identity.models import Department, User
from app.platform.identity.public_api import get_user_departments, list_user_departments

QC = "质量控制部（QC部）"
FORMER = "发酵工程部"
FAKE_USER = cast("User", SimpleNamespace(id=uuid.uuid4()))  # 候选人员接口只做门禁，不读当前用户


async def _department(db: AsyncSession, name: str) -> str:
    """造一个飞书部门（随机 ID），返回它的 feishu_department_id。"""
    feishu_id = f"od-{uuid.uuid4().hex[:12]}"
    db.add(Department(feishu_department_id=feishu_id, name=name))
    await db.flush()
    return feishu_id


def _user(name: str, *, stored_department: str | None, current_department_ids: list[str] | None) -> User:
    """造一个账号：department 是建号时写入的旧值，feishu_department_ids 是每次同步刷新的新值。"""
    return User(
        name=f"{name}{uuid.uuid4().hex[:6]}",
        department=stored_department,
        feishu_department_ids=(
            json.dumps(current_department_ids, ensure_ascii=False) if current_department_ids else None
        ),
    )


@pytest.mark.asyncio
async def test_members_are_judged_by_their_current_department(db_session: AsyncSession) -> None:
    """调入质量控制部的人按现在的部门算；调出去的人不再算，即使账号上还写着旧部门。

    业务场景：张三从发酵工程部调入质量控制部做检验员，要排进班组；李四去年从质量控制部
    调去发酵工程部。通讯录同步之后两个人的账号上 department 都还是入职时的部门，
    只有飞书部门 ID 是新的——保存班组时的校验要按新的算。
    """
    qc_id, former_id = await _department(db_session, QC), await _department(db_session, FORMER)
    moved_in = _user("调入员", stored_department=FORMER, current_department_ids=[qc_id])
    moved_out = _user("调出员", stored_department=QC, current_department_ids=[former_id])
    db_session.add_all([moved_in, moved_out])
    await db_session.flush()

    departments = await get_user_departments(db_session, [moved_in.id, moved_out.id])

    assert departments == {moved_in.id: QC, moved_out.id: FORMER}
    rule = quality_repository.members_outside_shift_department
    assert rule([moved_in.id, moved_out.id], departments) == [moved_out.id]
    assert rule([moved_in.id], departments) == []


@pytest.mark.asyncio
async def test_accounts_without_synced_department_ids_fall_back_to_stored_department(
    db_session: AsyncSession,
) -> None:
    """老数据没存飞书部门 ID、或部门表里查不到这个 ID：回落到账号上的 department，不至于判成部门不明。"""
    legacy = _user("老账号", stored_department=QC, current_department_ids=None)
    orphan = _user(
        "部门已撤", stored_department=FORMER, current_department_ids=["od-not-in-departments"],
    )
    db_session.add_all([legacy, orphan])
    await db_session.flush()

    departments = await get_user_departments(db_session, [legacy.id, orphan.id])

    assert departments == {legacy.id: QC, orphan.id: FORMER}


@pytest.mark.asyncio
async def test_deleted_departments_fall_back_to_stored_department(db_session: AsyncSession) -> None:
    """主部门已删除（飞书侧撤掉 / 平台软删除）的账号换不出它的名字，回落到账号上的 department，不再算质量控制部。

    业务场景：质量控制部撤编，部门表里这一行标了已删除，但成员的 feishu_department_ids 还指着它
    （部门同步先跑完、成员同步没跟上）。此前照样能换出「质量控制部」这个名字，这些人继续被判成
    质量控制部、出现在班组成员下拉里；已删除的部门不能再代表「现在的部门」。
    """
    feishu_removed_id, soft_deleted_id = f"od-{uuid.uuid4().hex[:12]}", f"od-{uuid.uuid4().hex[:12]}"
    db_session.add_all([
        Department(feishu_department_id=feishu_removed_id, name=QC, status_is_deleted=True),
        Department(feishu_department_id=soft_deleted_id, name=QC, is_deleted=True),
    ])
    feishu_removed = _user("部门飞书已删", stored_department=FORMER, current_department_ids=[feishu_removed_id])
    soft_deleted = _user("部门平台已删", stored_department=FORMER, current_department_ids=[soft_deleted_id])
    db_session.add_all([feishu_removed, soft_deleted])
    await db_session.flush()
    member_ids = [feishu_removed.id, soft_deleted.id]

    departments = await get_user_departments(db_session, member_ids)

    assert departments == {feishu_removed.id: FORMER, soft_deleted.id: FORMER}
    rule = quality_repository.members_outside_shift_department
    assert rule(member_ids, departments) == member_ids
    briefs = {b.id: b.department for b in await list_user_departments(db_session)}
    assert briefs[feishu_removed.id] == FORMER
    assert briefs[soft_deleted.id] == FORMER


@pytest.mark.asyncio
async def test_deleted_or_unknown_users_are_not_returned(db_session: AsyncSession) -> None:
    """已删除的账号、查不到的 ID 不出现在结果里（调用方按「部门不明」拦下）。"""
    gone = _user("已删除", stored_department=QC, current_department_ids=None)
    db_session.add(gone)
    await db_session.flush()
    gone.is_deleted = True
    await db_session.flush()

    assert await get_user_departments(db_session, [gone.id, uuid.uuid4()]) == {}


@pytest.mark.asyncio
async def test_member_candidates_endpoint_lists_quality_control_by_current_department(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """班组成员下拉的数据源接口：列出主部门在质量控制部的人，按当前部门算。

    业务场景：排班看板配置班组，成员下拉此前拿整份人员名单、按上面的部门名自己筛——那上面是
    建号时的旧值，调入的人筛不出来。改成后端给「谁可选」，规则只在后端这一处。
    """
    tag = uuid.uuid4().hex[:6]
    qc_name, former_name = f"{QC}-{tag}", f"{FORMER}-{tag}"
    qc_id, former_id = await _department(db_session, qc_name), await _department(db_session, former_name)
    moved_in = _user("候选调入", stored_department=f"{FORMER}-{tag}", current_department_ids=[qc_id])
    moved_out = _user("候选调出", stored_department=f"{QC}-{tag}", current_department_ids=[former_id])
    db_session.add_all([moved_in, moved_out])
    await db_session.flush()
    # 规则认的是部门名前缀；换成这次随机出的名字，共享库里真实的质量控制部人员不会被列进来
    monkeypatch.setattr(
        quality_repository_env, "SHIFT_MEMBER_DEPARTMENT_PREFIX", f"{QC}-{tag}",
    )

    res: JSONResponse = await api.list_shift_member_candidates_endpoint(  # type: ignore[arg-type]
        db=db_session, _user=FAKE_USER,
    )

    body = json.loads(res.body)
    listed = {row["id"]: row for row in body["data"]}
    assert set(listed) == {str(moved_in.id)}, "只列现在在质量控制部的人"
    assert listed[str(moved_in.id)]["department"] == qc_name
    assert listed[str(moved_in.id)]["name"] == moved_in.name


@pytest.mark.asyncio
async def test_list_user_departments_returns_everyone_with_current_names(
    db_session: AsyncSession,
) -> None:
    """全部在册用户及其主部门当前名称：换不到的回落、已删除的不列。"""
    qc_id = await _department(db_session, QC)
    moved_in = _user("全体调入", stored_department=FORMER, current_department_ids=[qc_id])
    legacy = _user("全体老账号", stored_department=FORMER, current_department_ids=None)
    gone = _user("全体已删除", stored_department=FORMER, current_department_ids=None)
    db_session.add_all([moved_in, legacy, gone])
    await db_session.flush()
    gone.is_deleted = True
    await db_session.flush()

    briefs = {b.id: b.department for b in await list_user_departments(db_session)}

    assert briefs[moved_in.id] == QC
    assert briefs[legacy.id] == FORMER
    assert gone.id not in briefs

