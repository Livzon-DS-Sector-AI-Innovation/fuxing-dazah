"""权限方案（service/base_access.py）：权限初始化的幂等与自检、逐人授权与重试、接口契约。

飞书用内存假件（FakeBitable）站在 HTTP 边界上模拟。
"""

from __future__ import annotations

import importlib
import json
import re
import uuid
from collections.abc import Iterator
from typing import Any
from unittest.mock import patch

import httpx
import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppException
from app.main import app
from app.modules.safety.constants import PUSH_OFF_REASON, Issue, make_issue
from app.modules.safety.feishu.bitable_client import BitableClient
from app.modules.safety.feishu.client import FeishuClient
from app.modules.safety.models import ArchiveChangeLog, TrainingArchive
from app.modules.safety.repository import (
    get_archive,
    list_archives_needing_access,
    upsert_raw_settings,
)
from app.modules.safety.router import get_card_dispatcher
from app.modules.safety.schemas import BootstrapIn
from app.modules.safety.service.base_access import (
    GRANT_FAILED_REASON,
    GRANT_RECOVERED_REASON,
    NOT_INITIALIZED_REASON,
    SETUP_REASON,
    AccessStats,
    grant_pending_access,
    setup_access,
)
from app.modules.safety.service.bitable_bootstrap import bootstrap
from app.modules.safety.service.change_log import Operator
from app.modules.safety.service.config import (
    KEY_EMPLOYEE_ROLE_ID,
    SafetySettings,
    load_settings,
)
from app.modules.safety.service.progress import MANAGED_OVERALL_STATUSES
from app.modules.safety.service.transit_sync import NOT_READY_MESSAGE
from tests.modules.safety.conftest import (
    ArchiveFactory,
    SessionFactory,
    log_window,
    make_test_user,
    unique_tag,
)
from tests.modules.safety.fake_bitable import FakeBitable
from tests.modules.safety.test_card_sender import archive_row, change_logs

SETUP_URL = "/api/v1/safety/bitable/access/setup"
RETRY_URL = "/api/v1/safety/archives/{archive_id}/access/retry"


def signer_role_id_of(fake: Any, app_token: str) -> str:
    role = fake.role(app_token, "签字人")
    assert role is not None
    return str(role["role_id"])


def patched_client(client: BitableClient) -> Any:
    """把路由里取多维表格客户端的入口换成连着假飞书的。

    包里的 router 名被 APIRouter 实例占了，按属性取不到真正的模块，要按模块名取。
    """
    return patch.object(
        importlib.import_module("app.modules.safety.router"),
        "open_bitable",
        return_value=client,
    )


#: 权限初始化第一次调用对飞书的请求：(方法, 去掉具体 id 的路径)
FIRST_RUN = [
    ("GET", "/open-apis/bitable/v1/apps/*/tables/*/fields"),  # 看「员工」字段在不在
    ("GET", "/open-apis/bitable/v1/apps/*"),
    ("PUT", "/open-apis/bitable/v1/apps/*"),  # 开启高级权限
    ("GET", "/open-apis/bitable/v1/apps/*/tables"),
    ("GET", "/open-apis/bitable/v1/apps/*/roles"),
    ("PUT", "/open-apis/bitable/v1/apps/*/roles/*"),  # 「普通用户」收成无权限
    ("POST", "/open-apis/bitable/v1/apps/*/roles"),  # 建角色「员工」
    ("GET", "/open-apis/base/v2/apps/*/roles"),  # v2 列角色（签字人要用 field_perm）
    ("POST", "/open-apis/base/v2/apps/*/roles"),  # 建角色「签字人」（v2）
    ("POST", "/open-apis/bitable/v1/apps/*/tables/*/records/batch_create"),  # 自检：写
    ("DELETE", "/open-apis/bitable/v1/apps/*/tables/*/records/*"),  # 自检：删
]
#: 第二次调用：只读 ＋ 自检，不再开权限、不再建角色（v2 列角色仍在，规则对就不写）
SECOND_RUN = [FIRST_RUN[0], FIRST_RUN[1], FIRST_RUN[3], FIRST_RUN[4], FIRST_RUN[7], FIRST_RUN[9], FIRST_RUN[10]]

