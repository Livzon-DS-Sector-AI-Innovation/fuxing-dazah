"""责任书权限方案（service/resp_access.py）：权限初始化的幂等与自检、逐条授权。

飞书用内存假件（FakeBitable）站在 HTTP 边界上模拟。
"""

from __future__ import annotations

import re
import uuid
from typing import Any

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppException
from app.modules.safety.constants import (
    ACCESS_MAX_ATTEMPTS,
    RESP_FIELD_ATTACHMENT,
    RESP_FIELD_SIGNED_PDF,
    RESP_FIELD_RESP_NO,
    RESP_FIELD_SIGNATURE,
    RESP_FIELD_SIGNER,
    RESP_SIGNER_ROLE_NAME,
    RESP_STATUS_PENDING_SIGN,
    RESP_STATUS_ROW_PENDING,
)
from app.modules.safety.feishu.bitable_client import BitableClient
from app.modules.safety.feishu.client import FeishuClient
from app.modules.safety.models import ArchiveChangeLog, RespSignature
from app.modules.safety.repository import upsert_raw_settings
from app.modules.safety.service import resp_access, resp_bootstrap
from app.modules.safety.service.change_log import (
    ENTITY_MODULE_SETTING,
    Operator,
)
from app.modules.safety.service.config import (
    KEY_RESP_SIGNER_ROLE_ID,
    SafetySettings,
    load_settings,
)
from tests.modules.safety.conftest import (
    SessionFactory,
    log_window,
    unique_tag,
)
from tests.modules.safety.fake_bitable import FakeBitable


def make_client(fake: FakeBitable) -> BitableClient:
    feishu = FeishuClient(
        app_id="cli_test",
        app_secret="s",
        http=httpx.AsyncClient(transport=fake.transport()),
    )
    return BitableClient(feishu)


async def resp_bootstrapped(db: AsyncSession, fake: FakeBitable) -> BitableClient:
    """责任书 Base 与签字表先建好，返回连着这个假飞书的客户端。"""
    client = make_client(fake)
    await resp_bootstrap.bootstrap(db, operator=Operator.system(), client=client)
    return client


async def scheme_ready(
    db: AsyncSession, fake: FakeBitable
) -> tuple[BitableClient, SafetySettings]:
    """责任书表建好、权限初始化做完：返回客户端与做完时的设置。"""
    client = await resp_bootstrapped(db, fake)
    await resp_access.setup_resp_access(db, client, operator=Operator.system())
    return client, await load_settings(db)


async def make_signature(
    db: AsyncSession,
    *,
    user_id: str = "u_emp",
    status: str = RESP_STATUS_PENDING_SIGN,
    **extra: Any,
) -> RespSignature:
    """一条签署记录：有账号（缺省 u_emp），行已建好（待签）。"""
    tag = unique_tag().lower()
    signature = RespSignature(
        task_id=uuid.uuid4(),
        employee_no=f"RSP-{tag}",
        employee_name="张三",
        department="一车间",
        feishu_user_id=user_id,
        resp_no=f"RZS-2027-{tag}",
        bitable_record_id=f"rec{tag}",
        status=status,
        **extra,
    )
    db.add(signature)
    await db.flush()
    return signature


async def signature_row(db: AsyncSession, signature_id: uuid.UUID) -> RespSignature:
    row = await db.get(RespSignature, signature_id)
    assert row is not None
    return row


async def role_id_logs(db: AsyncSession) -> list[ArchiveChangeLog]:
    """本用例内写下的「责任书签字人」角色 id 变更记录。"""
    stmt = select(ArchiveChangeLog).where(
        ArchiveChangeLog.entity == ENTITY_MODULE_SETTING,
        ArchiveChangeLog.field_name == KEY_RESP_SIGNER_ROLE_ID,
        ArchiveChangeLog.changed_at >= log_window.since,
    )
    return list((await db.execute(stmt)).scalars().all())


def shape(request: httpx.Request) -> tuple[str, str]:
    """(方法, 去掉具体 id 的路径)。"""
    return (request.method, re.sub(r"/(bas|tbl|rec|rol|fil)\d+", "/*", request.url.path))


