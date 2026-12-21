"""责任书 Base bootstrap（service/resp_bootstrap.py）：建 Base／签字表／字段并回写只读设置键。

幂等：第二次调用不再创建任何 Base／表／字段，也不产生变更记录。
FakeBitable 新扩的媒体上传路由与附件字段值形态也在这份文件里一并验证。
"""

from __future__ import annotations

from typing import Any

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppException
from app.modules.safety.constants import (
    RESP_BASE_NAME,
    RESP_FIELD_ATTACHMENT,
    RESP_FIELD_RESP_NO,
    RESP_FIELD_SIGNATURE,
    RESP_TABLE_NAME,
)
from app.modules.safety.feishu.bitable_client import BitableClient
from app.modules.safety.feishu.client import FeishuClient, FeishuError
from app.modules.safety.models import ArchiveChangeLog
from app.modules.safety.repository import upsert_raw_settings
from app.modules.safety.service import resp_bootstrap
from app.modules.safety.service.change_log import (
    ENTITY_MODULE_SETTING,
    OPERATOR_SYSTEM,
    Operator,
)
from app.modules.safety.service.config import (
    KEY_RESP_BASE_APP_TOKEN,
    KEY_RESP_TABLE_ID,
    load_settings,
)
from app.modules.safety.service.resp_bootstrap import RespBootstrapResult
from tests.modules.safety.conftest import log_window
from tests.modules.safety.fake_bitable import FakeBitable

RESP_KEYS = {KEY_RESP_BASE_APP_TOKEN, KEY_RESP_TABLE_ID}


def make_client(fake: FakeBitable) -> BitableClient:
    feishu = FeishuClient(
        app_id="cli_test",
        app_secret="s",
        http=httpx.AsyncClient(transport=fake.transport()),
    )
    return BitableClient(feishu)


async def run_bootstrap(db: AsyncSession, fake: FakeBitable) -> RespBootstrapResult:
    return await resp_bootstrap.bootstrap(
        db, operator=Operator.system(), client=make_client(fake)
    )


async def setting_logs(db: AsyncSession) -> list[ArchiveChangeLog]:
    stmt = select(ArchiveChangeLog).where(
        ArchiveChangeLog.entity == ENTITY_MODULE_SETTING,
        ArchiveChangeLog.changed_at >= log_window.since,
    )
    rows = (await db.execute(stmt)).scalars().all()
    return sorted(rows, key=lambda row: (row.changed_at, row.entity_id))


def field_shape(fake: FakeBitable, table_id: str) -> list[tuple[Any, ...]]:
    return [
        (item["field_name"], item["type"], item["ui_type"], item["property"])
        for item in fake.tables[table_id]["fields"]
    ]


#: 责任书签字表首次共建的字段形状（按建表顺序：主字段在前，字段清单照设计文档 §4）
EXPECTED_FIELD_SHAPE = [
    ("责任书编号", 1, None, None),
    ("应签人", 11, None, None),
    ("姓名", 1, None, None),
    ("部门", 1, None, None),
    ("年度", 1, None, None),
    ("模板版本", 1, None, None),
    ("责任书文件", 17, None, None),
    ("签字", 17, "Signature", None),
    ("签署责任书", 17, None, None),
    ("最后更新时间", 1002, "ModifiedTime", {"date_formatter": "yyyy-MM-dd HH:mm"}),
    ("修改人", 1004, "ModifiedUser", None),
]


# ── 首次 ──


async def test_creates_base_and_table_then_writes_ids_back(db_session: AsyncSession) -> None:
    fake = FakeBitable()

    result = await run_bootstrap(db_session, fake)

    assert result.created_base is True
    assert result.created_table is True
    assert result.created_fields == [
        "应签人", "姓名", "部门", "年度", "模板版本",
        "责任书文件", "签字", "签署责任书", "最后更新时间", "修改人",
    ]  # 主字段「责任书编号」随表建
    assert fake.bases[result.app_token]["name"] == RESP_BASE_NAME
    assert fake.tables[result.table_id]["name"] == RESP_TABLE_NAME
    assert field_shape(fake, result.table_id) == EXPECTED_FIELD_SHAPE
    assert set(result.field_ids) == {shape[0] for shape in EXPECTED_FIELD_SHAPE}

    # 只读键走系统写路径回写并逐键留痕
    settings = await load_settings(db_session)
    assert settings.resp_base_app_token == result.app_token
    assert settings.resp_table_id == result.table_id
    logs = await setting_logs(db_session)
    assert {row.entity_id for row in logs} == RESP_KEYS
    assert all(row.operator_type == OPERATOR_SYSTEM for row in logs)
    assert all(row.reason == "责任书表初始化" for row in logs)


async def test_uses_configured_base_without_creating_one(db_session: AsyncSession) -> None:
    fake = FakeBitable()
    client = make_client(fake)
    app_token = await client.create_base("已建好的责任书库")
    await upsert_raw_settings(db_session, {KEY_RESP_BASE_APP_TOKEN: app_token})

    result = await resp_bootstrap.bootstrap(
        db_session, operator=Operator.system(), client=client
    )

    assert result.app_token == app_token
    assert result.created_base is False
    assert result.created_table is True
    assert fake.calls("create_base") == 1  # 只有测试自己建的那一次