EMPTY_STATS = {
    "granted": 0,
    "failed": 0,
    "exhausted": 0,
    "breaker_tripped": False,
    "skipped_reason": "",
}


def shape(request: httpx.Request) -> tuple[str, str]:
    """(方法, 去掉具体 id 的路径)。"""
    return (request.method, re.sub(r"/(bas|tbl|rec|rol)\d+", "/*", request.url.path))


def make_client(fake: FakeBitable) -> BitableClient:
    feishu = FeishuClient(
        app_id="cli_test",
        app_secret="s",
        http=httpx.AsyncClient(transport=fake.transport()),
    )
    return BitableClient(feishu)


async def bootstrapped(db: AsyncSession, fake: FakeBitable) -> BitableClient:
    """建好三张中转表并回写配置，返回连着这个假飞书的客户端。"""
    client = make_client(fake)
    await bootstrap(
        db,
        payload=BootstrapIn(create_base=True),
        operator=Operator.system(),
        client=client,
    )
    return client


async def scheme_ready(
    db: AsyncSession, fake: FakeBitable
) -> tuple[BitableClient, SafetySettings]:
    """中转表建好、权限初始化做完：返回客户端与做完时的设置。"""
    client = await bootstrapped(db, fake)
    await setup_access(db, client, operator=Operator.system())
    return client, await load_settings(db)


async def open_grants(db: AsyncSession, *departments: str) -> None:
    """推送开关打开、灰度部门就位：调度才会去授权。"""
    await upsert_raw_settings(
        db,
        {
            "push.enabled": "true",
            "archive.gray_departments": json.dumps(
                list(departments), ensure_ascii=False
            ),
        },
    )


async def with_transit_row(
    db: AsyncSession,
    client: BitableClient,
    settings: SafetySettings,
    archive_factory: ArchiveFactory,
    *,
    employee: str | None = "u_emp",
    status: str = "待启动",
    **extra: Any,
) -> TrainingArchive:
    """一份档案：有账号（缺省 u_emp），进度总表里它那一行已经建好。"""
    issues = extra.pop("issues", None)  # 异常标记是造数函数自己的参数，不进 extra
    archive = await archive_factory(
        tag=unique_tag()[:6],
        suffix="01",
        status=status,
        issues=issues,
        extra={"feishu_user_id": employee, **extra},
    )
    created = await client.batch_create_records(
        settings.bitable_app_token,
        settings.bitable_table_ids["progress"],
        [{"档案编号": archive.archive_no}],
    )
    archive.transit_progress_record_id = str(created[0]["record_id"])
    await db.flush()
    return archive


async def grant(sessions: SessionFactory, client: BitableClient) -> AccessStats:
    return await grant_pending_access(sessions, client=client)


async def setting_logs(db: AsyncSession, reason: str) -> list[ArchiveChangeLog]:
    """本用例内、某个原因写下的「员工」角色 id 变更记录。"""
    stmt = select(ArchiveChangeLog).where(
        ArchiveChangeLog.entity == "module_setting",
        ArchiveChangeLog.reason == reason,
        ArchiveChangeLog.field_name == KEY_EMPLOYEE_ROLE_ID,
        ArchiveChangeLog.changed_at >= log_window.since,
    )
    return list((await db.execute(stmt)).scalars().all())


def grant_calls(fake: FakeBitable) -> list[tuple[str, str]]:
    return [(request.method, request.url.path) for request in fake.requests]


class KickRecorder:
    """调度器替身：只记下被触发了几次。"""

    def __init__(self) -> None:
        self.kicks = 0

    def kick(self) -> None:
        self.kicks += 1


# ── 权限初始化 ──