#: 权限初始化第一次调用对飞书的请求：(方法, 去掉具体 id 的路径)
FIRST_RUN = [
    ("GET", "/open-apis/bitable/v1/apps/*"),  # Base 元数据（高级权限开没开）
    ("PUT", "/open-apis/bitable/v1/apps/*"),  # 开启高级权限
    ("GET", "/open-apis/bitable/v1/apps/*/tables"),
    ("GET", "/open-apis/bitable/v1/apps/*/roles"),
    ("PUT", "/open-apis/bitable/v1/apps/*/roles/*"),  # 「普通用户」收成无权限
    ("GET", "/open-apis/base/v2/apps/*/roles"),  # v2 列角色（field_perm 要它）
    ("POST", "/open-apis/base/v2/apps/*/roles"),  # 建角色「责任书签字人」（v2）
    ("POST", "/open-apis/bitable/v1/apps/*/tables/*/records/batch_create"),  # 自检：写
    ("DELETE", "/open-apis/bitable/v1/apps/*/tables/*/records/*"),  # 自检：删
]
#: 第二次调用：只读 ＋ 自检，不再开权限、不再建角色（规则对就不写）
SECOND_RUN = [
    FIRST_RUN[0],
    FIRST_RUN[2],
    FIRST_RUN[3],
    FIRST_RUN[5],
    FIRST_RUN[7],
    FIRST_RUN[8],
]

#: 角色「责任书签字人」的完整规则（rec_rule contains 本人；附件可阅读、签字可编辑、其余可阅读）
EXPECTED_ROLE_RULES = {
    "table_perm": 2,
    "rec_rule": {
        "conditions": [
            {"field_name": RESP_FIELD_SIGNER, "operator": "contains", "value": None}
        ],
        "conjunction": "and",
    },
    "field_perm": {
        "责任书编号": 1,
        "应签人": 1,
        "姓名": 1,
        "部门": 1,
        "年度": 1,
        "模板版本": 1,
        RESP_FIELD_ATTACHMENT: 1,
        RESP_FIELD_SIGNED_PDF: 1,
        RESP_FIELD_SIGNATURE: 3,
        "最后更新时间": 1,
        "修改人": 1,
    },
    "allow_add_record": False,
    "allow_delete_record": False,
    "other_perm": 0,
}


# ── 权限初始化 ──


async def test_setup_opens_advanced_permissions_locks_the_default_role_and_creates_the_signer_role(
    db_session: AsyncSession,
) -> None:
    fake = FakeBitable()
    client = await resp_bootstrapped(db_session, fake)
    settings = await load_settings(db_session)
    app_token, resp_table = settings.resp_base_app_token, settings.resp_table_id
    start = len(fake.requests)

    result = await resp_access.setup_resp_access(
        db_session, client, operator=Operator.system()
    )

    role = fake.role(app_token, RESP_SIGNER_ROLE_NAME)
    assert role is not None
    assert result.as_dict() == {
        "app_token": app_token,
        "role_id": role["role_id"],
        "advanced_permissions_enabled": True,
        "default_role_locked": True,
        "role_created": True,
        "role_updated": False,
    }
    assert [shape(request) for request in fake.requests[start:]] == FIRST_RUN
    # 默认角色「普通用户」：所有数据表（含 Base 自带的「数据表」）都无权限
    default_role = fake.role(app_token, "普通用户")
    assert default_role is not None
    table_ids = [table["table_id"] for table in await client.list_tables(app_token)]
    assert default_role["table_roles"] == [
        {"table_id": table_id, "table_perm": 0} for table_id in table_ids
    ]
    # 角色「责任书签字人」：只读「应签人」包含访问者本人的记录；附件可阅读、签字可编辑
    [table_role] = role["table_roles"]
    assert table_role["table_id"] == resp_table
    for key, expected in EXPECTED_ROLE_RULES.items():
        assert table_role[key] == expected, key
    # 角色 id 写回只读设置键并留痕；自检的探测记录删干净了
    settings = await load_settings(db_session)
    assert settings.resp_signer_role_id == role["role_id"]
    logs = await role_id_logs(db_session)
    assert [(row.old_value, row.new_value, row.reason) for row in logs] == [
        ("", role["role_id"], "责任书权限初始化")
    ]
    assert all(row.operator_type == "system" for row in logs)
    assert fake.tables[resp_table]["records"] == {}


async def test_a_second_setup_only_reads_and_self_checks(db_session: AsyncSession) -> None:
    fake = FakeBitable()
    client = await resp_bootstrapped(db_session, fake)
    await resp_access.setup_resp_access(db_session, client, operator=Operator.system())
    start = len(fake.requests)
    log_count = len(await role_id_logs(db_session))

    result = await resp_access.setup_resp_access(
        db_session, client, operator=Operator.system()
    )

    assert [shape(request) for request in fake.requests[start:]] == SECOND_RUN
    assert (
        result.advanced_permissions_enabled,
        result.default_role_locked,
        result.role_created,
        result.role_updated,
    ) == (False, False, False, False)
    assert len(await role_id_logs(db_session)) == log_count  # 角色 id 没变，不再留痕