# ── 幂等 ──


async def test_second_call_creates_nothing_and_logs_nothing(db_session: AsyncSession) -> None:
    fake = FakeBitable()
    first = await run_bootstrap(db_session, fake)
    before = dict(fake.counters)
    log_count = len(await setting_logs(db_session))

    second = await run_bootstrap(db_session, fake)

    assert second.app_token == first.app_token
    assert second.created_base is False
    assert second.created_table is False
    assert second.created_fields == []
    assert second.field_ids == first.field_ids
    assert {key: value for key, value in fake.counters.items() if key.startswith("create")} == {
        key: value for key, value in before.items() if key.startswith("create")
    }
    assert len(await setting_logs(db_session)) == log_count


async def test_missing_field_is_recreated_without_touching_settings(
    db_session: AsyncSession,
) -> None:
    fake = FakeBitable()
    first = await run_bootstrap(db_session, fake)
    fake.drop_field(first.table_id, RESP_FIELD_SIGNATURE)
    before = dict(fake.counters)
    log_count = len(await setting_logs(db_session))

    second = await run_bootstrap(db_session, fake)

    assert second.created_fields == [RESP_FIELD_SIGNATURE]
    assert second.field_ids[RESP_FIELD_SIGNATURE] == fake.field(
        first.table_id, RESP_FIELD_SIGNATURE
    )["field_id"]
    assert fake.calls("create_table") == before.get("create_table", 0)  # 不重复建表
    # 字段 id 不落设置键：补字段不产生任何设置变更记录
    assert len(await setting_logs(db_session)) == log_count


async def test_stale_table_id_reconnects_to_the_same_name_table(db_session: AsyncSession) -> None:
    fake = FakeBitable()
    first = await run_bootstrap(db_session, fake)
    await upsert_raw_settings(db_session, {KEY_RESP_TABLE_ID: "tblStale"})
    log_count = len(await setting_logs(db_session))

    second = await run_bootstrap(db_session, fake)

    assert second.created_table is False  # 不重复建表，按业务名接回
    assert second.table_id == first.table_id
    logs = (await setting_logs(db_session))[log_count:]
    assert [(row.entity_id, row.old_value, row.new_value) for row in logs] == [
        (KEY_RESP_TABLE_ID, "tblStale", first.table_id)
    ]


async def test_feishu_failure_leaves_settings_untouched(db_session: AsyncSession) -> None:
    fake = FakeBitable()
    fake.fail_next("create_table", 1254045)

    with pytest.raises(FeishuError) as caught:
        await run_bootstrap(db_session, fake)

    assert caught.value.code == 1254045
    assert await setting_logs(db_session) == []
    settings = await load_settings(db_session)
    assert settings.resp_base_app_token == ""
    assert settings.resp_table_id == ""


async def test_without_credentials_is_400_without_calling(db_session: AsyncSession) -> None:
    # 用例的凭证已被 _no_real_feishu 置空：不注入 client 时直接 400，不发任何请求
    fake = FakeBitable()

    with pytest.raises(AppException) as caught:
        await resp_bootstrap.bootstrap(db_session, operator=Operator.system())

    assert caught.value.status_code == 400
    assert "SAFETY_FEISHU_APP_ID" in caught.value.message
    assert fake.requests == []


# ── FakeBitable 扩展（媒体上传路由与附件字段值形态）──


async def test_media_upload_round_trip() -> None:
    fake = FakeBitable()
    client = make_client(fake)
    pdf = b"%PDF-1.4 fake responsibility pdf bytes"

    token = await client.upload_media("basX", file_name="责任书v1.pdf", data=pdf)

    assert fake.calls("upload_media") == 1
    assert fake.medias[token] == (pdf, "责任书v1.pdf")
    # 按 file_token 原样取回
    assert await client.download_media("basX", token) == pdf


async def test_attachment_field_value_round_trips_official_shape(
    db_session: AsyncSession,
) -> None:
    fake = FakeBitable()
    client = make_client(fake)
    await run_bootstrap(db_session, fake)
    settings = await load_settings(db_session)
    app_token, table_id = settings.resp_base_app_token, settings.resp_table_id
    pdf = b"%PDF-1.4 attachment bytes"
    token = await client.upload_media(app_token, file_name="责任书v1.pdf", data=pdf)

    record_id = await client.create_record(
        app_token,
        table_id,
        {RESP_FIELD_RESP_NO: "RZS-2027-000001", RESP_FIELD_ATTACHMENT: [{"file_token": token}]},
    )

    record = await client.get_record(app_token, table_id, record_id)
    value = record["fields"][RESP_FIELD_ATTACHMENT]
    assert isinstance(value, list) and len(value) == 1  # 附件字段是列表
    entry = value[0]
    assert entry["file_token"] == token
    assert entry["name"] == "责任书v1.pdf"
    assert entry["size"] == len(pdf)
    assert entry["type"] == "application/pdf"
    assert entry["url"] == f"https://open.feishu.cn/open-apis/drive/v1/medias/{token}/download"
    # 按记录里返回的 url 原样下载（高级权限 Base 的取证口径）
    assert await client.download_media(app_token, token, record_url=entry["url"]) == pdf