async def test_setup_opens_advanced_permissions_locks_the_default_role_and_creates_the_employee_role(
    db_session: AsyncSession,
) -> None:
    fake = FakeBitable()
    client = await bootstrapped(db_session, fake)
    settings = await load_settings(db_session)
    app_token, progress = (
        settings.bitable_app_token,
        settings.bitable_table_ids["progress"],
    )
    start = len(fake.requests)

    result = await setup_access(
        db_session, client, operator=Operator.from_user(make_test_user())
    )

    role = fake.role(app_token, "员工")
    assert role is not None
    assert result.as_dict() == {
        "app_token": app_token,
        "role_id": role["role_id"],
        "advanced_permissions_enabled": True,
        "default_role_locked": True,
        "role_created": True,
        "employee_field_created": False,
        "signer_role_id": signer_role_id_of(fake, app_token),
        "signer_role_created": True,
        "signer_role_updated": False,
    }
    assert [shape(request) for request in fake.requests[start:]] == FIRST_RUN
    # 默认角色「普通用户」：所有数据表（含 Base 自带的「数据表」）都无权限
    default_role = fake.role(app_token, "普通用户")
    assert default_role is not None
    table_ids = [table["table_id"] for table in await client.list_tables(app_token)]
    assert default_role["table_roles"] == [
        {"table_id": table_id, "table_perm": 0} for table_id in table_ids
    ]
    # 角色「员工」：只对进度总表可阅读，且只读「员工」字段包含访问者本人的记录
    assert role["table_roles"] == [
        {
            "table_id": progress,
            "table_perm": 1,
            "rec_rule": {
                "conditions": [
                    {"field_name": "员工", "operator": "contains", "value": None}
                ],
                "conjunction": "and",
            },
        }
    ]
    # 角色 id 写回设置并留痕；自检的探测记录删干净了；没有出错信息
    settings = await load_settings(db_session)
    assert (settings.employee_role_id, settings.access_enabled) == (
        role["role_id"],
        True,
    )
    assert settings.access_setup_error == ""
    logs = await setting_logs(db_session, SETUP_REASON)
    assert [(row.old_value, row.new_value, row.operator_name) for row in logs] == [
        ("", role["role_id"], "safety测试用户")
    ]
    assert fake.tables[progress]["records"] == {}


async def test_a_second_setup_only_reads_and_self_checks(
    db_session: AsyncSession,
) -> None:
    fake = FakeBitable()
    client = await bootstrapped(db_session, fake)
    await setup_access(db_session, client, operator=Operator.system())
    start = len(fake.requests)

    result = await setup_access(db_session, client, operator=Operator.system())

    assert [shape(request) for request in fake.requests[start:]] == SECOND_RUN
    assert (
        result.advanced_permissions_enabled,
        result.default_role_locked,
        result.role_created,
        result.employee_field_created,
    ) == (False, False, False, False)
    assert (
        len(await setting_logs(db_session, SETUP_REASON)) == 1
    )  # 角色 id 没变，不再留痕


async def test_setup_adds_the_employee_field_to_an_old_base(
    db_session: AsyncSession,
) -> None:
    fake = FakeBitable()
    client = await bootstrapped(db_session, fake)
    progress = (await load_settings(db_session)).bitable_table_ids["progress"]
    fake.drop_field(progress, "员工")  # M1 时期建的 Base 没有这个字段

    result = await setup_access(db_session, client, operator=Operator.system())

    assert result.employee_field_created is True
    assert fake.field(progress, "员工")["type"] == 11
    again = await setup_access(db_session, client, operator=Operator.system())
    assert again.employee_field_created is False


async def test_setup_locks_the_default_role_again_for_tables_added_later(
    db_session: AsyncSession,
) -> None:
    fake = FakeBitable()
    client = await bootstrapped(db_session, fake)
    await setup_access(db_session, client, operator=Operator.system())
    app_token = (await load_settings(db_session)).bitable_app_token
    late = await client.create_table(app_token, "后来加的表", primary_field="档案编号")

    result = await setup_access(db_session, client, operator=Operator.system())

    assert (
        result.advanced_permissions_enabled,
        result.default_role_locked,
        result.role_created,
    ) == (
        False,
        True,
        False,
    )
    default_role = fake.role(app_token, "普通用户")
    assert default_role is not None
    assert {
        entry["table_id"]: entry["table_perm"] for entry in default_role["table_roles"]
    } == {table["table_id"]: 0 for table in await client.list_tables(app_token)}
    assert late in {entry["table_id"] for entry in default_role["table_roles"]}