async def test_setup_rewrites_role_rules_that_drifted(db_session: AsyncSession) -> None:
    fake = FakeBitable()
    client = await resp_bootstrapped(db_session, fake)
    await resp_access.setup_resp_access(db_session, client, operator=Operator.system())
    app_token = (await load_settings(db_session)).resp_base_app_token
    role = fake.role(app_token, RESP_SIGNER_ROLE_NAME)
    assert role is not None
    # 有人手滑把「签字」收成可阅读、又放开了新增记录
    role["table_roles"][0]["field_perm"][RESP_FIELD_SIGNATURE] = 1
    role["table_roles"][0]["allow_add_record"] = True

    result = await resp_access.setup_resp_access(
        db_session, client, operator=Operator.system()
    )

    assert result.role_created is False
    assert result.role_updated is True
    role = fake.role(app_token, RESP_SIGNER_ROLE_NAME)
    assert role is not None
    [table_role] = role["table_roles"]
    for key, expected in EXPECTED_ROLE_RULES.items():
        assert table_role[key] == expected, key


async def test_setup_locks_the_default_role_again_for_tables_added_later(
    db_session: AsyncSession,
) -> None:
    fake = FakeBitable()
    client = await resp_bootstrapped(db_session, fake)
    await resp_access.setup_resp_access(db_session, client, operator=Operator.system())
    app_token = (await load_settings(db_session)).resp_base_app_token
    late = await client.create_table(app_token, "后来加的表", primary_field=RESP_FIELD_RESP_NO)

    result = await resp_access.setup_resp_access(
        db_session, client, operator=Operator.system()
    )

    assert (
        result.advanced_permissions_enabled,
        result.default_role_locked,
        result.role_created,
    ) == (False, True, False)
    default_role = fake.role(app_token, "普通用户")
    assert default_role is not None
    assert {
        entry["table_id"]: entry["table_perm"] for entry in default_role["table_roles"]
    } == {table["table_id"]: 0 for table in await client.list_tables(app_token)}
    assert late in {entry["table_id"] for entry in default_role["table_roles"]}


async def test_setup_without_bootstrap_is_400_without_calling_feishu(
    db_session: AsyncSession,
) -> None:
    fake = FakeBitable()

    with pytest.raises(AppException) as caught:
        await resp_access.setup_resp_access(
            db_session, make_client(fake), operator=Operator.system()
        )

    assert caught.value.status_code == 400
    assert "责任书 Base 未初始化" in caught.value.message
    assert fake.requests == []


async def test_a_setup_that_cannot_write_returns_502_and_keeps_the_role(
    db_session: AsyncSession,
) -> None:
    fake = FakeBitable()
    client = await resp_bootstrapped(db_session, fake)
    fake.fail_next("batch_create", 1254302)  # 开了高级权限，应用自己反而写不进去了

    with pytest.raises(AppException) as caught:
        await resp_access.setup_resp_access(
            db_session, client, operator=Operator.system()
        )

    assert caught.value.status_code == 502
    assert "1254302" in caught.value.message
    assert "添加文档应用" in caught.value.message  # 告诉安环科怎么修
    settings = await load_settings(db_session)
    role = fake.role(settings.resp_base_app_token, RESP_SIGNER_ROLE_NAME)
    assert role is not None
    # 角色已建、id 已落库（修好后重跑接着做）
    assert settings.resp_signer_role_id == role["role_id"]


# ── 逐条授权 ──


async def test_a_new_signature_gets_granted(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
) -> None:
    fake = FakeBitable()
    client, settings = await scheme_ready(db_session, fake)
    signature = await make_signature(db_session)
    app_token, role_id = settings.resp_base_app_token, settings.resp_signer_role_id
    start = len(fake.requests)

    outcome = await resp_access.ensure_resp_signer_grant(
        shared_session_factory, client, settings, signature.id
    )

    assert outcome == resp_access.GRANTED
    # 已在角色里吗（查成员）→ 没有：协作者（可阅读）→「责任书签字人」角色成员
    assert [shape(request) for request in fake.requests[start:]] == [
        ("GET", "/open-apis/bitable/v1/apps/*/roles/*/members"),
        ("POST", "/open-apis/drive/v1/permissions/*/members"),
        ("POST", "/open-apis/bitable/v1/apps/*/roles/*/members"),
    ]
    assert fake.collaborators(app_token) == {"u_emp": "view"}
    assert fake.role_members(app_token, role_id) == ["u_emp"]
    row = await signature_row(db_session, signature.id)
    assert (row.attempts, row.error) == (0, None)

    # 已授权的下一轮只查一次角色成员名单就跳过
    again = await resp_access.ensure_resp_signer_grant(
        shared_session_factory, client, settings, signature.id
    )
    assert again == resp_access.SKIPPED
    assert [shape(request) for request in fake.requests[start + 3 :]] == [
        ("GET", "/open-apis/bitable/v1/apps/*/roles/*/members")
    ]


