"""中转表 bootstrap：新建 Base（可选）→ 建人员档案表、字段逐个加 → table_id／field_id 写回配置并留痕。

M6 三表合一：只建一张「人员档案表」（一人一行）。
幂等：第二次调用不再创建任何表或字段，也不产生变更记录。
凭证缺失或未配置 Base 时给清晰提示，不外呼。
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any
from unittest.mock import patch

import httpx
import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppException
from app.modules.safety.feishu import bitable_client
from app.modules.safety.feishu.bitable_client import BitableClient
from app.modules.safety.feishu.client import FeishuClient, FeishuError
from app.modules.safety.models import ArchiveChangeLog
from app.modules.safety.schemas import BootstrapIn, BootstrapResultOut, SafetySettingsIn
from app.modules.safety.service import bitable_bootstrap, settings_admin
from app.modules.safety.service.bitable_bootstrap import bootstrap
from app.modules.safety.service.change_log import (
    ENTITY_MODULE_SETTING,
    OPERATOR_SYSTEM,
    Operator,
)
from app.modules.safety.service.config import (
    BITABLE_FIELD_ID_KEYS,
    BITABLE_TABLE_KEYS,
    KEY_BITABLE_APP_TOKEN,
    load_settings,
)
from tests.modules.safety.conftest import log_window
from tests.modules.safety.fake_bitable import FakeBitable

URL = "/api/v1/safety/bitable/bootstrap"
ALL_KEYS = {
    KEY_BITABLE_APP_TOKEN,
    *BITABLE_TABLE_KEYS.values(),
    *BITABLE_FIELD_ID_KEYS.values(),
}


def mock_client(fake: FakeBitable) -> BitableClient:
    feishu = FeishuClient(
        app_id="cli_test", app_secret="s", http=httpx.AsyncClient(transport=fake.transport())
    )
    return BitableClient(feishu)


def patched_client(fake: FakeBitable) -> Any:
    return patch.object(bitable_bootstrap, "open_bitable", return_value=mock_client(fake))


def credentials(app_id: str) -> Any:
    return type("Settings", (), {"SAFETY_FEISHU_APP_ID": app_id, "SAFETY_FEISHU_APP_SECRET": "s"})()


async def setting_logs(db: AsyncSession) -> list[ArchiveChangeLog]:
    stmt = select(ArchiveChangeLog).where(
        ArchiveChangeLog.entity == ENTITY_MODULE_SETTING,
        ArchiveChangeLog.changed_at >= log_window.since,
    )
    rows = (await db.execute(stmt)).scalars().all()
    return sorted(rows, key=lambda row: (row.changed_at, row.entity_id))


def field_shape(fake: FakeBitable, table_id: str) -> list[tuple[Any, ...]]:
    return [
        (f["field_name"], f["type"], f["ui_type"], f["property"])
        for f in fake.tables[table_id]["fields"]
    ]


async def run_first_time(db: AsyncSession, fake: FakeBitable) -> BootstrapResultOut:
    return await bootstrap(
        db,
        payload=BootstrapIn(create_base=True),
        operator=Operator.system(),
        client=mock_client(fake),
    )


#: 人员档案表首次共建的字段数（不含随表创建的主字段「档案编号」；L3 起含三个「线上培训」列）
FIRST_RUN_FIELDS = 39


def identity(result: BootstrapResultOut) -> list[tuple[str, str, str, dict[str, str]]]:
    return [(t.key, t.name, t.table_id, t.field_ids) for t in result.tables]


#: 人员档案表全字段（按建表顺序，不含主字段）
PERSON_FIELDS_AFTER_PRIMARY = (
    "姓名", "部门", "岗位", "入职日期", "当前级次", "总状态", "待办提示", "员工",
    "公司级培训日", "部门级培训日", "班组级培训日",
    "公司级状态", "部门级状态", "班组级状态",
    "公司级学时", "部门级学时", "班组级学时",
    "公司级考核", "部门级考核", "班组级考核",
    "公司级培训师", "部门级培训师", "班组级培训师",
    "公司级完成日", "部门级完成日", "班组级完成日",
    "公司级线上培训", "部门级线上培训", "班组级线上培训",
    "公司级受教育人签字", "公司级教育人签字",
    "部门级受教育人签字", "部门级教育人签字",
    "班组级受教育人签字", "班组级教育人签字",
    "上岗证签字", "批准上岗日期",
    "修改人", "最后更新时间",
)


# ── 首次 ──


async def test_creates_base_and_person_table_then_writes_ids_back(db_session: AsyncSession) -> None:
    fake = FakeBitable()

    result = await run_first_time(db_session, fake)

    assert result.created_base is True
    assert [t.key for t in result.tables] == ["person"]
    assert [t.name for t in result.tables] == ["人员档案表"]
    assert all(t.created_table for t in result.tables)
    assert fake.bases[result.app_token]["name"] == "M1_三级培训中转_可删"

    by_key = {t.key: t for t in result.tables}
    table_id = by_key["person"].table_id
    assert field_shape(fake, table_id) == [
        ("档案编号", 1, None, None),
        ("姓名", 1, None, None), ("部门", 1, None, None), ("岗位", 1, None, None),
        ("入职日期", 5, None, {"date_formatter": "yyyy-MM-dd"}),
        ("当前级次", 1, None, None), ("总状态", 1, None, None), ("待办提示", 1, None, None),
        ("员工", 11, None, None),
        ("公司级培训日", 1, None, None), ("部门级培训日", 1, None, None), ("班组级培训日", 1, None, None),
        ("公司级状态", 1, None, None), ("部门级状态", 1, None, None), ("班组级状态", 1, None, None),
        ("公司级学时", 2, None, None), ("部门级学时", 2, None, None), ("班组级学时", 2, None, None),
        ("公司级考核", 1, None, None), ("部门级考核", 1, None, None), ("班组级考核", 1, None, None),
        ("公司级培训师", 1, None, None), ("部门级培训师", 1, None, None), ("班组级培训师", 1, None, None),
        ("公司级完成日", 5, None, {"date_formatter": "yyyy-MM-dd"}),
        ("部门级完成日", 5, None, {"date_formatter": "yyyy-MM-dd"}),
        ("班组级完成日", 5, None, {"date_formatter": "yyyy-MM-dd"}),
        ("公司级线上培训", 1, None, None),
        ("部门级线上培训", 1, None, None),
        ("班组级线上培训", 1, None, None),
        ("公司级受教育人签字", 17, "Signature", None),
        ("公司级教育人签字", 17, "Signature", None),
        ("部门级受教育人签字", 17, "Signature", None),
        ("部门级教育人签字", 17, "Signature", None),
        ("班组级受教育人签字", 17, "Signature", None),
        ("班组级教育人签字", 17, "Signature", None),
        ("上岗证签字", 17, "Signature", None),
        ("批准上岗日期", 5, None, {"date_formatter": "yyyy-MM-dd"}),
        ("修改人", 1004, "ModifiedUser", None),
        ("最后更新时间", 1002, "ModifiedTime", {"date_formatter": "yyyy-MM-dd HH:mm"}),
    ]

    settings = await load_settings(db_session)
    assert settings.bitable_app_token == result.app_token
    assert settings.bitable_table_ids == {"person": table_id}
    person_fields = settings.bitable_field_ids["person"]
    assert person_fields["档案编号"] == fake.field(table_id, "档案编号")["field_id"]
    assert person_fields["上岗证签字"] == fake.field(table_id, "上岗证签字")["field_id"]
    assert len(person_fields) == FIRST_RUN_FIELDS + 1  # 含主字段共 35 列

    logs = await setting_logs(db_session)
    assert {row.entity_id for row in logs} == ALL_KEYS  # app_token＋表 id＋字段 id 三条
    assert all(row.operator_type == OPERATOR_SYSTEM for row in logs)
    assert all(row.reason == "中转表初始化" for row in logs)


async def test_uses_configured_base_without_creating_one(db_session: AsyncSession) -> None:
    fake = FakeBitable()
    client = mock_client(fake)
    app_token = await client.create_base("已有的库")
    await settings_admin.update_settings(
        db_session, SafetySettingsIn(bitable_app_token=app_token), operator=Operator.system()
    )

    result = await bootstrap(db_session, payload=None, operator=Operator.system(), client=client)

    assert result.app_token == app_token
    assert result.created_base is False
    assert fake.calls("create_base") == 1  # 只有测试自己建的那一次


# ── 幂等 ──


async def test_second_call_creates_nothing_and_logs_nothing(db_session: AsyncSession) -> None:
    fake = FakeBitable()
    first = await run_first_time(db_session, fake)
    before = dict(fake.counters)
    log_count = len(await setting_logs(db_session))

    second = await bootstrap(
        db_session, payload=None, operator=Operator.system(), client=mock_client(fake)
    )

    assert second.app_token == first.app_token
    assert second.created_base is False
    assert identity(second) == identity(first)
    assert all(not t.created_table and t.created_fields == [] for t in second.tables)
    assert {k: v for k, v in fake.counters.items() if k.startswith("create")} == {
        k: v for k, v in before.items() if k.startswith("create")
    }
    assert len(await setting_logs(db_session)) == log_count


async def test_missing_field_is_recreated_and_only_that_key_is_logged(
    db_session: AsyncSession,
) -> None:
    fake = FakeBitable()
    first = await run_first_time(db_session, fake)
    person = next(t for t in first.tables if t.key == "person")
    fake.drop_field(person.table_id, "公司级培训日")
    log_count = len(await setting_logs(db_session))

    second = await bootstrap(
        db_session, payload=None, operator=Operator.system(), client=mock_client(fake)
    )

    tables = {t.key: t for t in second.tables}
    assert tables["person"].created_fields == ["公司级培训日"]
    assert all(not t.created_table for t in second.tables)
    assert fake.calls("create_table") == 1  # 只有首次随 Base 建的那一张
    assert fake.calls("create_field") == FIRST_RUN_FIELDS + 1
    logs = await setting_logs(db_session)
    assert len(logs) == log_count + 1
    assert logs[-1].entity_id == BITABLE_FIELD_ID_KEYS["person"]
    assert logs[-1].operator_type == OPERATOR_SYSTEM


async def test_table_deleted_from_base_is_recreated(db_session: AsyncSession) -> None:
    fake = FakeBitable()
    first = await run_first_time(db_session, fake)
    person = next(t for t in first.tables if t.key == "person")
    fake.bases[first.app_token]["table_ids"].remove(person.table_id)  # 表被删了，配置还指着它
    log_count = len(await setting_logs(db_session))

    second = await bootstrap(
        db_session, payload=None, operator=Operator.system(), client=mock_client(fake)
    )

    rebuilt = next(t for t in second.tables if t.key == "person")
    assert rebuilt.created_table is True
    assert rebuilt.table_id != person.table_id
    assert rebuilt.created_fields == list(PERSON_FIELDS_AFTER_PRIMARY)
    logs = (await setting_logs(db_session))[log_count:]
    assert {row.entity_id for row in logs} == {BITABLE_TABLE_KEYS["person"], BITABLE_FIELD_ID_KEYS["person"]}


async def test_stale_table_id_reconnects_to_the_same_name_table(db_session: AsyncSession) -> None:
    fake = FakeBitable()
    first = await run_first_time(db_session, fake)
    person = next(t for t in first.tables if t.key == "person")
    await settings_admin.update_settings(
        db_session,
        SafetySettingsIn(bitable_person_table_id="tblStale"),
        operator=Operator.system(),
    )
    log_count = len(await setting_logs(db_session))

    second = await bootstrap(
        db_session, payload=None, operator=Operator.system(), client=mock_client(fake)
    )

    rebuilt = next(t for t in second.tables if t.key == "person")
    assert rebuilt.created_table is False  # 不重复建表，按业务名接回
    assert rebuilt.table_id == person.table_id
    assert rebuilt.created_fields == []
    logs = (await setting_logs(db_session))[log_count:]
    assert [(row.entity_id, row.old_value, row.new_value) for row in logs] == [
        (BITABLE_TABLE_KEYS["person"], "tblStale", person.table_id)
    ]


# ── 前置条件不满足：不外呼 ──


async def test_without_base_and_without_create_base_is_400_without_calling(
    db_session: AsyncSession,
) -> None:
    fake = FakeBitable()

    with pytest.raises(AppException) as caught:
        await bootstrap(
            db_session, payload=None, operator=Operator.system(), client=mock_client(fake)
        )

    assert caught.value.status_code == 400
    assert "bitable_app_token" in caught.value.message
    assert fake.requests == []


async def test_without_credentials_is_400_without_calling(db_session: AsyncSession) -> None:
    with patch.object(bitable_bootstrap, "open_bitable", side_effect=AssertionError("不应外呼")):
        with patch.object(bitable_client, "get_settings", return_value=credentials("")):
            with pytest.raises(AppException) as caught:
                bitable_client.open_bitable()

    assert caught.value.status_code == 400
    assert "SAFETY_FEISHU_APP_ID" in caught.value.message


async def test_open_bitable_returns_a_client_when_configured() -> None:
    with patch.object(bitable_client, "get_settings", return_value=credentials("cli_x")):
        client = bitable_client.open_bitable()

    assert isinstance(client, BitableClient)


async def test_feishu_failure_leaves_settings_untouched(db_session: AsyncSession) -> None:
    fake = FakeBitable()
    fake.fail_next("create_table", 1254045)

    with pytest.raises(FeishuError) as caught:
        await run_first_time(db_session, fake)

    assert caught.value.code == 1254045
    assert await setting_logs(db_session) == []


# ── 换 Base ──


async def test_create_base_again_switches_to_the_new_base(db_session: AsyncSession) -> None:
    fake = FakeBitable()
    first = await run_first_time(db_session, fake)
    log_count = len(await setting_logs(db_session))

    second = await bootstrap(
        db_session,
        payload=BootstrapIn(create_base=True, base_name="M1_第二个_可删"),
        operator=Operator.system(),
        client=mock_client(fake),
    )

    assert second.app_token != first.app_token
    assert fake.bases[second.app_token]["name"] == "M1_第二个_可删"
    settings = await load_settings(db_session)
    assert settings.bitable_app_token == second.app_token
    assert set(settings.bitable_table_ids.values()) == {t.table_id for t in second.tables}
    old_table_ids = set(fake.bases[first.app_token]["table_ids"])
    assert not ({t.table_id for t in second.tables} & old_table_ids)
    logs = await setting_logs(db_session)
    assert len(logs) == log_count + len(ALL_KEYS)  # 7 个键全部换成新 Base 的


# ── HTTP 契约 ──


async def test_endpoint_requires_config_manage(
    db_client: AsyncClient, read_only_permissions: Iterator[None]
) -> None:
    res = await db_client.post(URL, json={})

    assert res.status_code == 403


async def test_endpoint_without_base_returns_400(db_client: AsyncClient) -> None:
    fake = FakeBitable()
    with patched_client(fake):
        res = await db_client.post(URL, json={})

    assert res.status_code == 400
    assert "bitable_app_token" in res.json()["message"]
    assert fake.requests == []


async def test_endpoint_with_empty_body_bootstraps_the_configured_base(
    db_client: AsyncClient, db_session: AsyncSession
) -> None:
    fake = FakeBitable()
    client = mock_client(fake)
    app_token = await client.create_base("已有的库")
    await settings_admin.update_settings(
        db_session,
        SafetySettingsIn(bitable_app_token=app_token),
        operator=Operator.system(),
    )
    setup_logs = len(await setting_logs(db_session))

    with patched_client(fake):
        res = await db_client.post(URL)

    assert res.status_code == 200, res.text
    data = res.json()["data"]
    assert data["app_token"] == app_token
    assert data["created_base"] is False
    assert [t["name"] for t in data["tables"]] == ["人员档案表"]
    logs = (await setting_logs(db_session))[setup_logs:]
    assert {row.entity_id for row in logs} == ALL_KEYS - {KEY_BITABLE_APP_TOKEN}
    assert all(row.operator_name == "safety测试用户" for row in logs)


async def test_endpoint_rejects_unknown_fields(db_client: AsyncClient) -> None:
    res = await db_client.post(URL, json={"create_base": True, "oops": 1})

    assert res.status_code == 422
