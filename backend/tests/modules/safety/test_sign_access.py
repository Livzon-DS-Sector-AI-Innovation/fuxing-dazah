"""「签字人」角色与授权（M4，04 卡）：初始化幂等与修复、逐点授权与失败记账。

飞书用内存假件（FakeBitable）站在 HTTP 边界上模拟；v2 角色接口与 v1 存储同构。
"""

from __future__ import annotations

from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.safety import repository
from app.modules.safety.constants import (
    ACCESS_MAX_ATTEMPTS,
    Issue,
    make_issue,
    sign_issue_field,
)
from app.modules.safety.feishu.bitable_client import BitableClient
from app.modules.safety.feishu.client import FeishuError
from app.modules.safety.models import SignRecord, TrainingArchive
from app.modules.safety.service import base_access
from app.modules.safety.service.base_access import (
    BREAKER,
    EXHAUSTED,
    GRANTED,
    SKIPPED,
    ensure_signer_grant,
    setup_access,
)
from app.modules.safety.service.change_log import Operator
from app.modules.safety.service.config import load_settings
from app.modules.safety.service.transit_sync import SessionFactory
from tests.modules.safety.conftest import make_test_user
from tests.modules.safety.fake_bitable import FakeBitable
from tests.modules.safety.test_base_access import bootstrapped

OPERATOR = Operator.from_user(make_test_user())

ISSUE_FLAG = make_issue(Issue.SIGN_ACCESS_NOT_GRANTED, sign_issue_field("company", "educatee"))


class _ClientStub:  # 结构上兼容 BitableClient（只换一个方法），测试里按 Any 传入
    """包住真客户端：只换掉「加角色成员」的行为，其余方法透传。"""

    def __init__(self, inner: BitableClient, behavior: str) -> None:
        self._inner = inner
        self._behavior = behavior

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    async def add_role_member(self, *args: Any, **kwargs: Any) -> None:
        if self._behavior == "rejected":
            raise FeishuError("给自定义角色加成员", 1254111, "role member limit reached")
        raise FeishuError("给自定义角色加成员", None, "connection reset")


async def sign_record_row(
    db: AsyncSession, archive: TrainingArchive, *, account: str | None, role: str = "educatee"
) -> SignRecord:
    record = SignRecord(
        archive_id=archive.id,
        level_code="company",
        sign_role=role,
        signee_name=archive.name,
        signee_feishu_user_id=account,
    )
    db.add(record)
    await db.flush()
    return record





async def test_setup_creates_the_signer_role_with_field_permissions(
    db_session: AsyncSession,
) -> None:
    fake = FakeBitable()
    client = await bootstrapped(db_session, fake)

    result = await setup_access(db_session, client, operator=OPERATOR)

    settings = await load_settings(db_session)
    app_token = settings.bitable_app_token
    person_table = settings.bitable_table_ids["person"]
    role = fake.role(app_token, "签字人")
    assert role is not None
    assert result.signer_role_id == role["role_id"]
    assert result.signer_role_created is True
    assert result.signer_role_updated is False
    table_role = role["table_roles"][0]
    assert table_role["table_id"] == person_table
    assert table_role["table_perm"] == 2
    # M6 一人一行：行上没有「应签人」字段，记录规则放不了——签字人可见全部行
    assert "rec_rule" not in table_role
    # 字段级权限：七个签字字段＋批准上岗日期可编辑（3），其余显式可阅读（1）
    for name in ("档案编号", "姓名", "部门", "岗位", "入职日期", "当前级次", "总状态", "待办提示", "员工"):
        assert table_role["field_perm"][name] == 1
    for name in (
        "公司级受教育人签字", "公司级教育人签字",
        "部门级受教育人签字", "部门级教育人签字",
        "班组级受教育人签字", "班组级教育人签字",
        "上岗证签字", "批准上岗日期",
    ):
        assert table_role["field_perm"][name] == 3
    assert table_role["allow_add_record"] is False
    assert table_role["allow_delete_record"] is False
    assert (settings.signer_role_id, settings.signer_access_enabled) == (
        role["role_id"],
        True,
    )
    assert settings.access_setup_error == ""


