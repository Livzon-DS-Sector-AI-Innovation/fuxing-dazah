"""多维表格客户端子集：每个方法的 HTTP 形状，以及 search / 单条 GET 两种返回形状的读值兼容。"""

from __future__ import annotations

import json
from typing import Any

import httpx

from app.modules.safety.feishu.bitable_client import (
    BitableClient,
    FieldSpec,
    Person,
    read_text,
    read_users,
)
from app.modules.safety.feishu.client import FeishuClient
from tests.modules.safety.fake_bitable import FakeBitable


async def make_client(fake: FakeBitable) -> BitableClient:
    feishu = FeishuClient(
        app_id="cli_test", app_secret="s", http=httpx.AsyncClient(transport=fake.transport())
    )
    return BitableClient(feishu)


async def make_table(fake: FakeBitable) -> tuple[BitableClient, str, str]:
    """建一个 Base（里面一张带完整字段的签字表），返回 (客户端, app_token, table_id)。"""
    client = await make_client(fake)
    app_token = await client.create_base("M1_测试_可删")
    table_id = await client.create_table(app_token, "签字表", primary_field="档案编号")
    for spec in (
        FieldSpec("姓名", 1),
        FieldSpec("本级完成日", 5, field_property={"date_formatter": "yyyy-MM-dd"}),
        FieldSpec("实际学时", 2),
        FieldSpec("应签人", 11),
        FieldSpec("签字", 17, ui_type="Signature"),
        FieldSpec("修改人", 1004),
        FieldSpec("最后更新时间", 1002, field_property={"date_formatter": "yyyy-MM-dd HH:mm"}),
    ):
        await client.create_field(app_token, table_id, spec)
    return client, app_token, table_id


def body_of(request: httpx.Request) -> dict[str, Any]:
    body: dict[str, Any] = json.loads(request.content or b"{}")
    return body


def last_body(fake: FakeBitable) -> dict[str, Any]:
    return body_of(fake.requests[-1])


# ── 建表 / 建字段 ──


async def test_create_base_posts_the_name_and_returns_app_token() -> None:
    fake = FakeBitable()
    client = await make_client(fake)

    app_token = await client.create_base("M1_三级培训中转_可删")

    assert fake.bases[app_token]["name"] == "M1_三级培训中转_可删"
    request = fake.requests[-1]
    assert request.method == "POST"
    assert request.url.path == "/open-apis/bitable/v1/apps"
    assert body_of(request) == {"name": "M1_三级培训中转_可删"}


async def test_create_table_sends_only_the_primary_field() -> None:
    fake = FakeBitable()
    client = await make_client(fake)
    app_token = await client.create_base("x")

    table_id = await client.create_table(app_token, "进度总表", primary_field="档案编号")

    assert [f["field_name"] for f in fake.tables[table_id]["fields"]] == ["档案编号"]
    assert last_body(fake) == {
        "table": {
            "name": "进度总表",
            "default_view_name": "表格",
            "fields": [{"field_name": "档案编号", "type": 1}],
        }
    }


async def test_create_field_sends_ui_type_and_property_as_m0_verified() -> None:
    fake = FakeBitable()
    client, app_token, table_id = await make_table(fake)

    signature = await client.create_field(
        app_token, table_id, FieldSpec("签字2", 17, ui_type="Signature")
    )
    modified_time = await client.create_field(
        app_token,
        table_id,
        FieldSpec("最后更新时间2", 1002, field_property={"date_formatter": "yyyy-MM-dd HH:mm"}),
    )

    assert last_body(fake) == {
        "field_name": "最后更新时间2",
        "type": 1002,
        "property": {"date_formatter": "yyyy-MM-dd HH:mm"},
    }
    assert body_of(fake.requests[-2]) == {"field_name": "签字2", "type": 17, "ui_type": "Signature"}
    assert signature["field_id"] == fake.field(table_id, "签字2")["field_id"]
    assert modified_time["ui_type"] == "ModifiedTime"


async def test_field_spec_payload_only_carries_what_is_set() -> None:
    assert FieldSpec("姓名", 1).payload() == {"field_name": "姓名", "type": 1}