async def test_the_same_person_is_granted_once_across_signatures(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
) -> None:
    """授权是按人进角色（记录规则按「应签人」动态圈行）：同一人的第二条记录直接跳过。"""
    fake = FakeBitable()
    client, settings = await scheme_ready(db_session, fake)
    first = await make_signature(db_session, user_id="u_emp")
    second = await make_signature(db_session, user_id="u_emp")
    start = len(fake.requests)

    assert (
        await resp_access.ensure_resp_signer_grant(
            shared_session_factory, client, settings, first.id
        )
        == resp_access.GRANTED
    )
    assert (
        await resp_access.ensure_resp_signer_grant(
            shared_session_factory, client, settings, second.id
        )
        == resp_access.SKIPPED
    )
    assert len(fake.requests) == start + 4  # 第二条只查一次角色成员名单就跳过


async def test_a_failing_grant_counts_attempts_and_exhausts(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
) -> None:
    fake = FakeBitable()
    client, settings = await scheme_ready(db_session, fake)
    signature = await make_signature(db_session)
    fake.fail_next("add_role_member", 1254048, times=5)  # 飞书一直说成员不存在

    for attempt in range(1, ACCESS_MAX_ATTEMPTS + 1):
        outcome = await resp_access.ensure_resp_signer_grant(
            shared_session_factory, client, settings, signature.id
        )

        assert outcome == (
            resp_access.FAILED if attempt < ACCESS_MAX_ATTEMPTS else resp_access.EXHAUSTED
        )
        row = await signature_row(db_session, signature.id)
        assert row.attempts == attempt
        assert "1254048" in (row.error or "")

    # 用尽了就不再打飞书、不再计次
    start = len(fake.requests)
    assert (
        await resp_access.ensure_resp_signer_grant(
            shared_session_factory, client, settings, signature.id
        )
        == resp_access.EXHAUSTED
    )
    assert len(fake.requests) == start


async def test_a_transport_failure_is_a_breaker_without_burning_an_attempt(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
) -> None:
    fake = FakeBitable()
    client, settings = await scheme_ready(db_session, fake)
    signature = await make_signature(db_session)
    fake.fail_transport("add_role_member", times=3)  # 客户端试满三次后放弃

    outcome = await resp_access.ensure_resp_signer_grant(
        shared_session_factory, client, settings, signature.id
    )

    assert outcome == resp_access.BREAKER
    row = await signature_row(db_session, signature.id)
    # 传输类失败不算尝试次数，但出错信息留在记录上
    assert row.attempts == 0
    assert "网络异常" in (row.error or "")

    # 网络恢复后接着授权
    assert (
        await resp_access.ensure_resp_signer_grant(
            shared_session_factory, client, settings, signature.id
        )
        == resp_access.GRANTED
    )


async def test_skips_records_that_do_not_need_a_grant(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
) -> None:
    fake = FakeBitable()
    client, settings = await scheme_ready(db_session, fake)
    start = len(fake.requests)
    not_built = await make_signature(db_session, status=RESP_STATUS_ROW_PENDING)
    no_account = await make_signature(db_session, user_id="")
    unknown = uuid.uuid4()

    assert (
        await resp_access.ensure_resp_signer_grant(
            shared_session_factory, client, settings, not_built.id
        )
        == resp_access.SKIPPED
    )
    assert (
        await resp_access.ensure_resp_signer_grant(
            shared_session_factory, client, settings, no_account.id
        )
        == resp_access.SKIPPED
    )
    assert (
        await resp_access.ensure_resp_signer_grant(
            shared_session_factory, client, settings, unknown
        )
        == resp_access.SKIPPED
    )
    # 没做权限初始化（角色 id 空）：整条路径跳过
    await upsert_raw_settings(db_session, {KEY_RESP_SIGNER_ROLE_ID: ""})
    blank_settings = await load_settings(db_session)
    pending = await make_signature(db_session)
    assert (
        await resp_access.ensure_resp_signer_grant(
            shared_session_factory, client, blank_settings, pending.id
        )
        == resp_access.SKIPPED
    )
    assert len(fake.requests) == start