async def test_setup_without_transit_tables_is_400_without_calling_feishu(
    db_session: AsyncSession,
) -> None:
    fake = FakeBitable()

    with pytest.raises(AppException) as exc_info:
        await setup_access(db_session, make_client(fake), operator=Operator.system())

    assert exc_info.value.message == NOT_READY_MESSAGE
    assert fake.requests == []


async def test_a_setup_that_cannot_write_keeps_the_error_and_still_saves_the_role(
    db_session: AsyncSession,
) -> None:
    fake = FakeBitable()
    client = await bootstrapped(db_session, fake)
    fake.fail_next("batch_create", 1254302)  # 开了高级权限，应用自己反而写不进去了

    with pytest.raises(AppException) as exc_info:
        await setup_access(db_session, client, operator=Operator.system())

    assert exc_info.value.status_code == 502
    assert "1254302" in exc_info.value.message
    assert "添加文档应用" in exc_info.value.message  # 告诉安环科怎么修
    settings = await load_settings(db_session)
    role = fake.role(settings.bitable_app_token, "员工")
    assert role is not None
    # 角色已建、id 已落库（修好后重跑接着做），出错信息也留着
    assert settings.employee_role_id == role["role_id"]
    assert settings.access_setup_error == exc_info.value.message
    assert len(await setting_logs(db_session, SETUP_REASON)) == 1


async def test_a_later_successful_setup_clears_the_error_and_releases_stuck_grants(
    db_session: AsyncSession,
    archive_factory: ArchiveFactory,
) -> None:
    fake = FakeBitable()
    client = await bootstrapped(db_session, fake)
    settings = await load_settings(db_session)
    stuck = await with_transit_row(
        db_session,
        client,
        settings,
        archive_factory,
        access_attempts=5,
        access_error="授予失败",
    )
    done = await with_transit_row(
        db_session,
        client,
        settings,
        archive_factory,
        access_attempts=2,
        access_granted_to="u_emp",
    )
    fake.fail_next("batch_create", 1254302)
    with pytest.raises(AppException):
        await setup_access(db_session, client, operator=Operator.system())

    result = await setup_access(
        db_session, client, operator=Operator.system()
    )  # 应用权限修好了

    assert result.role_created is False
    assert (await load_settings(db_session)).access_setup_error == ""
    released = await get_archive(db_session, stuck.id)
    assert released is not None
    assert (released.access_attempts, released.access_error) == (0, None)
    untouched = await get_archive(db_session, done.id)
    assert untouched is not None
    assert (untouched.access_attempts, untouched.access_granted_to) == (2, "u_emp")


# ── 逐人授权 ──


async def test_a_pending_archive_gets_access_in_three_steps(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: ArchiveFactory,
) -> None:
    fake = FakeBitable()
    client, settings = await scheme_ready(db_session, fake)
    archive = await with_transit_row(db_session, client, settings, archive_factory)
    await open_grants(db_session, archive.department)
    record_id = archive.transit_progress_record_id or ""
    start = len(fake.requests)

    stats = await grant(shared_session_factory, client)

    app_token, role_id, progress = (
        settings.bitable_app_token,
        settings.employee_role_id,
        settings.bitable_table_ids["progress"],
    )
    assert stats.as_dict() == {**EMPTY_STATS, "granted": 1}
    # 协作者（可阅读）→ 「员工」角色成员 → 那一行的「员工」字段
    assert grant_calls(fake)[start:] == [
        ("POST", f"/open-apis/drive/v1/permissions/{app_token}/members"),
        ("POST", f"/open-apis/bitable/v1/apps/{app_token}/roles/{role_id}/members"),
        (
            "POST",
            f"/open-apis/bitable/v1/apps/{app_token}/tables/{progress}/records/batch_update",
        ),
    ]
    assert fake.requests[-1].url.params["user_id_type"] == "user_id"
    assert json.loads(fake.requests[-1].content) == {
        "records": [{"record_id": record_id, "fields": {"员工": [{"id": "u_emp"}]}}]
    }
    assert fake.collaborators(app_token) == {"u_emp": "view"}
    assert fake.role_members(app_token, role_id) == ["u_emp"]
    row = await archive_row(shared_session_factory, archive.id)
    assert (row.access_granted_to, row.access_attempts, row.access_error) == (
        "u_emp",
        0,
        None,
    )

    # 已授权的档案下一轮不再碰
    assert (await grant(shared_session_factory, client)).as_dict() == EMPTY_STATS
    assert len(fake.requests) == start + 3