async def test_list_tables_and_fields_follow_pagination() -> None:
    fake = FakeBitable()
    client, app_token, table_id = await make_table(fake)
    await client.create_table(app_token, "进度级次表", primary_field="档案编号")

    tables = await client.list_tables(app_token, page_size=2)
    fields = await client.list_fields(app_token, table_id, page_size=3)

    assert [t["name"] for t in tables] == ["数据表", "签字表", "进度级次表"]
    assert [f["field_name"] for f in fields] == [
        "档案编号", "姓名", "本级完成日", "实际学时", "应签人", "签字", "修改人", "最后更新时间",
    ]
    assert fake.calls("list_tables") == 2 and fake.calls("list_fields") == 3
    list_requests = [r for r in fake.requests if r.url.path.endswith("/tables")][-2:]
    assert [r.url.params.get("page_token") for r in list_requests] == [None, "2"]


# ── 记录 ──


async def test_batch_create_records_wraps_fields_and_returns_record_ids() -> None:
    fake = FakeBitable()
    client, app_token, table_id = await make_table(fake)

    created = await client.batch_create_records(
        app_token, table_id, [{"档案编号": "2026-M1T-1"}, {"档案编号": "2026-M1T-2"}]
    )

    assert last_body(fake) == {
        "records": [{"fields": {"档案编号": "2026-M1T-1"}}, {"fields": {"档案编号": "2026-M1T-2"}}]
    }
    assert len(created) == 2
    assert all(record["record_id"] in fake.tables[table_id]["records"] for record in created)
    assert list(fake.tables[table_id]["records"].values()) == [
        {"档案编号": "2026-M1T-1"},
        {"档案编号": "2026-M1T-2"},
    ]


async def test_get_record_passes_user_id_type_in_query() -> None:
    fake = FakeBitable()
    client, app_token, table_id = await make_table(fake)
    record_id = (
        await client.batch_create_records(app_token, table_id, [{"档案编号": "A1", "姓名": "张三"}])
    )[0]["record_id"]

    record = await client.get_record(app_token, table_id, record_id)

    request = fake.requests[-1]
    assert request.method == "GET"
    assert request.url.path == f"/open-apis/bitable/v1/apps/{app_token}/tables/{table_id}/records/{record_id}"
    assert request.url.params["user_id_type"] == "user_id"
    assert record["record_id"] == record_id
    assert record["fields"]["姓名"] == "张三"  # 单条 GET：纯字符串


async def test_search_records_puts_page_size_in_query_params_not_body() -> None:
    fake = FakeBitable()
    client, app_token, table_id = await make_table(fake)
    for no in ("A1", "A2", "A3"):
        await client.batch_create_records(app_token, table_id, [{"档案编号": no}])

    page = await client.search_records(app_token, table_id, page_size=2)

    request = fake.requests[-1]
    assert request.method == "POST"
    assert request.url.path.endswith("/records/search")
    assert request.url.params["page_size"] == "2"
    assert request.url.params["user_id_type"] == "user_id"
    assert body_of(request) == {}  # page_size 不在请求体里
    assert page["has_more"] is True
    assert page["page_token"] == "2"
    assert len(page["items"]) == 2


async def test_search_records_sends_filter_in_body_and_reads_rich_text() -> None:
    fake = FakeBitable()
    client, app_token, table_id = await make_table(fake)
    await client.batch_create_records(
        app_token, table_id, [{"档案编号": "A1", "姓名": "张三"}, {"档案编号": "B1", "姓名": "李四"}]
    )
    condition = {"field_name": "档案编号", "operator": "is", "value": ["A1"]}

    page = await client.search_records(
        app_token, table_id, filter_info={"conjunction": "and", "conditions": [condition]}
    )

    assert body_of(fake.requests[-1]) == {"filter": {"conjunction": "and", "conditions": [condition]}}
    assert len(page["items"]) == 1
    fields = page["items"][0]["fields"]
    assert fields["姓名"] == [{"text": "张三", "type": "text"}]  # search：富文本数组
    assert read_text(fields["姓名"]) == "张三"


# ── 读值：两种形状 ──


def test_read_text_accepts_rich_text_array_and_plain_string() -> None:
    assert read_text([{"text": "M0测试甲", "type": "text"}]) == "M0测试甲"
    assert read_text([{"text": "前", "type": "text"}, {"text": "后", "type": "text"}]) == "前后"
    assert read_text("M0测试甲") == "M0测试甲"
    assert read_text("") is None
    assert read_text(None) is None


def test_read_users_accepts_array_and_single_object() -> None:
    array_form = [{"id": "xukangfu", "name": "徐康福", "en_name": "", "email": ""}]
    single_form = {"id": "xukangfu", "name": "徐康福"}
    assert read_users(array_form) == read_users(single_form) == [Person("xukangfu", "徐康福")]
    assert read_users(None) == []