async def test_a_second_setup_leaves_a_correct_signer_role_alone(
    db_session: AsyncSession,
) -> None:
    fake = FakeBitable()
    client = await bootstrapped(db_session, fake)
    await setup_access(db_session, client, operator=OPERATOR)
    writes_after_first = fake.counters.get("create_role", 0) + fake.counters.get(
        "update_role", 0
    )

    result = await setup_access(db_session, client, operator=OPERATOR)

    assert result.signer_role_created is False
    assert result.signer_role_updated is False
    writes_after_second = fake.counters.get("create_role", 0) + fake.counters.get(
        "update_role", 0
    )
    assert writes_after_second == writes_after_first


async def test_a_drifted_signer_role_is_repaired(db_session: AsyncSession) -> None:
    """有人在飞书界面上把角色的「允许新增记录」打开过：初始化把它改回去。"""
    fake = FakeBitable()
    client = await bootstrapped(db_session, fake)
    await setup_access(db_session, client, operator=OPERATOR)
    settings = await load_settings(db_session)
    role = fake.role(settings.bitable_app_token, "签字人")
    assert role is not None
    role["table_roles"][0]["allow_add_record"] = True
    role["table_roles"][0]["field_perm"]["档案编号"] = 3  # 连档案编号都可编辑了

    result = await setup_access(db_session, client, operator=OPERATOR)

    assert result.signer_role_updated is True
    settings = await load_settings(db_session)
    role = fake.role(settings.bitable_app_token, "签字人")
    assert role is not None
    assert role["table_roles"][0]["allow_add_record"] is False
    assert role["table_roles"][0]["field_perm"]["档案编号"] == 1


async def test_signer_grant_adds_collaborator_and_role_member(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
) -> None:
    fake = FakeBitable()
    client = await bootstrapped(db_session, fake)
    await setup_access(db_session, client, operator=OPERATOR)
    settings = await load_settings(db_session)
    archive = await archive_factory(tag="signacc", suffix="ok", name="张三", extra={"feishu_user_id": "u_emp"})
    async with shared_session_factory() as db:
        record = await sign_record_row(db, archive, account="u_emp")
        record_id = record.id
        await db.commit()

    outcome = await ensure_signer_grant(
        shared_session_factory, client, settings, record_id
    )

    assert outcome == GRANTED
    async with shared_session_factory() as db:
        stored = await repository.get_sign_record_by_id(db, record_id)
        assert stored is not None
        assert stored.granted_at is not None
        assert stored.attempts == 0
        assert stored.error is None
    assert "u_emp" in fake.role_members(
        settings.bitable_app_token, settings.signer_role_id
    )
    assert fake.collaborators(settings.bitable_app_token).get("u_emp") is not None


async def test_signer_grant_exhausts_and_flags_the_archive(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
) -> None:
    fake = FakeBitable()
    client = await bootstrapped(db_session, fake)
    await setup_access(db_session, client, operator=OPERATOR)
    settings = await load_settings(db_session)
    archive = await archive_factory(tag="signacc", suffix="bad", name="张三", extra={"feishu_user_id": "u_bad"})
    rejecting: Any = _ClientStub(client, "rejected")
    async with shared_session_factory() as db:
        record = await sign_record_row(db, archive, account="u_bad")
        record_id = record.id
        await db.commit()

    outcomes = [
        await ensure_signer_grant(shared_session_factory, rejecting, settings, record_id)
        for _ in range(ACCESS_MAX_ATTEMPTS + 1)
    ]

    # 第 5 次（attempts 达上限）即标用尽；用尽后再调仍是 exhausted，不重复计次
    assert outcomes[: ACCESS_MAX_ATTEMPTS - 1] == [base_access.FAILED] * (ACCESS_MAX_ATTEMPTS - 1)
    assert outcomes[ACCESS_MAX_ATTEMPTS - 1] == EXHAUSTED
    async with shared_session_factory() as db:
        stored = await repository.get_sign_record_by_id(db, record_id)
        assert stored is not None
        assert stored.attempts == ACCESS_MAX_ATTEMPTS
        assert stored.error is not None
        refreshed = await repository.get_archive(db, archive.id)
        assert refreshed is not None
        assert ISSUE_FLAG in (refreshed.issues or [])