async def test_nothing_is_granted_unless_push_is_on_and_the_scheme_is_initialized(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: ArchiveFactory,
) -> None:
    fake = FakeBitable()
    client, settings = await scheme_ready(db_session, fake)
    archive = await with_transit_row(db_session, client, settings, archive_factory)
    start = len(fake.requests)
    await upsert_raw_settings(
        db_session,
        {
            "archive.gray_departments": json.dumps(
                [archive.department], ensure_ascii=False
            )
        },
    )

    # 推送开关关着：不发卡，也就不改中转表的协作者
    stats = await grant(shared_session_factory, client)
    assert stats.skipped_reason == PUSH_OFF_REASON

    # 推送开着，但没做权限初始化（角色 id 是空的）
    await open_grants(db_session, archive.department)
    await upsert_raw_settings(db_session, {KEY_EMPLOYEE_ROLE_ID: ""})
    stats = await grant(shared_session_factory, client)
    assert stats.skipped_reason == NOT_INITIALIZED_REASON
    assert len(fake.requests) == start


async def test_only_archives_that_need_access_are_listed(
    db_session: AsyncSession,
    archive_factory: ArchiveFactory,
) -> None:
    fake = FakeBitable()
    client, settings = await scheme_ready(db_session, fake)
    sure = await with_transit_row(db_session, client, settings, archive_factory)
    switched = await with_transit_row(
        db_session,
        client,
        settings,
        archive_factory,
        employee="u_new",
        access_granted_to="u_old",
    )  # 账号变过：要改授新账号
    inside = [
        sure,
        switched,
        await with_transit_row(
            db_session, client, settings, archive_factory, employee=None
        ),  # 没账号
        await with_transit_row(
            db_session, client, settings, archive_factory, access_granted_to="u_emp"
        ),  # 已授权
        await with_transit_row(
            db_session, client, settings, archive_factory, access_attempts=5
        ),  # 重试用尽
        await with_transit_row(
            db_session, client, settings, archive_factory, status="已终止"
        ),
    ]
    row_missing = await with_transit_row(db_session, client, settings, archive_factory)
    row_missing.transit_progress_record_id = None  # 中转表那一行还没建
    inside.append(row_missing)
    await with_transit_row(db_session, client, settings, archive_factory)  # 部门不在灰度名单
    await db_session.flush()

    listed = await list_archives_needing_access(
        db_session,
        departments=[row.department for row in inside],
        statuses=MANAGED_OVERALL_STATUSES,
        max_attempts=5,
        limit=100,
    )

    assert {row.id for row in listed} == {sure.id, switched.id}


