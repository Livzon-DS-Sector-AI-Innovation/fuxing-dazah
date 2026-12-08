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


async def test_batch_update_records_sends_record_id_with_fields_and_clears_text() -> None:
    fake = FakeBitable()
    client, app_token, table_id = await make_table(fake)
    record_id = (
        await client.batch_create_records(
            app_token, table_id, [{"档案编号": "A1", "姓名": "张三", "岗位": "萃取操作工"}]
        )
    )[0]["record_id"]

    updated = await client.batch_update_records(
        app_token, table_id, [{"record_id": record_id, "fields": {"姓名": "李四", "岗位": ""}}]
    )

    request = fake.requests[-1]
    assert request.method == "POST"
    assert request.url.path.endswith(f"/tables/{table_id}/records/batch_update")
    assert body_of(request) == {
        "records": [{"record_id": record_id, "fields": {"姓名": "李四", "岗位": ""}}]
    }
    assert [record["record_id"] for record in updated] == [record_id]
    # 改了的字段更新、空字符串清空、没带的字段不动
    assert fake.tables[table_id]["records"][record_id] == {"档案编号": "A1", "姓名": "李四"}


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


# ── 高级权限（请求形状照 2026-12-07 真机验证） ──


async def test_advanced_permission_calls_follow_the_verified_shapes() -> None:
    fake = FakeBitable()
    client, app_token, table_id = await make_table(fake)
    other = await client.create_table(app_token, "进度级次表", primary_field="档案编号")

    assert (await client.get_app(app_token))["is_advanced"] is False
    await client.set_advanced_permissions(app_token, True)
    assert (await client.get_app(app_token))["is_advanced"] is True
    default_role = fake.role(app_token, "普通用户")
    assert default_role is not None  # 开启高级权限时飞书自动建的

    # 把「普通用户」收成所有数据表无权限（包括 Base 自带的「数据表」和后建的级次表）
    tables = await client.list_tables(app_token)
    assert {table["table_id"] for table in tables} >= {table_id, other}
    await client.update_role(
        app_token,
        default_role["role_id"],
        role_name="普通用户",
        table_roles=[{"table_id": table["table_id"], "table_perm": 0} for table in tables],
    )
    request = fake.requests[-1]
    assert (request.method, request.url.path) == (
        "PUT",
        f"/open-apis/bitable/v1/apps/{app_token}/roles/{default_role['role_id']}",
    )
    locked = body_of(request)
    assert locked["role_name"] == "普通用户"
    assert {entry["table_id"]: entry["table_perm"] for entry in locked["table_roles"]} == {
        table["table_id"]: 0 for table in tables
    }

    # 建角色「员工」：对进度总表只读，且只读「员工」字段包含访问者本人的记录
    condition = {"field_name": "员工", "operator": "contains", "value": None}
    role_id = await client.create_role(
        app_token,
        role_name="员工",
        table_roles=[
            {
                "table_id": table_id,
                "table_perm": 1,
                "rec_rule": {"conditions": [condition], "conjunction": "and"},
            }
        ],
    )
    request = fake.requests[-1]
    assert (request.method, request.url.path) == (
        "POST",
        f"/open-apis/bitable/v1/apps/{app_token}/roles",
    )
    assert body_of(request) == {
        "role_name": "员工",
        "table_roles": [
            {
                "table_id": table_id,
                "table_perm": 1,
                "rec_rule": {"conditions": [condition], "conjunction": "and"},
            }
        ],
    }
    employee_role = fake.role(app_token, "员工")
    assert employee_role is not None
    assert role_id == employee_role["role_id"]  # 取 data.role.role_id
    assert [role["role_name"] for role in await client.list_roles(app_token)] == [
        "普通用户",
        "员工",
    ]

    # 角色成员按 user_id 增删
    await client.add_role_member(app_token, role_id, "u_emp")
    request = fake.requests[-1]
    assert (request.method, request.url.params["member_id_type"]) == ("POST", "user_id")
    assert request.url.path == f"/open-apis/bitable/v1/apps/{app_token}/roles/{role_id}/members"
    assert body_of(request) == {"member_id": "u_emp"}
    await client.remove_role_member(app_token, role_id, "u_emp")
    request = fake.requests[-1]
    assert request.method == "DELETE"
    assert request.url.path == (
        f"/open-apis/bitable/v1/apps/{app_token}/roles/{role_id}/members/u_emp"
    )
    assert request.url.params["member_id_type"] == "user_id"

    # 加协作者（可阅读）：不在 bitable 路径下
    await client.add_view_collaborator(app_token, "u_emp")
    request = fake.requests[-1]
    assert (request.method, request.url.params["type"]) == ("POST", "bitable")
    assert request.url.path == f"/open-apis/drive/v1/permissions/{app_token}/members"
    assert body_of(request) == {
        "member_type": "userid",
        "member_id": "u_emp",
        "perm": "view",
        "type": "user",
    }

    # 列协作者：单页，只带 type
    members = await client.list_collaborators(app_token)
    request = fake.requests[-1]
    assert (request.method, dict(request.url.params)) == ("GET", {"type": "bitable"})
    assert [(m["member_type"], m["member_id"], m["perm"]) for m in members] == [
        ("userid", "u_emp", "view")
    ]

    # 列角色：官方 page_size 上限 30，传大了报参数错误
    role_lists = [r for r in fake.requests if r.method == "GET" and r.url.path.endswith("/roles")]
    assert [r.url.params["page_size"] for r in role_lists] == ["30"]


async def test_list_roles_turns_the_page_at_feishu_s_cap_of_thirty() -> None:
    fake = FakeBitable()
    client = await make_client(fake)
    app_token = await client.create_base("x")
    await client.set_advanced_permissions(app_token, True)  # 自动建出「普通用户」
    for index in range(30):
        await client.create_role(app_token, role_name=f"r{index}", table_roles=[])

    roles = await client.list_roles(app_token)

    assert len(roles) == 31  # 30 一页装不下，翻了一页
    assert fake.calls("list_roles") == 2


async def test_delete_record_and_person_field_written_by_user_id() -> None:
    fake = FakeBitable()
    client, app_token, table_id = await make_table(fake)
    record_id = (
        await client.batch_create_records(app_token, table_id, [{"档案编号": "A1"}])
    )[0]["record_id"]

    await client.batch_update_records(
        app_token,
        table_id,
        [{"record_id": record_id, "fields": {"应签人": [{"id": "u_emp"}]}}],
        user_id_type="user_id",
    )
    assert fake.requests[-1].url.params["user_id_type"] == "user_id"

    await client.delete_record(app_token, table_id, record_id)

    request = fake.requests[-1]
    assert request.method == "DELETE"
    assert request.url.path == (
        f"/open-apis/bitable/v1/apps/{app_token}/tables/{table_id}/records/{record_id}"
    )
    assert record_id not in fake.tables[table_id]["records"]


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