async def test_signer_grant_skips_without_account_or_scheme(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
) -> None:
    fake = FakeBitable()
    client = await bootstrapped(db_session, fake)
    settings = await load_settings(db_session)  # 没做过权限初始化
    archive = await archive_factory(tag="signacc", suffix="skip", name="张三", extra={"feishu_user_id": "u_emp"})
    async with shared_session_factory() as db:
        no_scheme = await sign_record_row(db, archive, account="u_emp")
        no_account = await sign_record_row(db, archive, account=None, role="educator")
        await db.commit()

    assert (
        await ensure_signer_grant(shared_session_factory, client, settings, no_scheme.id)
        == SKIPPED
    )
    assert (
        await ensure_signer_grant(
            shared_session_factory, client, settings, no_account.id
        )
        == SKIPPED
    )
    # 授权与加协作者都没发生
    assert fake.collaborators(settings.bitable_app_token) == {}


async def test_transport_failure_does_not_burn_an_attempt(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
) -> None:
    fake = FakeBitable()
    client = await bootstrapped(db_session, fake)
    await setup_access(db_session, client, operator=OPERATOR)
    settings = await load_settings(db_session)
    broken: Any = _ClientStub(client, "transport")
    archive = await archive_factory(tag="signacc", suffix="net", name="张三", extra={"feishu_user_id": "u_net"})
    async with shared_session_factory() as db:
        record = await sign_record_row(db, archive, account="u_net")
        record_id = record.id
        await db.commit()

    outcome = await ensure_signer_grant(shared_session_factory, broken, settings, record_id)

    assert outcome == BREAKER
    async with shared_session_factory() as db:
        stored = await repository.get_sign_record_by_id(db, record_id)
        assert stored is not None
        assert stored.attempts == 0  # 传输类失败不计次
        assert stored.error is not None
        assert stored.granted_at is None


async def test_grant_recovery_clears_the_flag(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
) -> None:
    """先用尽标了异常，修好后（换回真客户端）下一次授权成功并摘掉标记。"""
    fake = FakeBitable()
    client = await bootstrapped(db_session, fake)
    await setup_access(db_session, client, operator=OPERATOR)
    settings = await load_settings(db_session)
    rejecting: Any = _ClientStub(client, "rejected")
    archive = await archive_factory(tag="signacc", suffix="late", name="张三", extra={"feishu_user_id": "u_late"})
    async with shared_session_factory() as db:
        record = await sign_record_row(db, archive, account="u_late")
        record_id = record.id
        await db.commit()
    for _ in range(ACCESS_MAX_ATTEMPTS):
        await ensure_signer_grant(shared_session_factory, rejecting, settings, record_id)
    async with shared_session_factory() as db:
        refreshed = await repository.get_archive(db, archive.id)
        assert refreshed is not None
        assert ISSUE_FLAG in (refreshed.issues or [])

    # 人工重试（待补正卡处理 / 更正接口）：把计数清零再授
    async with shared_session_factory() as db:
        stale = await repository.get_sign_record_by_id(db, record_id)
        assert stale is not None
        stale.attempts = 0
        await db.commit()

    outcome = await ensure_signer_grant(shared_session_factory, client, settings, record_id)

    assert outcome == GRANTED
    async with shared_session_factory() as db:
        refreshed = await repository.get_archive(db, archive.id)
        assert refreshed is not None
        assert ISSUE_FLAG not in (refreshed.issues or [])
        stored = await repository.get_sign_record_by_id(db, record_id)
        assert stored is not None
        assert stored.attempts == 0 and stored.error is None