async def test_a_failing_grant_is_retried_and_flagged_after_five_attempts(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: ArchiveFactory,
) -> None:
    fake = FakeBitable()
    client, settings = await scheme_ready(db_session, fake)
    archive = await with_transit_row(db_session, client, settings, archive_factory)
    await open_grants(db_session, archive.department)
    fake.fail_next("add_role_member", 1254048, times=5)  # 飞书一直说成员不存在

    for attempt in range(1, 6):
        stats = await grant(shared_session_factory, client)

        assert (stats.granted, stats.failed, stats.exhausted) == (
            0,
            1,
            int(attempt == 5),
        )
        row = await archive_row(shared_session_factory, archive.id)
        assert (row.access_attempts, row.access_granted_to) == (attempt, None)
        assert "1254048" in (row.access_error or "")
    row = await archive_row(shared_session_factory, archive.id)
    assert row.issues == [make_issue(Issue.ACCESS_NOT_GRANTED, "feishu_user_id")]
    log = (await change_logs(shared_session_factory, archive.id))[-1]
    assert (log[0], log[1], log[4], log[5]) == (
        "archive",
        "issues",
        "system",
        GRANT_FAILED_REASON,
    )

    # 用尽了就不再自动重试，等人工点「重试」
    start = len(fake.requests)
    assert (await grant(shared_session_factory, client)).as_dict() == EMPTY_STATS
    assert len(fake.requests) == start


async def test_a_transport_failure_stops_the_round_without_burning_an_attempt(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: ArchiveFactory,
) -> None:
    fake = FakeBitable()
    client, settings = await scheme_ready(db_session, fake)
    first = await with_transit_row(
        db_session, client, settings, archive_factory, employee="u_a"
    )
    second = await with_transit_row(
        db_session, client, settings, archive_factory, employee="u_b"
    )
    await open_grants(db_session, first.department, second.department)
    fake.fail_transport("add_role_member", times=3)  # 客户端试满三次后放弃

    stats = await grant(shared_session_factory, client)

    # 网络问题不算授权失败：这一轮到此为止，两份的次数都没动
    assert stats.as_dict() == {**EMPTY_STATS, "breaker_tripped": True}
    assert set(fake.collaborators(settings.bitable_app_token)) < {
        "u_a",
        "u_b",
    }  # 只试了排在前面的那一份
    rows = [
        await archive_row(shared_session_factory, row.id) for row in (first, second)
    ]
    assert [row.access_attempts for row in rows] == [0, 0]
    assert sorted("网络异常" in (row.access_error or "") for row in rows) == [
        False,
        True,
    ]

    # 网络恢复后接着授权
    stats = await grant(shared_session_factory, client)
    assert stats.as_dict() == {**EMPTY_STATS, "granted": 2}
    assert fake.collaborators(settings.bitable_app_token) == {
        "u_a": "view",
        "u_b": "view",
    }


async def test_an_employee_who_is_already_a_higher_permission_collaborator_is_left_alone(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: ArchiveFactory,
) -> None:
    fake = FakeBitable()
    client, settings = await scheme_ready(db_session, fake)
    archive = await with_transit_row(db_session, client, settings, archive_factory)
    await open_grants(db_session, archive.department)
    fake.add_collaborator(
        settings.bitable_app_token, "u_emp", perm="full_access"
    )  # 比如安环科自己

    stats = await grant(shared_session_factory, client)

    # 飞书回 1063003：核对名单，确实已是协作者，权限不降、照常往后做
    assert stats.as_dict() == {**EMPTY_STATS, "granted": 1}
    assert fake.calls("list_collaborators") == 1
    assert fake.collaborators(settings.bitable_app_token) == {"u_emp": "full_access"}
    assert fake.role_members(settings.bitable_app_token, settings.employee_role_id) == [
        "u_emp"
    ]
    row = await archive_row(shared_session_factory, archive.id)
    assert row.access_granted_to == "u_emp"


async def test_a_collaborator_added_in_the_feishu_ui_is_matched_by_open_id(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: ArchiveFactory,
) -> None:
    """在飞书界面上手动加的协作者，名单里登记的是 open_id（2026-12-07 在在用 Base 上实测）：
    按 user_id 对不上，要拿通讯录查到的 open_id 再对一次，否则会被当成真被拒。"""
    fake = FakeBitable()
    client, settings = await scheme_ready(db_session, fake)
    archive = await with_transit_row(db_session, client, settings, archive_factory)
    await open_grants(db_session, archive.department)
    fake.open_ids["u_emp"] = "ou_emp"
    fake.add_collaborator(
        settings.bitable_app_token, "ou_emp", perm="full_access", member_type="openid"
    )

    stats = await grant(shared_session_factory, client)

    assert stats.as_dict() == {**EMPTY_STATS, "granted": 1}
    assert fake.calls("add_collaborator") == 1
    assert fake.calls("lookup_open_id") == 1
    # 权限不降（还是界面上给的那个），名单里也没有多出一条 user_id 的重复项
    assert fake.collaborators(settings.bitable_app_token) == {"ou_emp": "full_access"}
    assert fake.role_members(settings.bitable_app_token, settings.employee_role_id) == [
        "u_emp"
    ]
    row = await archive_row(shared_session_factory, archive.id)
    assert row.access_granted_to == "u_emp"


async def test_a_rejected_collaborator_add_fails_unless_the_person_is_already_on_the_list(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: ArchiveFactory,
) -> None:
    fake = FakeBitable()
    client, settings = await scheme_ready(db_session, fake)
    archive = await with_transit_row(db_session, client, settings, archive_factory)
    await open_grants(db_session, archive.department)
    fake.fail_next(
        "add_collaborator", 1063003
    )  # 协作者数到上限、企业管控策略……真被拒了

    stats = await grant(shared_session_factory, client)

    assert stats.as_dict() == {**EMPTY_STATS, "failed": 1}
    assert fake.calls("add_role_member") == 0  # 没成为协作者，后面的步骤不做
    assert fake.calls("lookup_open_id") == 1  # 按 user_id 对不上之后又按 open_id 对过一次
    row = await archive_row(shared_session_factory, archive.id)
    assert (row.access_attempts, row.access_granted_to) == (1, None)
    assert "1063003" in (row.access_error or "")


async def test_an_account_change_grants_the_new_one_and_drops_the_old_one_from_the_role(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: ArchiveFactory,
) -> None:
    fake = FakeBitable()
    client, settings = await scheme_ready(db_session, fake)
    archive = await with_transit_row(
        db_session,
        client,
        settings,
        archive_factory,
        employee="u_new",
        access_granted_to="u_old",
    )
    await open_grants(db_session, archive.department)
    app_token, role_id = settings.bitable_app_token, settings.employee_role_id
    fake.bases[app_token]["role_members"][role_id] = ["u_old"]

    stats = await grant(shared_session_factory, client)

    assert stats.as_dict() == {**EMPTY_STATS, "granted": 1}
    assert fake.role_members(app_token, role_id) == ["u_new"]
    assert fake.collaborators(app_token) == {"u_new": "view"}
    record = fake.tables[settings.bitable_table_ids["progress"]]["records"][
        archive.transit_progress_record_id or ""
    ]
    assert record["员工"] == [{"id": "u_new"}]
    row = await archive_row(shared_session_factory, archive.id)
    assert row.access_granted_to == "u_new"


async def test_a_successful_grant_clears_the_flag(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: ArchiveFactory,
) -> None:
    fake = FakeBitable()
    client, settings = await scheme_ready(db_session, fake)
    archive = await with_transit_row(
        db_session,
        client,
        settings,
        archive_factory,
        access_attempts=4,
        access_error="上次的错",
        issues=[make_issue(Issue.ACCESS_NOT_GRANTED, "feishu_user_id")],
    )
    await open_grants(db_session, archive.department)

    stats = await grant(shared_session_factory, client)

    assert stats.as_dict() == {**EMPTY_STATS, "granted": 1}
    row = await archive_row(shared_session_factory, archive.id)
    assert (row.issues, row.access_attempts, row.access_error) == (None, 0, None)
    log = (await change_logs(shared_session_factory, archive.id))[-1]
    assert (log[1], json.loads(log[2] or "null"), log[3], log[4], log[5]) == (
        "issues",
        [make_issue(Issue.ACCESS_NOT_GRANTED, "feishu_user_id")],
        None,
        "system",
        GRANT_RECOVERED_REASON,
    )


# ── HTTP 契约 ──


async def test_setup_endpoint_requires_config_manage(
    db_client: AsyncClient, read_only_permissions: Iterator[None]
) -> None:
    res = await db_client.post(SETUP_URL)

    assert res.status_code == 403


async def test_setup_endpoint_runs_the_setup_as_the_current_user(
    db_client: AsyncClient, db_session: AsyncSession
) -> None:
    fake = FakeBitable()
    client = await bootstrapped(db_session, fake)

    with patched_client(client):
        res = await db_client.post(SETUP_URL)

    assert res.status_code == 200, res.text
    body = res.json()
    settings = await load_settings(db_session)
    role = fake.role(settings.bitable_app_token, "员工")
    assert role is not None
    assert body["code"] == 200
    assert body["message"] == "权限初始化完成"
    assert body["data"] == {
        "app_token": settings.bitable_app_token,
        "role_id": role["role_id"],
        "advanced_permissions_enabled": True,
        "default_role_locked": True,
        "role_created": True,
        "employee_field_created": False,
        "signer_role_id": signer_role_id_of(fake, settings.bitable_app_token),
        "signer_role_created": True,
        "signer_role_updated": False,
    }
    assert [
        row.operator_name for row in await setting_logs(db_session, SETUP_REASON)
    ] == ["safety测试用户"]


async def test_setup_endpoint_turns_a_feishu_failure_into_502_and_keeps_the_error(
    db_client: AsyncClient, db_session: AsyncSession
) -> None:
    fake = FakeBitable()
    client = await bootstrapped(db_session, fake)
    fake.fail_next("list_roles", 230013)

    with patched_client(client):
        res = await db_client.post(SETUP_URL)

    assert res.status_code == 502
    assert "列出自定义角色" in res.json()["message"]
    assert "列出自定义角色" in (await load_settings(db_session)).access_setup_error


async def test_setup_endpoint_without_a_configured_base_is_400_without_calling_feishu(
    db_client: AsyncClient,
) -> None:
    fake = FakeBitable()

    with patched_client(make_client(fake)):
        res = await db_client.post(SETUP_URL)

    assert res.status_code == 400
    assert "中转表未初始化" in res.json()["message"]
    assert fake.requests == []


async def test_retry_endpoint_resets_the_attempts_and_kicks_a_round(
    db_client: AsyncClient, db_session: AsyncSession, archive_factory: ArchiveFactory
) -> None:
    archive = await archive_factory(
        tag=unique_tag()[:6],
        suffix="01",
        extra={"access_attempts": 5, "access_error": "飞书接口调用失败"},
    )
    stub = KickRecorder()
    app.dependency_overrides[get_card_dispatcher] = lambda: stub

    res = await db_client.post(RETRY_URL.format(archive_id=archive.id))

    assert res.status_code == 200, res.text
    assert res.json()["message"] == "已安排重试"
    assert res.json()["data"]["archive_no"] == archive.archive_no
    assert stub.kicks == 1
    row = await get_archive(db_session, archive.id)
    assert row is not None
    assert (row.access_attempts, row.access_error) == (0, None)


async def test_retry_endpoint_requires_manage_permission(
    db_client: AsyncClient,
    archive_factory: ArchiveFactory,
    read_only_permissions: Iterator[None],
) -> None:
    archive = await archive_factory(tag=unique_tag()[:6], suffix="01")
    stub = KickRecorder()
    app.dependency_overrides[get_card_dispatcher] = lambda: stub

    res = await db_client.post(RETRY_URL.format(archive_id=archive.id))

    assert res.status_code == 403
    assert stub.kicks == 0


async def test_retry_endpoint_404s_for_an_unknown_archive(
    db_client: AsyncClient,
) -> None:
    stub = KickRecorder()
    app.dependency_overrides[get_card_dispatcher] = lambda: stub

    res = await db_client.post(RETRY_URL.format(archive_id=uuid.uuid4()))

    assert res.status_code == 404
    assert stub.kicks == 0
