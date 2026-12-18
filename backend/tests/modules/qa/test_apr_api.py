"""QA 年度产品审核（PQR）API 测试：配置/录入/锁定/趋势/汇总/导出。

沿用 test_deviation_api 的模式：手工覆盖 get_db / get_current_user 并
patch 权限集合，整条用例共用一个最终回滚的会话。产品短码加随机前缀，
避免与共享开发库里的既有数据冲突。
"""

from __future__ import annotations

import io
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import Any
from unittest.mock import patch
from urllib.parse import unquote
from uuid import UUID, uuid4

import openpyxl
import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.main import app as fastapi_app
from app.modules.qa.models import AprItem
from app.platform.identity.deps import get_current_user
from app.platform.identity.models import User
from tests.conftest import _test_session_factory

READ = {"qa:apr:read"}
WILDCARD_READ = {"qa:all:read"}
MANAGE = READ | {"qa:apr:manage"}
ENTER = READ | {"qa:apr:enter"}
LOCK = READ | {"qa:apr:lock"}
EXPORT = READ | {"qa:apr:export"}


async def _ensure_test_user(session: AsyncSession) -> User:
    stmt = select(User).where(User.is_deleted == False).limit(1)  # noqa: E712
    existing = (await session.execute(stmt)).scalar_one_or_none()
    if existing:
        return existing
    user = User(name="qa-apr测试用户", employee_no="QA-APR-TEST-001")
    session.add(user)
    await session.flush()
    return user


@asynccontextmanager
async def _client(
    perms: set[str] | None,
) -> AsyncGenerator[tuple[AsyncClient, AsyncSession], None]:
    """perms=None 表示匿名；否则以测试用户登录并授予给定权限码。"""
    async with _test_session_factory() as session:
        user = await _ensure_test_user(session)

        async def _override_get_db() -> Any:
            yield session

        async def _override_user() -> Any:
            return user

        async def _perms(user_id: str, db: object) -> set[str]:
            return set(perms or ())

        fastapi_app.dependency_overrides[get_db] = _override_get_db
        if perms is not None:
            fastapi_app.dependency_overrides[get_current_user] = _override_user
        try:
            with patch("app.platform.permission.deps.get_user_permissions", new=_perms):
                transport = ASGITransport(app=fastapi_app)
                async with AsyncClient(
                    transport=transport, base_url="http://test"
                ) as ac:
                    yield ac, session
        finally:
            fastapi_app.dependency_overrides.clear()
            await session.rollback()


def _code(prefix: str = "T") -> str:
    return f"{prefix}{uuid4().hex[:8].upper()}"


async def _mk_product(ac: AsyncClient, **overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "code": _code(),
        "name": "达托霉素",
        "name_en": "Daptomycin",
    }
    payload.update(overrides)
    # 产品名称唯一：追加随机后缀，避免同一用例/共享开发库内既有产品重名。
    payload["name"] = f"{payload['name']}{uuid4().hex[:6]}"
    resp = await ac.post("/api/v1/qa/apr/products", json=payload)
    assert resp.status_code == 201, resp.text
    return resp.json()["data"]


async def _mk_section(
    ac: AsyncClient, product_id: str, **overrides: Any
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "product_id": product_id,
        "name": "成品检验-USP",
        "data_kind": "inspection",
        "market": "US",
        "stage": "finished_test",
    }
    payload.update(overrides)
    resp = await ac.post("/api/v1/qa/apr/sections", json=payload)
    assert resp.status_code == 201, resp.text
    return resp.json()["data"]


async def _mk_item(
    ac: AsyncClient, section_id: str, **overrides: Any
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "section_id": section_id,
        "category": "test",
        "name_cn": "酸碱度",
        "value_type": "number",
        "spec_text": "4.0-4.6",
        "spec_min": 4.0,
        "spec_max": 4.6,
        "oot_min": 4.2,
        "oot_max": 4.5,
    }
    payload.update(overrides)
    resp = await ac.post("/api/v1/qa/apr/items", json=payload)
    assert resp.status_code == 201, resp.text
    return resp.json()["data"]


async def _mk_batch(
    ac: AsyncClient, section_id: str, **overrides: Any
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "section_id": section_id,
        "year": 2025,
        "batch_no": _code("B"),
    }
    payload.update(overrides)
    resp = await ac.post("/api/v1/qa/apr/batches", json=payload)
    assert resp.status_code == 201, resp.text
    return resp.json()["data"]


# ───────────────────────── 鉴权 ─────────────────────────


async def test_read_requires_permission() -> None:
    """匿名与无权限用户访问产品列表被拒。"""
    async with _client(None) as (ac, _):
        resp = await ac.get("/api/v1/qa/apr/products")
        assert resp.status_code in (401, 403)
    async with _client({"qa:document:create"}) as (ac, _):
        resp = await ac.get("/api/v1/qa/apr/products")
        assert resp.status_code == 403


async def test_wildcard_read_grants_list() -> None:
    """模块全域读码 qa:all:read 放行 PQR 读取。"""
    async with _client(WILDCARD_READ) as (ac, _):
        resp = await ac.get("/api/v1/qa/apr/products")
        assert resp.status_code == 200
        assert "data" in resp.json()


async def test_write_codes_imply_read() -> None:
    """enter/manage/export/lock 写权限隐含 PQR 读取（否则菜单可见但整页 403）。"""
    for code in ("qa:apr:enter", "qa:apr:manage", "qa:apr:export", "qa:apr:lock"):
        async with _client({code}) as (ac, _):
            resp = await ac.get("/api/v1/qa/apr/products")
            assert resp.status_code == 200, code


async def test_write_requires_dedicated_permission() -> None:
    """只有读码不能创建产品。"""
    async with _client(READ) as (ac, _):
        resp = await ac.post(
            "/api/v1/qa/apr/products", json={"code": _code(), "name": "X"}
        )
        assert resp.status_code == 403


# ───────────────────────── 产品与模板 ─────────────────────────


async def test_product_crud_and_code_conflict() -> None:
    """产品创建/更新/删除全流程；短码重复 409。"""
    async with _client(MANAGE) as (ac, _):
        created = await _mk_product(ac)
        assert created["code"]
        # 同码拒绝（名称不同，命中短码唯一）
        resp = await ac.post(
            "/api/v1/qa/apr/products",
            json={"code": created["code"], "name": f"另一个{uuid4().hex[:6]}"},
        )
        assert resp.status_code == 409
        assert "短码" in resp.json()["message"]
        # 更新
        new_name = f"新名称{uuid4().hex[:6]}"
        resp = await ac.patch(
            f"/api/v1/qa/apr/products/{created['id']}", json={"name": new_name}
        )
        assert resp.status_code == 200
        assert resp.json()["data"]["name"] == new_name
        # 无段可删
        resp = await ac.delete(f"/api/v1/qa/apr/products/{created['id']}")
        assert resp.status_code == 200


async def test_product_name_conflict() -> None:
    """产品名称唯一：新增撞名与改名撞名均 409，名称不变则放行。"""
    async with _client(MANAGE) as (ac, _):
        first = await _mk_product(ac, name="重名产品")
        # 不同短码、同名称 → 409
        resp = await ac.post(
            "/api/v1/qa/apr/products",
            json={"code": _code(), "name": first["name"]},
        )
        assert resp.status_code == 409
        assert "名称" in resp.json()["message"]
        # 另一个产品改名撞上来 → 409
        second = await _mk_product(ac, name="另一个产品")
        resp = await ac.patch(
            f"/api/v1/qa/apr/products/{second['id']}", json={"name": first["name"]}
        )
        assert resp.status_code == 409
        assert "名称" in resp.json()["message"]
        # 表单整单提交会带上未改动的名称，不能被自己挡住
        resp = await ac.patch(
            f"/api/v1/qa/apr/products/{first['id']}",
            json={"name": first["name"], "remark": "整单提交"},
        )
        assert resp.status_code == 200
        # 短码/名称是必填列，显式传 null 按 422 拒绝
        resp = await ac.patch(
            f"/api/v1/qa/apr/products/{first['id']}", json={"name": None}
        )
        assert resp.status_code == 422


async def test_product_code_normalized_to_upper() -> None:
    """短码入库统一转大写：小写入参回显大写，大小写变体视为同一短码。"""
    async with _client(MANAGE) as (ac, _):
        raw = f"u{uuid4().hex[:8]}"
        product = await _mk_product(ac, code=raw)
        assert product["code"] == raw.upper()
        # 换成小写再建 → 归一后撞码 409
        resp = await ac.post(
            "/api/v1/qa/apr/products",
            json={"code": raw.lower(), "name": f"大写测试{uuid4().hex[:6]}"},
        )
        assert resp.status_code == 409
        assert "短码" in resp.json()["message"]
        # PATCH 传大写形态（与入库值等价）不算改码，正常放行
        resp = await ac.patch(
            f"/api/v1/qa/apr/products/{product['id']}", json={"code": raw.upper()}
        )
        assert resp.status_code == 200
        # PATCH 小写改码同样归一为大写
        resp = await ac.patch(
            f"/api/v1/qa/apr/products/{product['id']}",
            json={"code": f"z{uuid4().hex[:8]}"},
        )
        assert resp.status_code == 200
        assert resp.json()["data"]["code"].startswith("Z")


async def test_product_delete_guarded_by_sections() -> None:
    """产品下已配段时删除被拒。"""
    async with _client(MANAGE) as (ac, _):
        product = await _mk_product(ac)
        await _mk_section(ac, product["id"])
        resp = await ac.delete(f"/api/v1/qa/apr/products/{product['id']}")
        assert resp.status_code == 409


async def test_item_code_autogen_and_conflict() -> None:
    """列定义 code 未传自动生成；显式传重复 code 409。"""
    async with _client(MANAGE) as (ac, _):
        product = await _mk_product(ac)
        section = await _mk_section(ac, product["id"])
        item = await _mk_item(ac, section["id"])
        assert item["code"].startswith("it_")
        resp = await ac.post(
            "/api/v1/qa/apr/items",
            json={
                "section_id": section["id"],
                "name_cn": "重复码",
                "code": item["code"],
            },
        )
        assert resp.status_code == 409


async def test_item_delete_with_values_deactivates() -> None:
    """有历史值的列删除转为停用（保历史可解释），无值时直接删。"""
    async with _client(MANAGE | ENTER) as (ac, _):
        product = await _mk_product(ac)
        section = await _mk_section(ac, product["id"])
        item = await _mk_item(ac, section["id"])
        batch = await _mk_batch(ac, section["id"])
        resp = await ac.put(
            f"/api/v1/qa/apr/batches/{batch['id']}/values",
            json={"values": [{"item_id": item["id"], "value_num": 4.3}]},
        )
        assert resp.status_code == 200
        # 有值 → 停用
        resp = await ac.delete(f"/api/v1/qa/apr/items/{item['id']}")
        assert resp.status_code == 200
        assert resp.json()["data"]["is_active"] is False
        # 无值 → 直接软删
        item2 = await _mk_item(ac, section["id"], name_cn="水分")
        resp = await ac.delete(f"/api/v1/qa/apr/items/{item2['id']}")
        assert resp.status_code == 200
        assert resp.json()["data"]["is_active"] is True


async def test_item_value_type_change_guarded() -> None:
    """已录数值的列不能改成文字型。"""
    async with _client(MANAGE | ENTER) as (ac, _):
        product = await _mk_product(ac)
        section = await _mk_section(ac, product["id"])
        item = await _mk_item(ac, section["id"])
        batch = await _mk_batch(ac, section["id"])
        await ac.put(
            f"/api/v1/qa/apr/batches/{batch['id']}/values",
            json={"values": [{"item_id": item["id"], "value_num": 4.3}]},
        )
        resp = await ac.patch(
            f"/api/v1/qa/apr/items/{item['id']}", json={"value_type": "text"}
        )
        assert resp.status_code == 422


async def test_section_delete_guarded_by_batches() -> None:
    """段下已登记批次时删除被拒。"""
    async with _client(MANAGE | ENTER) as (ac, _):
        product = await _mk_product(ac)
        section = await _mk_section(ac, product["id"])
        await _mk_batch(ac, section["id"])
        resp = await ac.delete(f"/api/v1/qa/apr/sections/{section['id']}")
        assert resp.status_code == 409


async def test_section_name_conflict() -> None:
    """段名在同一产品内唯一：重复新建/改名撞名 409；跨产品可同名。"""
    async with _client(MANAGE) as (ac, _):
        product = await _mk_product(ac)
        await _mk_section(ac, product["id"], name="成品检验-USP")
        # 同产品下新建同名段 → 409
        resp = await ac.post(
            "/api/v1/qa/apr/sections",
            json={
                "product_id": product["id"],
                "name": "成品检验-USP",
                "data_kind": "inspection",
            },
        )
        assert resp.status_code == 409
        assert "段名" in resp.json()["message"]
        # 另一个段改名撞上来 → 409
        ferment = await _mk_section(
            ac,
            product["id"],
            name="发酵",
            data_kind="production",
            market=None,
            stage=None,
        )
        resp = await ac.patch(
            f"/api/v1/qa/apr/sections/{ferment['id']}", json={"name": "成品检验-USP"}
        )
        assert resp.status_code == 409
        assert "段名" in resp.json()["message"]
        # 名称不变（前端整单提交）不能被自己挡住
        resp = await ac.patch(
            f"/api/v1/qa/apr/sections/{ferment['id']}",
            json={"name": "发酵", "remark": "整单提交"},
        )
        assert resp.status_code == 200
        # 段名唯一作用域是产品：另一个产品可同名
        other_product = await _mk_product(ac)
        resp = await ac.post(
            "/api/v1/qa/apr/sections",
            json={
                "product_id": other_product["id"],
                "name": "成品检验-USP",
                "data_kind": "inspection",
            },
        )
        assert resp.status_code == 201, resp.text


async def test_section_data_kind_change_guarded() -> None:
    """段内已有列定义或批次后不能改数据类型（会改变汇总分组口径）。"""
    async with _client(MANAGE | ENTER) as (ac, _):
        product = await _mk_product(ac)

        # 空段可以改
        empty = await _mk_section(
            ac, product["id"], name="空段", data_kind="production", market=None
        )
        resp = await ac.patch(
            f"/api/v1/qa/apr/sections/{empty['id']}", json={"data_kind": "inspection"}
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["data"]["data_kind"] == "inspection"

        # 有列定义 → 409
        with_item = await _mk_section(
            ac, product["id"], name="有列段", data_kind="production", market=None
        )
        await _mk_item(ac, with_item["id"])
        resp = await ac.patch(
            f"/api/v1/qa/apr/sections/{with_item['id']}",
            json={"data_kind": "inspection"},
        )
        assert resp.status_code == 409

        # 只有批次、没有列定义也拦
        with_batch = await _mk_section(
            ac, product["id"], name="有批次段", data_kind="production", market=None
        )
        await _mk_batch(ac, with_batch["id"])
        resp = await ac.patch(
            f"/api/v1/qa/apr/sections/{with_batch['id']}",
            json={"data_kind": "inspection"},
        )
        assert resp.status_code == 409

        # 改其他字段、data_kind 原样回传不受影响（前端编辑表单就是这么提交的）
        resp = await ac.patch(
            f"/api/v1/qa/apr/sections/{with_batch['id']}",
            json={"name": "有批次段-改名", "data_kind": "production"},
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["data"]["name"] == "有批次段-改名"


async def test_product_list_includes_template_counts() -> None:
    """产品列表附带段数与列定义数，配置页据此提示「已配置/未配置」。"""
    async with _client(MANAGE) as (ac, _):
        empty = await _mk_product(ac, name="未配置产品")
        configured = await _mk_product(ac, name="已配置产品")
        section = await _mk_section(ac, configured["id"])
        await _mk_item(ac, section["id"])
        await _mk_item(ac, section["id"], name_cn="水分")

        resp = await ac.get("/api/v1/qa/apr/products")
        assert resp.status_code == 200
        rows = {row["id"]: row for row in resp.json()["data"]}
        assert rows[empty["id"]]["section_count"] == 0
        assert rows[empty["id"]]["item_count"] == 0
        assert rows[configured["id"]]["section_count"] == 1
        assert rows[configured["id"]]["item_count"] == 2


async def test_copy_template() -> None:
    """模板整树复制：段与列定义计数一致；目标已有段拒绝。"""
    async with _client(MANAGE) as (ac, _):
        source = await _mk_product(ac, name="源产品")
        section = await _mk_section(ac, source["id"])
        await _mk_item(ac, section["id"], quick_values=["未检出", "<0.5"])
        await _mk_item(ac, section["id"], name_cn="水分")
        target = await _mk_product(ac, name="目标产品")
        resp = await ac.post(
            f"/api/v1/qa/apr/templates/{target['id']}/copy-from/{source['id']}"
        )
        assert resp.status_code == 201, resp.text
        assert resp.json()["data"]["sections"] == 1
        assert resp.json()["data"]["items"] == 2
        # 复制后的模板可读且包含两列
        resp = await ac.get(f"/api/v1/qa/apr/sections?product_id={target['id']}")
        sections = resp.json()["data"]
        assert len(sections) == 1
        assert len(sections[0]["items"]) == 2
        copied = next(i for i in sections[0]["items"] if i["name_cn"] == "酸碱度")
        assert copied["quick_values"] == ["未检出", "<0.5"]
        # 重复复制被拒
        resp = await ac.post(
            f"/api/v1/qa/apr/templates/{target['id']}/copy-from/{source['id']}"
        )
        assert resp.status_code == 409
        # 同产品复制被拒
        resp = await ac.post(
            f"/api/v1/qa/apr/templates/{source['id']}/copy-from/{source['id']}"
        )
        assert resp.status_code == 422


async def test_copy_section_atomic() -> None:
    """段级复制单请求原子完成：段+启用列一起建好，停用列跳过并计数；
    目标产品段名撞名 409 且不留半截段。"""
    async with _client(MANAGE) as (ac, _):
        source_product = await _mk_product(ac, name="段复制源产品")
        source = await _mk_section(ac, source_product["id"])
        await _mk_item(ac, source["id"], quick_values=["未检出", "<0.5"])
        inactive = await _mk_item(ac, source["id"], name_cn="停用水分")
        await ac.patch(f"/api/v1/qa/apr/items/{inactive['id']}", json={"is_active": False})
        target = await _mk_product(ac, name="段复制目标产品")

        resp = await ac.post(
            f"/api/v1/qa/apr/sections/{source['id']}/copy",
            json={"product_id": target["id"], "name": "成品检验-副本"},
        )
        assert resp.status_code == 201, resp.text
        data = resp.json()["data"]
        assert data["items"] == 1
        assert data["skipped"] == 1
        assert data["section"]["name"] == "成品检验-副本"
        assert data["section"]["data_kind"] == source["data_kind"]
        assert data["section"]["market"] == source["market"]
        # 段排到目标产品段尾
        assert data["section"]["sort_order"] == 10

        # 复制结果可读：只有启用列；code 与标准限沿用源列
        resp = await ac.get(f"/api/v1/qa/apr/sections?product_id={target['id']}")
        sections = resp.json()["data"]
        assert len(sections) == 1
        assert [i["name_cn"] for i in sections[0]["items"]] == ["酸碱度"]
        assert sections[0]["items"][0]["quick_values"] == ["未检出", "<0.5"]

        # 撞名 409，且不会留下半截段
        resp = await ac.post(
            f"/api/v1/qa/apr/sections/{source['id']}/copy",
            json={"product_id": target["id"], "name": "成品检验-副本"},
        )
        assert resp.status_code == 409
        resp = await ac.get(f"/api/v1/qa/apr/sections?product_id={target['id']}")
        assert len(resp.json()["data"]) == 1


async def test_reorder_items_atomic() -> None:
    """整段列重排：按数组顺序重赋 sort_order；少列/未知列/重复列 422 不落库。"""
    async with _client(MANAGE) as (ac, _):
        product = await _mk_product(ac)
        section = await _mk_section(ac, product["id"])
        first = await _mk_item(ac, section["id"])
        second = await _mk_item(ac, section["id"], name_cn="水分")
        third = await _mk_item(ac, section["id"], name_cn="性状")

        # 少列 → 422
        resp = await ac.put(
            f"/api/v1/qa/apr/sections/{section['id']}/items/order",
            json={"item_ids": [first["id"], second["id"]]},
        )
        assert resp.status_code == 422
        assert "全部" in resp.json()["message"]
        # 未知列 → 422
        resp = await ac.put(
            f"/api/v1/qa/apr/sections/{section['id']}/items/order",
            json={"item_ids": [first["id"], second["id"], third["id"], str(uuid4())]},
        )
        assert resp.status_code == 422
        # 重复列 → 422
        resp = await ac.put(
            f"/api/v1/qa/apr/sections/{section['id']}/items/order",
            json={"item_ids": [first["id"], first["id"], second["id"], third["id"]]},
        )
        assert resp.status_code == 422

        # 合法重排：third → first → second
        resp = await ac.put(
            f"/api/v1/qa/apr/sections/{section['id']}/items/order",
            json={"item_ids": [third["id"], first["id"], second["id"]]},
        )
        assert resp.status_code == 200, resp.text
        items = resp.json()["data"]
        assert [(i["name_cn"], i["sort_order"]) for i in items] == [
            ("性状", 10),
            ("酸碱度", 20),
            ("水分", 30),
        ]


# ───────────────────────── 批次与值 ─────────────────────────


async def test_batch_create_and_conflict() -> None:
    """批次登记；同段同年同批号重复 409；不同年可重号。"""
    async with _client(MANAGE | ENTER) as (ac, _):
        product = await _mk_product(ac)
        section = await _mk_section(ac, product["id"])
        batch = await _mk_batch(ac, section["id"], batch_no="DT2501001", year=2025)
        assert batch["batch_no"] == "DT2501001"
        resp = await ac.post(
            "/api/v1/qa/apr/batches",
            json={
                "section_id": section["id"],
                "year": 2025,
                "batch_no": "DT2501001",
            },
        )
        assert resp.status_code == 409
        resp = await ac.post(
            "/api/v1/qa/apr/batches",
            json={
                "section_id": section["id"],
                "year": 2026,
                "batch_no": "DT2501001",
            },
        )
        assert resp.status_code == 201


async def test_save_values_roundtrip_and_guards() -> None:
    """值保存回读、列归属校验、数值/文字匹配、(item,row) 去重。"""
    async with _client(MANAGE | ENTER) as (ac, _):
        product = await _mk_product(ac)
        section = await _mk_section(ac, product["id"])
        ph = await _mk_item(ac, section["id"])
        chars = await _mk_item(
            ac,
            section["id"],
            name_cn="性状",
            value_type="text",
            spec_text="白色粉末",
            trend_enabled=False,
        )
        batch = await _mk_batch(ac, section["id"])
        # number 项数值/文字都缺（仅备注）→ 422
        resp = await ac.put(
            f"/api/v1/qa/apr/batches/{batch['id']}/values",
            json={"values": [{"item_id": ph["id"], "remark": "仅备注"}]},
        )
        assert resp.status_code == 422
        # text 项缺文字 → 422
        resp = await ac.put(
            f"/api/v1/qa/apr/batches/{batch['id']}/values",
            json={"values": [{"item_id": chars["id"], "value_num": 1}]},
        )
        assert resp.status_code == 422
        # (item, row) 重复 → 422
        resp = await ac.put(
            f"/api/v1/qa/apr/batches/{batch['id']}/values",
            json={
                "values": [
                    {"item_id": ph["id"], "value_num": 4.3},
                    {"item_id": ph["id"], "value_num": 4.4},
                ]
            },
        )
        assert resp.status_code == 422
        # 正常保存 + 回读
        resp = await ac.put(
            f"/api/v1/qa/apr/batches/{batch['id']}/values",
            json={
                "values": [
                    {"item_id": ph["id"], "value_num": 4.31},
                    {"item_id": chars["id"], "value_text": "符合规定"},
                ]
            },
        )
        assert resp.status_code == 200
        assert resp.json()["data"]["saved"] == 2
        resp = await ac.get(f"/api/v1/qa/apr/batches/{batch['id']}/values")
        data = resp.json()["data"]
        by_item = {v["item_id"]: v for v in data["values"]}
        assert by_item[ph["id"]]["value_num"] == 4.31
        assert by_item[chars["id"]]["value_text"] == "符合规定"
        # 全量替换：重存只留一条
        resp = await ac.put(
            f"/api/v1/qa/apr/batches/{batch['id']}/values",
            json={"values": [{"item_id": ph["id"], "value_num": 4.33}]},
        )
        assert resp.status_code == 200
        resp = await ac.get(f"/api/v1/qa/apr/batches/{batch['id']}/values")
        assert len(resp.json()["data"]["values"]) == 1
        # 其他产品的列 → 422
        other_product = await _mk_product(ac, name="别家")
        other_section = await _mk_section(ac, other_product["id"])
        foreign = await _mk_item(ac, other_section["id"])
        resp = await ac.put(
            f"/api/v1/qa/apr/batches/{batch['id']}/values",
            json={"values": [{"item_id": foreign["id"], "value_num": 1}]},
        )
        assert resp.status_code == 422


async def test_save_values_required_items_enforced() -> None:
    """必填列漏填时拒绝保存：整批替换下漏填会被静默清掉。"""
    async with _client(MANAGE | ENTER) as (ac, _):
        product = await _mk_product(ac)
        section = await _mk_section(
            ac, product["id"], data_kind="production", market=None
        )
        required = await _mk_item(ac, section["id"], name_cn="含量", required=True)
        optional = await _mk_item(ac, section["id"], name_cn="水分")
        batch = await _mk_batch(ac, section["id"])
        url = f"/api/v1/qa/apr/batches/{batch['id']}/values"

        # 只填非必填 → 422，并指出缺哪列
        resp = await ac.put(
            url, json={"values": [{"item_id": optional["id"], "value_num": 1.0}]}
        )
        assert resp.status_code == 422
        assert "含量" in resp.json()["message"]

        # 必填填上 → 200
        resp = await ac.put(
            url,
            json={
                "values": [
                    {"item_id": required["id"], "value_num": 99.1},
                    {"item_id": optional["id"], "value_num": 1.0},
                ]
            },
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["data"]["saved"] == 2

        # 清空必填（空占位）→ 422，历史值不会被静默删掉
        resp = await ac.put(
            url, json={"values": [{"item_id": required["id"], "value_num": None}]}
        )
        assert resp.status_code == 422
        resp = await ac.get(url)
        assert len(resp.json()["data"]["values"]) == 2


async def test_save_values_required_items_multi_row() -> None:
    """多行段：有内容的行必须填满必填列，未提交的行不校验。"""
    async with _client(MANAGE | ENTER) as (ac, _):
        product = await _mk_product(ac)
        section = await _mk_section(
            ac,
            product["id"],
            name="多行段",
            data_kind="production",
            market=None,
            multi_row=True,
        )
        required = await _mk_item(ac, section["id"], name_cn="罐压", required=True)
        optional = await _mk_item(ac, section["id"], name_cn="备注数值")
        batch = await _mk_batch(ac, section["id"])
        url = f"/api/v1/qa/apr/batches/{batch['id']}/values"

        # 第 2 行只填非必填 → 422，点名第 2 行
        resp = await ac.put(
            url,
            json={
                "values": [
                    {"item_id": required["id"], "row_seq": 1, "value_num": 1.0},
                    {"item_id": optional["id"], "row_seq": 2, "value_num": 2.0},
                ]
            },
        )
        assert resp.status_code == 422
        assert "第 2 行" in resp.json()["message"]

        # 只提交第 1 行 → 200
        resp = await ac.put(
            url,
            json={"values": [{"item_id": required["id"], "row_seq": 1, "value_num": 1.0}]},
        )
        assert resp.status_code == 200, resp.text


async def test_multi_row_values() -> None:
    """multi_row 段一批多行（罐号）保存与汇总展开。"""
    async with _client(MANAGE | ENTER) as (ac, _):
        product = await _mk_product(ac)
        section = await _mk_section(
            ac,
            product["id"],
            name="盐脱中和",
            data_kind="production",
            multi_row=True,
        )
        ph = await _mk_item(ac, section["id"], name_cn="中和液pH", category="ipc")
        batch = await _mk_batch(ac, section["id"], batch_no="STI-ET-2501-001")
        resp = await ac.put(
            f"/api/v1/qa/apr/batches/{batch['id']}/values",
            json={
                "values": [
                    {
                        "item_id": ph["id"],
                        "row_seq": 1,
                        "row_label": "1号罐",
                        "value_num": 5.26,
                    },
                    {
                        "item_id": ph["id"],
                        "row_seq": 2,
                        "row_label": "2号罐",
                        "value_num": 5.41,
                    },
                ]
            },
        )
        assert resp.status_code == 200
        assert resp.json()["data"]["saved"] == 2
        resp = await ac.get(
            f"/api/v1/qa/apr/summary?product_id={product['id']}&year=2025"
        )
        rows = resp.json()["data"]["sections"][0]["rows"]
        assert len(rows) == 2
        assert {r["row_label"] for r in rows} == {"1号罐", "2号罐"}


# ───────────────────────── 年度锁定 ─────────────────────────


async def test_lock_blocks_writes() -> None:
    """锁定后批次/值写操作被拒，解锁恢复；空年度锁定与重复锁定被拒。"""
    async with _client(MANAGE | ENTER | LOCK) as (ac, _):
        product = await _mk_product(ac)
        section = await _mk_section(ac, product["id"])
        item = await _mk_item(ac, section["id"])
        # 无数据锁 → 422
        resp = await ac.post(f"/api/v1/qa/apr/annual-reviews/{product['id']}/2025/lock")
        assert resp.status_code == 422
        batch = await _mk_batch(ac, section["id"], year=2025)
        await ac.put(
            f"/api/v1/qa/apr/batches/{batch['id']}/values",
            json={"values": [{"item_id": item["id"], "value_num": 4.3}]},
        )
        # 锁定
        resp = await ac.post(f"/api/v1/qa/apr/annual-reviews/{product['id']}/2025/lock")
        assert resp.status_code == 200
        assert resp.json()["data"]["status"] == "locked"
        # 写批次 → 422
        resp = await ac.post(
            "/api/v1/qa/apr/batches",
            json={
                "section_id": section["id"],
                "year": 2025,
                "batch_no": _code("B"),
            },
        )
        assert resp.status_code == 422
        # 写值 → 422
        resp = await ac.put(
            f"/api/v1/qa/apr/batches/{batch['id']}/values",
            json={"values": [{"item_id": item["id"], "value_num": 9.9}]},
        )
        assert resp.status_code == 422
        # 重复锁 → 422
        resp = await ac.post(f"/api/v1/qa/apr/annual-reviews/{product['id']}/2025/lock")
        assert resp.status_code == 422
        # 汇总里带锁定标记
        resp = await ac.get(
            f"/api/v1/qa/apr/summary?product_id={product['id']}&year=2025"
        )
        assert resp.json()["data"]["locked"] is True
        # 解锁后恢复
        resp = await ac.post(
            f"/api/v1/qa/apr/annual-reviews/{product['id']}/2025/unlock"
        )
        assert resp.status_code == 200
        resp = await ac.put(
            f"/api/v1/qa/apr/batches/{batch['id']}/values",
            json={"values": [{"item_id": item["id"], "value_num": 4.4}]},
        )
        assert resp.status_code == 200


# ───────────────────────── 趋势 ─────────────────────────


async def test_trend_classification_and_stats() -> None:
    """趋势逐点 OOS/OOT 分类与 ±3σ 统计。"""
    async with _client(MANAGE | ENTER) as (ac, _):
        product = await _mk_product(ac)
        section = await _mk_section(ac, product["id"])
        # spec 4.0-4.6，OOT 4.2-4.5：4.30/4.35 线内 normal，4.10/4.55 超 OOT
        # 线但在 spec 内 oot，4.70 超 spec → oos
        item = await _mk_item(ac, section["id"])
        values = [4.30, 4.35, 4.10, 4.55, 4.70]
        for i, v in enumerate(values, start=1):
            batch = await _mk_batch(ac, section["id"], batch_no=f"DT2501{i:03d}", seq=i)
            resp = await ac.put(
                f"/api/v1/qa/apr/batches/{batch['id']}/values",
                json={"values": [{"item_id": item["id"], "value_num": v}]},
            )
            assert resp.status_code == 200, resp.text
        resp = await ac.get(f"/api/v1/qa/apr/trends?item_id={item['id']}&year=2025")
        assert resp.status_code == 200, resp.text
        data = resp.json()["data"]
        statuses = [p["status"] for p in data["series"][0]["points"] if p]
        assert statuses == ["normal", "normal", "oot", "oot", "oos"]
        stats = data["stats"]
        assert stats["count"] == 5
        assert stats["mean"] == pytest.approx(4.4)
        assert stats["max"] == 4.70
        assert "stdev" in stats and "plus3s" in stats
        # 年份过滤：没有 2026 数据则空
        resp = await ac.get(f"/api/v1/qa/apr/trends?item_id={item['id']}&year=2026")
        assert resp.json()["data"]["categories"] == []


async def test_number_item_text_result_nd_policy() -> None:
    """数值列文字结果（未检出）：录入/回读、zero 口径按 0 进统计、exclude 不进。

    汇总里 ND 单元格不做 OOS/OOT 判定（status=None），趋势 ND 点恒 normal；
    两种口径都透明返回 nd_count。
    """
    async with _client(MANAGE | ENTER) as (ac, _):
        product = await _mk_product(ac)
        section = await _mk_section(ac, product["id"])
        # 默认 zero 口径
        item = await _mk_item(ac, section["id"])
        assert item["nd_policy"] == "zero"
        b1 = await _mk_batch(ac, section["id"], batch_no="ND250101", seq=1)
        b2 = await _mk_batch(ac, section["id"], batch_no="ND250102", seq=2)
        b3 = await _mk_batch(ac, section["id"], batch_no="ND250103", seq=3)
        values_url = f"/api/v1/qa/apr/batches/{b2['id']}/values"
        # 数值项只填文字结果 → 200（原始记录保留文字）
        resp = await ac.put(
            values_url,
            json={"values": [{"item_id": item["id"], "value_text": "未检出"}]},
        )
        assert resp.status_code == 200, resp.text
        resp = await ac.get(values_url)
        assert resp.json()["data"]["values"][0]["value_text"] == "未检出"
        await ac.put(
            f"/api/v1/qa/apr/batches/{b1['id']}/values",
            json={"values": [{"item_id": item["id"], "value_num": 4.30}]},
        )
        await ac.put(
            f"/api/v1/qa/apr/batches/{b3['id']}/values",
            json={"values": [{"item_id": item["id"], "value_num": 4.50}]},
        )

        # zero 口径趋势：ND 按 0 进样本
        resp = await ac.get(f"/api/v1/qa/apr/trends?item_id={item['id']}&year=2025")
        data = resp.json()["data"]
        assert data["stats"]["count"] == 3
        assert data["stats"]["nd_count"] == 1
        assert data["stats"]["mean"] == pytest.approx((4.30 + 0.0 + 4.50) / 3)
        nd_point = data["series"][0]["points"][1]
        assert nd_point["nd"] is True
        assert nd_point["value"] == 0.0
        assert nd_point["status"] == "normal"

        # zero 口径汇总：count 含 ND，ND 单元格不判定
        resp = await ac.get(
            f"/api/v1/qa/apr/summary?product_id={product['id']}&year=2025"
        )
        payload = next(
            s for s in resp.json()["data"]["sections"] if s["id"] == section["id"]
        )
        stats = payload["column_stats"][item["id"]]
        assert stats["count"] == 3
        assert stats["nd_count"] == 1
        assert stats["mean"] == pytest.approx((4.30 + 0.0 + 4.50) / 3)
        nd_cell = next(
            r for r in payload["rows"] if r["batch_id"] == b2["id"]
        )["cells"][item["id"]]
        assert nd_cell["num"] is None
        assert nd_cell["text"] == "未检出"
        assert nd_cell["status"] is None

        # 切换 exclude 口径：ND 不进样本，nd_count 仍透明返回
        resp = await ac.patch(
            f"/api/v1/qa/apr/items/{item['id']}", json={"nd_policy": "exclude"}
        )
        assert resp.status_code == 200, resp.text
        resp = await ac.get(f"/api/v1/qa/apr/trends?item_id={item['id']}&year=2025")
        data = resp.json()["data"]
        assert data["stats"]["count"] == 2
        assert data["stats"]["nd_count"] == 1
        assert data["stats"]["mean"] == pytest.approx((4.30 + 4.50) / 2)
        assert len(data["series"][0]["points"]) == 2

        # 必填数值项填「未检出」也算已填
        required = await _mk_item(
            ac, section["id"], name_cn="残留溶剂", required=True, spec_min=None
        )
        b4 = await _mk_batch(ac, section["id"], batch_no="ND250104", seq=4)
        resp = await ac.put(
            f"/api/v1/qa/apr/batches/{b4['id']}/values",
            json={"values": [{"item_id": required["id"], "value_text": "未检出"}]},
        )
        assert resp.status_code == 200, resp.text


async def test_item_quick_values_whitelist_and_normalization() -> None:
    """数值列文字结果白名单：默认 未检出/<1；全角字符归一化；非白名单 422。"""
    async with _client(MANAGE | ENTER) as (ac, _):
        product = await _mk_product(ac)
        section = await _mk_section(ac, product["id"])
        item = await _mk_item(ac, section["id"])
        assert item["quick_values"] == ["未检出", "<1"]
        batch = await _mk_batch(ac, section["id"])
        url = f"/api/v1/qa/apr/batches/{batch['id']}/values"

        # 全角 ＜１ 归一化后命中默认白名单 <1
        resp = await ac.put(
            url, json={"values": [{"item_id": item["id"], "value_text": "＜１"}]}
        )
        assert resp.status_code == 200, resp.text
        resp = await ac.get(url)
        assert resp.json()["data"]["values"][0]["value_text"] == "<1"

        # 不在白名单的文字 → 422，且不覆盖已存值
        resp = await ac.put(
            url, json={"values": [{"item_id": item["id"], "value_text": "小于1"}]}
        )
        assert resp.status_code == 422
        assert "未检出" in resp.json()["message"]
        resp = await ac.get(url)
        assert resp.json()["data"]["values"][0]["value_text"] == "<1"

        # 列级配置：改成 <0.5 后生效，旧 <1 不再通过
        resp = await ac.patch(
            f"/api/v1/qa/apr/items/{item['id']}",
            json={"quick_values": ["未检出", "＜０.５"]},
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["data"]["quick_values"] == ["未检出", "<0.5"]
        resp = await ac.put(
            url, json={"values": [{"item_id": item["id"], "value_text": "<0.5"}]}
        )
        assert resp.status_code == 200, resp.text
        resp = await ac.put(
            url, json={"values": [{"item_id": item["id"], "value_text": "<1"}]}
        )
        assert resp.status_code == 422

        # 数值本身不受白名单影响
        resp = await ac.put(
            url, json={"values": [{"item_id": item["id"], "value_num": 0.77}]}
        )
        assert resp.status_code == 200, resp.text


async def test_trend_rejects_text_item() -> None:
    """文字型列与未启用趋势的列请求趋势被拒。"""
    async with _client(MANAGE) as (ac, _):
        product = await _mk_product(ac)
        section = await _mk_section(ac, product["id"])
        text_item = await _mk_item(
            ac, section["id"], name_cn="性状", value_type="text", trend_enabled=False
        )
        resp = await ac.get(f"/api/v1/qa/apr/trends?item_id={text_item['id']}")
        assert resp.status_code == 422
        num_item = await _mk_item(
            ac, section["id"], name_cn="水分", trend_enabled=False
        )
        resp = await ac.get(f"/api/v1/qa/apr/trends?item_id={num_item['id']}")
        assert resp.status_code == 422


# ───────────────────────── 汇总与导出 ─────────────────────────


async def test_summary_matrix_and_filters() -> None:
    """汇总矩阵结构；market/data_kind 过滤；数值列统计。"""
    async with _client(MANAGE | ENTER) as (ac, _):
        product = await _mk_product(ac)
        us = await _mk_section(ac, product["id"], name="成品检验-US", market="US")
        chp = await _mk_section(ac, product["id"], name="成品检验-ChP", market="Ch.P")
        prod = await _mk_section(
            ac, product["id"], name="发酵", data_kind="production", market=None
        )
        ph_us = await _mk_item(ac, us["id"])
        # ChP 段与生产段只配列定义不录值，验证汇总不因缺值阻塞。
        await _mk_item(ac, chp["id"], name_cn="酸碱度", spec_min=4.0, spec_max=5.0)
        await _mk_item(
            ac, prod["id"], name_cn="培养温度MIN", category="cpp", code="temp#min"
        )
        b1 = await _mk_batch(ac, us["id"], batch_no="MSK2501001", seq=1)
        b2 = await _mk_batch(ac, us["id"], batch_no="MSK2501002", seq=2)
        await ac.put(
            f"/api/v1/qa/apr/batches/{b1['id']}/values",
            json={"values": [{"item_id": ph_us["id"], "value_num": 4.70}]},
        )
        await ac.put(
            f"/api/v1/qa/apr/batches/{b2['id']}/values",
            json={"values": [{"item_id": ph_us["id"], "value_num": 4.30}]},
        )
        # ChP 段与生产段各一批（值缺失不阻塞汇总）
        await _mk_batch(ac, chp["id"], batch_no="MSK2501001", seq=1)
        await _mk_batch(ac, prod["id"], batch_no="KA-205B-2501-001", seq=1)

        resp = await ac.get(
            f"/api/v1/qa/apr/summary?product_id={product['id']}&year=2025"
        )
        data = resp.json()["data"]
        assert len(data["sections"]) == 3
        us_payload = next(s for s in data["sections"] if s["market"] == "US")
        assert len(us_payload["rows"]) == 2
        row1 = us_payload["rows"][0]
        # 4.70 超 spec 4.6 → oos
        assert row1["cells"][ph_us["id"]]["status"] == "oos"
        stats = us_payload["column_stats"][ph_us["id"]]
        assert stats["count"] == 2
        assert stats["mean"] == pytest.approx(4.5)

        # market 过滤
        resp = await ac.get(
            f"/api/v1/qa/apr/summary?product_id={product['id']}&year=2025&market=Ch.P"
        )
        data = resp.json()["data"]
        assert [s["market"] for s in data["sections"]] == ["Ch.P"]
        # data_kind 过滤
        resp = await ac.get(
            f"/api/v1/qa/apr/summary?product_id={product['id']}"
            f"&year=2025&data_kind=production"
        )
        data = resp.json()["data"]
        assert [s["data_kind"] for s in data["sections"]] == ["production"]


async def test_section_export_xlsx_stream() -> None:
    """段级导出返回 xlsx 流，文件名含产品与年度（产品级汇总导出端点已下线）。"""
    async with _client(MANAGE | ENTER | EXPORT) as (ac, _):
        product = await _mk_product(ac, name="达托霉素")
        section = await _mk_section(ac, product["id"])
        item = await _mk_item(ac, section["id"])
        batch = await _mk_batch(ac, section["id"], batch_no="DT2501001")
        await ac.put(
            f"/api/v1/qa/apr/batches/{batch['id']}/values",
            json={"values": [{"item_id": item["id"], "value_num": 4.3}]},
        )
        resp = await ac.get(f"/api/v1/qa/apr/sections/{section['id']}/export?year=2025")
        assert resp.status_code == 200
        assert resp.headers["content-type"].startswith(
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        )
        assert "attachment" in resp.headers["content-disposition"]
        assert len(resp.content) > 1000


# ───────────────────────── 锁定与守卫补充 ─────────────────────────


async def test_lock_blocks_batch_moving_into_locked_year() -> None:
    """批次改年度迁入已锁定年度被拒（旧年度开放不代表目标年度开放）。"""
    async with _client(MANAGE | ENTER | LOCK) as (ac, _):
        product = await _mk_product(ac)
        section = await _mk_section(ac, product["id"])
        # 2024 有数据并锁定；2025 开放
        old_batch = await _mk_batch(ac, section["id"], year=2024, batch_no="DT2401001")
        resp = await ac.post(f"/api/v1/qa/apr/annual-reviews/{product['id']}/2024/lock")
        assert resp.status_code == 200
        batch = await _mk_batch(ac, section["id"], year=2025, batch_no="DT2501001")
        # 2025 → 2024（已锁定）被拒
        resp = await ac.patch(
            f"/api/v1/qa/apr/batches/{batch['id']}", json={"year": 2024}
        )
        assert resp.status_code == 422
        assert "锁定" in resp.json()["message"]
        # 已锁定年度内的批次原样 PATCH 也被拒
        resp = await ac.patch(
            f"/api/v1/qa/apr/batches/{old_batch['id']}", json={"remark": "x"}
        )
        assert resp.status_code == 422
        # 开放年度之间迁移仍允许
        resp = await ac.patch(
            f"/api/v1/qa/apr/batches/{batch['id']}", json={"year": 2026}
        )
        assert resp.status_code == 200, resp.text


async def test_lock_year_out_of_range() -> None:
    """锁定端点 year 限 2000-2100，越界 422。"""
    async with _client(MANAGE | LOCK) as (ac, _):
        product = await _mk_product(ac)
        resp = await ac.post(
            f"/api/v1/qa/apr/annual-reviews/{product['id']}/1999/lock"
        )
        assert resp.status_code == 422


async def test_lock_and_export_require_dedicated_permission() -> None:
    """锁定/导出各自独立权限：持读码（或仅 enter/export 单码）一律 403。

    权限依赖在路由处理前执行，用随机产品 id 即可触发判定。
    """
    any_product = str(uuid4())
    async with _client(READ) as (ac, _):
        resp = await ac.post(
            f"/api/v1/qa/apr/annual-reviews/{any_product}/2025/lock"
        )
        assert resp.status_code == 403
        resp = await ac.get(
            f"/api/v1/qa/apr/sections/{any_product}/export?year=2025"
        )
        assert resp.status_code == 403
    async with _client(READ | {"qa:apr:export"}) as (ac, _):
        # 有导出码但无锁定码：锁定仍 403
        resp = await ac.post(
            f"/api/v1/qa/apr/annual-reviews/{any_product}/2025/lock"
        )
        assert resp.status_code == 403


async def test_item_update_code_conflict() -> None:
    """编辑列定义改 code 撞段内已有编码 409。"""
    async with _client(MANAGE) as (ac, _):
        product = await _mk_product(ac)
        section = await _mk_section(ac, product["id"])
        await _mk_item(ac, section["id"], code="first_col")
        second = await _mk_item(ac, section["id"], name_cn="水分", code="second_col")
        resp = await ac.patch(
            f"/api/v1/qa/apr/items/{second['id']}", json={"code": "first_col"}
        )
        assert resp.status_code == 409
        # 改成不冲突的新码成功
        resp = await ac.patch(
            f"/api/v1/qa/apr/items/{second['id']}", json={"code": "renamed_col"}
        )
        assert resp.status_code == 200


async def test_single_row_section_rejects_row_seq_over_one() -> None:
    """单行段提交 row_seq>1 被拒（防汇总幻影行）。"""
    async with _client(MANAGE | ENTER) as (ac, _):
        product = await _mk_product(ac)
        section = await _mk_section(ac, product["id"])  # 默认 multi_row=False
        item = await _mk_item(ac, section["id"])
        batch = await _mk_batch(ac, section["id"])
        resp = await ac.put(
            f"/api/v1/qa/apr/batches/{batch['id']}/values",
            json={"values": [{"item_id": item["id"], "row_seq": 2, "value_num": 4.3}]},
        )
        assert resp.status_code == 422
        assert "单行段" in resp.json()["message"]
        # row_seq=1 正常
        resp = await ac.put(
            f"/api/v1/qa/apr/batches/{batch['id']}/values",
            json={"values": [{"item_id": item["id"], "value_num": 4.3}]},
        )
        assert resp.status_code == 200


async def test_item_config_editable_after_lock() -> None:
    """锁定只冻结值：列限度/名称/未检出口径/停用在锁定后仍可改，历史展示由快照负责。"""
    async with _client(MANAGE | ENTER | LOCK) as (ac, _):
        product = await _mk_product(ac)
        section = await _mk_section(ac, product["id"])
        item = await _mk_item(ac, section["id"])
        batch = await _mk_batch(ac, section["id"], year=2025)
        resp = await ac.put(
            f"/api/v1/qa/apr/batches/{batch['id']}/values",
            json={"values": [{"item_id": item["id"], "value_num": 4.3}]},
        )
        assert resp.status_code == 200, resp.text
        resp = await ac.post(
            f"/api/v1/qa/apr/annual-reviews/{product['id']}/2025/lock"
        )
        assert resp.status_code == 200, resp.text
        # 锁定后改配置：不再按锁定年度拦截
        for payload in (
            {"spec_max": 4.8},
            {"nd_policy": "exclude"},
            {"name_cn": "酸碱度（新）"},
            {"is_active": False},
        ):
            resp = await ac.patch(
                f"/api/v1/qa/apr/items/{item['id']}", json=payload
            )
            assert resp.status_code == 200, (payload, resp.text)
        # 有值列删除仍走「转停用」，锁定年度同样允许
        resp = await ac.delete(f"/api/v1/qa/apr/items/{item['id']}")
        assert resp.status_code == 200, resp.text
        assert resp.json()["data"]["is_active"] is False


async def test_item_limit_interval_validated() -> None:
    """限度区间下限大于上限：创建 422；PATCH 单边改成矛盾也 422。"""
    async with _client(MANAGE) as (ac, _):
        product = await _mk_product(ac)
        section = await _mk_section(ac, product["id"])
        resp = await ac.post(
            "/api/v1/qa/apr/items",
            json={
                "section_id": section["id"],
                "name_cn": "矛盾区间",
                "spec_min": 4.6,
                "spec_max": 4.0,
            },
        )
        assert resp.status_code == 422
        item = await _mk_item(ac, section["id"])  # spec 4.0-4.6
        # 同一请求里矛盾 → 422
        resp = await ac.patch(
            f"/api/v1/qa/apr/items/{item['id']}",
            json={"spec_min": 4.7, "spec_max": 4.1},
        )
        assert resp.status_code == 422
        # 单边改到与现值矛盾 → service 合并兜底 422
        resp = await ac.patch(
            f"/api/v1/qa/apr/items/{item['id']}", json={"spec_min": 4.8}
        )
        assert resp.status_code == 422


# ───────────────────────── 操作日志（PQR 值变更留痕） ─────────────────────────

LOGS_URL = "/api/v1/qa/operation-logs"


async def _operation_logs(
    ac: AsyncClient, **params: Any
) -> tuple[list[dict[str, Any]], int]:
    """拉操作日志，返回 (当前页记录, 总数)；按 product_id 圈定本用例的数据。"""
    resp = await ac.get(LOGS_URL, params=params)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    return body["data"], int(body["meta"]["total"])


async def test_operation_logs_record_value_changes() -> None:
    """值变更逐格留痕：首次保存记新增、改值记前后值、原样重存不记。"""
    perms = MANAGE | ENTER | {"qa:audit:read"}
    async with _client(perms) as (ac, _):
        product = await _mk_product(ac)
        section = await _mk_section(ac, product["id"])
        item = await _mk_item(ac, section["id"])  # 数值列「酸碱度」
        batch = await _mk_batch(ac, section["id"])

        def _save(value_num: float, remark: str | None = None) -> Any:
            return ac.put(
                f"/api/v1/qa/apr/batches/{batch['id']}/values",
                json={
                    "values": [
                        {
                            "item_id": item["id"],
                            "value_num": value_num,
                            "remark": remark,
                        }
                    ]
                },
            )

        assert (await _save(4.3)).status_code == 200
        rows, total = await _operation_logs(
            ac, product_id=product["id"], page_size=5
        )
        assert total == 1
        first = rows[0]
        assert first["action"] == "values_saved"
        assert first["old_value"] == {"酸碱度": None}
        assert first["new_value"] == {"酸碱度": {"值": 4.3}}
        assert first["extra"]["product_name"] == product["name"]
        assert first["extra"]["batch_no"] == batch["batch_no"]
        assert first["extra"]["section_name"] == section["name"]
        assert first["extra"]["source"] == "entry"
        assert first["source_label"] == "PQR 数据录入"

        # 原样重存：内容未变，不产生新记录
        assert (await _save(4.3)).status_code == 200
        _, total = await _operation_logs(ac, product_id=product["id"])
        assert total == 1

        # 改值 + 备注：记一条含前后快照（同事务 created_at 相同，按内容选记录不靠排序）
        assert (await _save(4.5, remark="复测")).status_code == 200
        rows, total = await _operation_logs(ac, product_id=product["id"])
        assert total == 2
        change = next(
            r
            for r in rows
            if (r["new_value"] or {}).get("酸碱度", {}).get("备注") == "复测"
        )
        assert change["action"] == "values_saved"
        assert change["old_value"] == {"酸碱度": {"值": 4.3}}
        assert change["new_value"] == {"酸碱度": {"值": 4.5, "备注": "复测"}}

        # 定位字段过滤：年度不匹配 → 空
        _, total = await _operation_logs(
            ac, product_id=product["id"], year=2020
        )
        assert total == 0


async def test_operation_logs_batch_delete_summary() -> None:
    """删除批次记一条汇总（值数量），不再逐格展开。"""
    perms = MANAGE | ENTER | {"qa:audit:read"}
    async with _client(perms) as (ac, _):
        product = await _mk_product(ac)
        section = await _mk_section(ac, product["id"])
        item = await _mk_item(ac, section["id"])
        item2 = await _mk_item(ac, section["id"], name_cn="水分")
        batch = await _mk_batch(ac, section["id"])
        resp = await ac.put(
            f"/api/v1/qa/apr/batches/{batch['id']}/values",
            json={
                "values": [
                    {"item_id": item["id"], "value_num": 4.3},
                    {"item_id": item2["id"], "value_num": 5.1},
                ]
            },
        )
        assert resp.status_code == 200
        resp = await ac.delete(f"/api/v1/qa/apr/batches/{batch['id']}")
        assert resp.status_code == 200

        rows, _ = await _operation_logs(ac, product_id=product["id"], page_size=10)
        deleted = [r for r in rows if r["action"] == "batch_deleted"]
        assert len(deleted) == 1
        assert deleted[0]["old_value"] == {"值数量": 2}
        assert deleted[0]["new_value"] is None
        assert deleted[0]["extra"]["batch_no"] == batch["batch_no"]


async def test_operation_logs_reject_unknown_source_and_legacy_isolated() -> None:
    """未知来源类型 422；默认列表不包含旧版杂项审计事件。"""
    perms = MANAGE | ENTER | {"qa:audit:read"}
    async with _client(perms) as (ac, _):
        resp = await ac.get(LOGS_URL, params={"resource_type": "qa.master_object"})
        assert resp.status_code == 422

        # 旧版审计（主数据 create 等）不在来源注册表词表内，读不到
        rows, _ = await _operation_logs(ac, resource_type="qa.apr_batch")
        assert all(r["resource_type"] == "qa.apr_batch" for r in rows)


async def test_save_values_preserves_inactive_item_values() -> None:
    """停用列不在录入表单里：整批保存只替换启用列，停用列历史值必须保留。

    回归点：录入保存是「硬删+插入」的全量替换，停用列不随表单提交，
    若不排除停用列的历史值，下一次保存会把它们静默删掉；操作日志也不能
    把这次「保留」误记成「清空」。
    """
    async with _client(MANAGE | ENTER | {"qa:audit:read"}) as (ac, _):
        product = await _mk_product(ac)
        section = await _mk_section(ac, product["id"])
        legacy = await _mk_item(ac, section["id"], name_cn="旧标准")
        live = await _mk_item(ac, section["id"], name_cn="现行标准")
        batch = await _mk_batch(ac, section["id"])
        resp = await ac.put(
            f"/api/v1/qa/apr/batches/{batch['id']}/values",
            json={
                "values": [
                    {"item_id": legacy["id"], "value_num": 4.2},
                    {"item_id": live["id"], "value_num": 4.3},
                ]
            },
        )
        assert resp.status_code == 200, resp.text
        # 停用旧列（未锁定年度有值允许停用）
        resp = await ac.patch(
            f"/api/v1/qa/apr/items/{legacy['id']}", json={"is_active": False}
        )
        assert resp.status_code == 200, resp.text
        # 录入表单只渲染启用列
        resp = await ac.get(f"/api/v1/qa/apr/batches/{batch['id']}/values")
        assert resp.status_code == 200
        rendered = {i["id"] for i in resp.json()["data"]["items"]}
        assert legacy["id"] not in rendered
        assert live["id"] in rendered
        # 模拟前端整批保存：只提交启用列
        resp = await ac.put(
            f"/api/v1/qa/apr/batches/{batch['id']}/values",
            json={"values": [{"item_id": live["id"], "value_num": 4.5}]},
        )
        assert resp.status_code == 200, resp.text
        # 停用列的值仍在（只读保留），启用列按提交值替换
        resp = await ac.get(f"/api/v1/qa/apr/batches/{batch['id']}/values")
        values = {
            (v["item_id"], v["row_seq"]): v for v in resp.json()["data"]["values"]
        }
        assert values[(legacy["id"], 1)]["value_num"] == pytest.approx(4.2)
        assert values[(live["id"], 1)]["value_num"] == pytest.approx(4.5)
        # 操作日志记的是「现行标准 4.3→4.5」，被保留的停用列不能记成清空
        rows, _ = await _operation_logs(ac, product_id=product["id"])
        entries = [r for r in rows if r["action"] == "values_saved"]
        post_deactivation = [
            r
            for r in entries
            if (r["new_value"] or {}).get("现行标准", {}).get("值") == 4.5
        ]
        assert len(post_deactivation) == 1
        snapshot = post_deactivation[0]
        assert "旧标准" not in snapshot["old_value"]
        assert "旧标准" not in snapshot["new_value"]
        assert snapshot["old_value"]["现行标准"]["值"] == pytest.approx(4.3)


async def test_item_type_change_guards_both_directions() -> None:
    """值类型换向双向守卫：文字列有录入值时不能改数值型，空列可以改。"""
    async with _client(MANAGE | ENTER) as (ac, _):
        product = await _mk_product(ac)
        section = await _mk_section(ac, product["id"])
        text_item = await _mk_item(
            ac,
            section["id"],
            name_cn="性状",
            value_type="text",
            spec_min=None,
            spec_max=None,
            oot_min=None,
            oot_max=None,
            spec_text="白色粉末",
        )
        batch = await _mk_batch(ac, section["id"])
        resp = await ac.put(
            f"/api/v1/qa/apr/batches/{batch['id']}/values",
            json={"values": [{"item_id": text_item["id"], "value_text": "符合规定"}]},
        )
        assert resp.status_code == 200, resp.text
        # 有文字值时改数值型 → 422（旧文字值会被按未检出计入统计）
        resp = await ac.patch(
            f"/api/v1/qa/apr/items/{text_item['id']}", json={"value_type": "number"}
        )
        assert resp.status_code == 422
        assert "文字值" in resp.json()["message"]
        # 没录入过值的文字列可以正常改数值型
        empty_item = await _mk_item(
            ac,
            section["id"],
            name_cn="外观",
            value_type="text",
            spec_min=None,
            spec_max=None,
            oot_min=None,
            oot_max=None,
        )
        resp = await ac.patch(
            f"/api/v1/qa/apr/items/{empty_item['id']}", json={"value_type": "number"}
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["data"]["value_type"] == "number"


async def test_locked_year_uses_lock_snapshot() -> None:
    """定稿年度按锁定快照渲染：段/列改名、调限度、停用、新增列都不改历史，解锁后跟随实时模板。"""
    async with _client(MANAGE | ENTER | LOCK) as (ac, _):
        product = await _mk_product(ac, name="达托霉素")
        section = await _mk_section(ac, product["id"])
        item = await _mk_item(ac, section["id"])
        retiring = await _mk_item(ac, section["id"], name_cn="待停用项")
        batch = await _mk_batch(ac, section["id"], year=2025)
        resp = await ac.put(
            f"/api/v1/qa/apr/batches/{batch['id']}/values",
            json={
                "values": [
                    {"item_id": item["id"], "value_num": 4.3},
                    {"item_id": retiring["id"], "value_num": 5.1},
                ]
            },
        )
        assert resp.status_code == 200, resp.text
        resp = await ac.post(
            f"/api/v1/qa/apr/annual-reviews/{product['id']}/2025/lock"
        )
        assert resp.status_code == 200, resp.text

        # 锁定后继续改配置：改名/限度/口径、停用旧列、新增列、改段名、改产品名
        resp = await ac.patch(
            f"/api/v1/qa/apr/items/{item['id']}",
            json={"name_cn": "酸碱度（新）", "spec_max": 4.8, "nd_policy": "exclude"},
        )
        assert resp.status_code == 200, resp.text
        resp = await ac.patch(
            f"/api/v1/qa/apr/items/{retiring['id']}", json={"is_active": False}
        )
        assert resp.status_code == 200, resp.text
        await _mk_item(ac, section["id"], name_cn="锁定后新增")
        resp = await ac.patch(
            f"/api/v1/qa/apr/sections/{section['id']}",
            json={"name": "成品检验-USP（新）"},
        )
        assert resp.status_code == 200, resp.text
        resp = await ac.patch(
            f"/api/v1/qa/apr/products/{product['id']}", json={"name": "达托霉素（新）"}
        )
        assert resp.status_code == 200, resp.text

        # 外部读取（Agent/工具）走的批次明细同样按快照返回列定义
        resp = await ac.get(f"/api/v1/qa/apr/batches/{batch['id']}/values")
        assert resp.status_code == 200, resp.text
        batch_values = resp.json()["data"]
        assert batch_values["section"]["name"] == "成品检验-USP"
        assert batch_values["product"]["name"] == product["name"]
        assert [i["name_cn"] for i in batch_values["items"]] == [
            "酸碱度",
            "待停用项",
        ]

        def section_of(payload: dict[str, Any]) -> dict[str, Any]:
            return next(s for s in payload["sections"] if s["id"] == section["id"])

        # 锁定年度：仍然是定稿那一刻的产品/段/列/限度/口径
        resp = await ac.get(
            "/api/v1/qa/apr/summary",
            params={"product_id": product["id"], "year": 2025},
        )
        data = resp.json()["data"]
        assert data["locked"] is True
        assert data["product"]["name"] == product["name"]
        snap_section = section_of(data)
        assert snap_section["name"] == "成品检验-USP"
        assert [i["name_cn"] for i in snap_section["items"]] == ["酸碱度", "待停用项"]
        assert all(i["is_active"] for i in snap_section["items"])
        assert snap_section["items"][0]["spec_max"] == pytest.approx(4.6)
        assert snap_section["items"][0]["nd_policy"] == "zero"
        assert snap_section["column_stats"][item["id"]]["count"] == 1

        # 解锁：实时模板立即生效（停用列默认不展示、新增列出现）
        resp = await ac.post(
            f"/api/v1/qa/apr/annual-reviews/{product['id']}/2025/unlock"
        )
        assert resp.status_code == 200, resp.text
        resp = await ac.get(
            "/api/v1/qa/apr/summary",
            params={"product_id": product["id"], "year": 2025},
        )
        data = resp.json()["data"]
        live_section = section_of(data)
        assert data["product"]["name"] == "达托霉素（新）"
        assert live_section["name"] == "成品检验-USP（新）"
        assert [i["name_cn"] for i in live_section["items"]] == [
            "酸碱度（新）",
            "锁定后新增",
        ]
        assert live_section["items"][0]["spec_max"] == pytest.approx(4.8)
        assert live_section["items"][0]["nd_policy"] == "exclude"

        # 重新锁定：快照按当前配置重建
        resp = await ac.post(
            f"/api/v1/qa/apr/annual-reviews/{product['id']}/2025/lock"
        )
        assert resp.status_code == 200, resp.text
        resp = await ac.get(
            "/api/v1/qa/apr/summary",
            params={"product_id": product["id"], "year": 2025},
        )
        relocked = section_of(resp.json()["data"])
        assert [i["name_cn"] for i in relocked["items"]] == [
            "酸碱度（新）",
            "锁定后新增",
        ]
        assert relocked["items"][0]["spec_max"] == pytest.approx(4.8)


async def test_locked_year_trend_uses_snapshot_limits() -> None:
    """趋势判定口径：指定锁定年度时用快照限度，跨年趋势仍用实时配置。"""
    async with _client(MANAGE | ENTER | LOCK) as (ac, _):
        product = await _mk_product(ac)
        section = await _mk_section(ac, product["id"])
        item = await _mk_item(ac, section["id"])
        batch = await _mk_batch(ac, section["id"], year=2025)
        resp = await ac.put(
            f"/api/v1/qa/apr/batches/{batch['id']}/values",
            json={"values": [{"item_id": item["id"], "value_num": 4.3}]},
        )
        assert resp.status_code == 200, resp.text
        resp = await ac.post(
            f"/api/v1/qa/apr/annual-reviews/{product['id']}/2025/lock"
        )
        assert resp.status_code == 200, resp.text
        # 锁定后把下限抬到 4.4：实时口径下 4.3 会变 OOS
        resp = await ac.patch(
            f"/api/v1/qa/apr/items/{item['id']}", json={"spec_min": 4.4}
        )
        assert resp.status_code == 200, resp.text
        # 指定 2025：按快照（4.0 下限）判定，仍为正常
        resp = await ac.get(
            "/api/v1/qa/apr/trends",
            params={"item_id": item["id"], "year": 2025},
        )
        assert resp.status_code == 200, resp.text
        data = resp.json()["data"]
        assert data["item"]["spec_min"] == pytest.approx(4.0)
        assert data["series"][0]["points"][0]["status"] == "normal"
        # 跨年趋势：按实时配置判定
        resp = await ac.get(
            "/api/v1/qa/apr/trends", params={"item_id": item["id"]}
        )
        assert resp.status_code == 200, resp.text
        data = resp.json()["data"]
        assert data["item"]["spec_min"] == pytest.approx(4.4)
        assert data["series"][0]["points"][0]["status"] == "oos"


async def test_locked_year_export_uses_snapshot_config() -> None:
    """锁定年度导出用快照：文件名与表头保持定稿时的产品/段/列名。"""
    async with _client(MANAGE | ENTER | LOCK | EXPORT) as (ac, _):
        product = await _mk_product(ac, name="达托霉素")
        section = await _mk_section(ac, product["id"])
        item = await _mk_item(ac, section["id"])
        batch = await _mk_batch(ac, section["id"], year=2025)
        resp = await ac.put(
            f"/api/v1/qa/apr/batches/{batch['id']}/values",
            json={"values": [{"item_id": item["id"], "value_num": 4.3}]},
        )
        assert resp.status_code == 200, resp.text
        resp = await ac.post(
            f"/api/v1/qa/apr/annual-reviews/{product['id']}/2025/lock"
        )
        assert resp.status_code == 200, resp.text
        # 锁定后改名
        resp = await ac.patch(
            f"/api/v1/qa/apr/items/{item['id']}", json={"name_cn": "酸碱度（新）"}
        )
        assert resp.status_code == 200, resp.text
        resp = await ac.patch(
            f"/api/v1/qa/apr/sections/{section['id']}",
            json={"name": "成品检验-USP（新）"},
        )
        assert resp.status_code == 200, resp.text

        resp = await ac.get(
            f"/api/v1/qa/apr/sections/{section['id']}/export", params={"year": 2025}
        )
        assert resp.status_code == 200, resp.text
        disposition = unquote(resp.headers["content-disposition"])
        assert (
            f"{product['name']}成品检验-USP2025年度审核汇总.xlsx" in disposition
        )
        assert "成品检验-USP（新）" not in disposition
        wb = openpyxl.load_workbook(io.BytesIO(resp.content))
        ws = wb[wb.sheetnames[0]]
        headers = [cell.value for cell in next(ws.iter_rows(min_row=2, max_row=2))]
        assert "酸碱度" in headers
        assert "酸碱度（新）" not in headers


async def test_summary_include_inactive_shows_deactivated_column() -> None:
    """汇总默认不含停用列；include_inactive=true 带出停用列及其历史值。"""
    async with _client(MANAGE | ENTER) as (ac, _):
        product = await _mk_product(ac)
        section = await _mk_section(ac, product["id"])
        item = await _mk_item(ac, section["id"], name_cn="停用列")
        batch = await _mk_batch(ac, section["id"], year=2025)
        resp = await ac.put(
            f"/api/v1/qa/apr/batches/{batch['id']}/values",
            json={"values": [{"item_id": item["id"], "value_num": 4.3}]},
        )
        assert resp.status_code == 200, resp.text
        resp = await ac.patch(
            f"/api/v1/qa/apr/items/{item['id']}", json={"is_active": False}
        )
        assert resp.status_code == 200, resp.text

        def section_of(payload: dict[str, Any]) -> dict[str, Any]:
            return next(
                s
                for s in payload["sections"]
                if s["id"] == section["id"]
            )

        resp = await ac.get(
            "/api/v1/qa/apr/summary",
            params={"product_id": product["id"], "year": 2025},
        )
        assert resp.status_code == 200, resp.text
        default_section = section_of(resp.json()["data"])
        assert item["id"] not in {i["id"] for i in default_section["items"]}

        resp = await ac.get(
            "/api/v1/qa/apr/summary",
            params={
                "product_id": product["id"],
                "year": 2025,
                "include_inactive": "true",
            },
        )
        assert resp.status_code == 200, resp.text
        full_section = section_of(resp.json()["data"])
        shown = next(i for i in full_section["items"] if i["id"] == item["id"])
        assert shown["is_active"] is False
        cell = full_section["rows"][0]["cells"][item["id"]]
        assert cell["num"] == pytest.approx(4.3)


async def test_section_export_include_inactive_column() -> None:
    """导出默认只含启用列；include_inactive=true 带出停用列（表头标「（停用）」+历史值）。"""
    async with _client(MANAGE | ENTER | EXPORT) as (ac, _):
        product = await _mk_product(ac)
        section = await _mk_section(ac, product["id"])
        item = await _mk_item(ac, section["id"], name_cn="旧标准")
        batch = await _mk_batch(ac, section["id"], batch_no="DT2501001")
        resp = await ac.put(
            f"/api/v1/qa/apr/batches/{batch['id']}/values",
            json={"values": [{"item_id": item["id"], "value_num": 4.3}]},
        )
        assert resp.status_code == 200, resp.text
        # 未锁定年度有值时允许停用
        resp = await ac.patch(
            f"/api/v1/qa/apr/items/{item['id']}", json={"is_active": False}
        )
        assert resp.status_code == 200, resp.text

        def headers_of(content: bytes) -> list[Any]:
            wb = openpyxl.load_workbook(io.BytesIO(content))
            ws = wb[wb.sheetnames[0]]
            return [cell.value for cell in next(ws.iter_rows(min_row=2, max_row=2))]

        resp = await ac.get(
            f"/api/v1/qa/apr/sections/{section['id']}/export", params={"year": 2025}
        )
        assert resp.status_code == 200, resp.text
        assert all("旧标准" not in str(h) for h in headers_of(resp.content))

        resp = await ac.get(
            f"/api/v1/qa/apr/sections/{section['id']}/export",
            params={"year": 2025, "include_inactive": "true"},
        )
        assert resp.status_code == 200, resp.text
        headers = headers_of(resp.content)
        assert any("旧标准" in str(h) and "停用" in str(h) for h in headers)
        # 停用列的历史值随导出带出
        wb = openpyxl.load_workbook(io.BytesIO(resp.content))
        ws = wb[wb.sheetnames[0]]
        assert 4.3 in [cell.value for cell in next(ws.iter_rows(min_row=4, max_row=4))]


async def test_locked_year_trend_works_for_deleted_column() -> None:
    """锁定年度里被删掉的无值列：冻结视图仍展示，趋势按快照返回而不是 404。"""
    async with _client(MANAGE | ENTER | LOCK) as (ac, _):
        product = await _mk_product(ac)
        section = await _mk_section(ac, product["id"])
        ghost = await _mk_item(ac, section["id"], name_cn="无值趋势列")
        keeper = await _mk_item(ac, section["id"], name_cn="有值列")
        batch = await _mk_batch(ac, section["id"], year=2025)
        resp = await ac.put(
            f"/api/v1/qa/apr/batches/{batch['id']}/values",
            json={"values": [{"item_id": keeper["id"], "value_num": 4.3}]},
        )
        assert resp.status_code == 200, resp.text
        resp = await ac.post(
            f"/api/v1/qa/apr/annual-reviews/{product['id']}/2025/lock"
        )
        assert resp.status_code == 200, resp.text
        # 无值列可以硬删；快照里仍保留，冻结视图继续展示
        resp = await ac.delete(f"/api/v1/qa/apr/items/{ghost['id']}")
        assert resp.status_code == 200, resp.text
        resp = await ac.get(
            "/api/v1/qa/apr/summary",
            params={"product_id": product["id"], "year": 2025},
        )
        names = [i["name_cn"] for i in resp.json()["data"]["sections"][0]["items"]]
        assert "无值趋势列" in names
        # 指定锁定年度：按快照返回空点集，而不是 404
        resp = await ac.get(
            "/api/v1/qa/apr/trends",
            params={"item_id": ghost["id"], "year": 2025},
        )
        assert resp.status_code == 200, resp.text
        data = resp.json()["data"]
        assert data["item"]["name_cn"] == "无值趋势列"
        assert data["categories"] == []
        # 跨年趋势（实时模板）已删除列仍 404
        resp = await ac.get("/api/v1/qa/apr/trends", params={"item_id": ghost["id"]})
        assert resp.status_code == 404


async def test_inactive_item_count_follows_effective_config() -> None:
    """停用列计数按生效配置：锁定年度取快照（锁定前停用、锁定后启用仍计数），解锁后取实时。"""
    async with _client(MANAGE | ENTER | LOCK) as (ac, _):
        product = await _mk_product(ac)
        section = await _mk_section(ac, product["id"])
        legacy = await _mk_item(ac, section["id"], name_cn="锁定前停用")
        live = await _mk_item(ac, section["id"], name_cn="在用列")
        # 锁定前停用 old 列；锁定时快照记录 is_active=false
        resp = await ac.patch(
            f"/api/v1/qa/apr/items/{legacy['id']}", json={"is_active": False}
        )
        assert resp.status_code == 200, resp.text
        batch = await _mk_batch(ac, section["id"], year=2025)
        resp = await ac.put(
            f"/api/v1/qa/apr/batches/{batch['id']}/values",
            json={"values": [{"item_id": live["id"], "value_num": 4.3}]},
        )
        assert resp.status_code == 200, resp.text
        resp = await ac.post(
            f"/api/v1/qa/apr/annual-reviews/{product['id']}/2025/lock"
        )
        assert resp.status_code == 200, resp.text
        # 锁定后重新启用：实时配置已无停用列，但快照里仍停用
        resp = await ac.patch(
            f"/api/v1/qa/apr/items/{legacy['id']}", json={"is_active": True}
        )
        assert resp.status_code == 200, resp.text

        resp = await ac.get(
            "/api/v1/qa/apr/summary",
            params={"product_id": product["id"], "year": 2025},
        )
        data = resp.json()["data"]
        assert data["inactive_item_count"] == 1
        assert [i["name_cn"] for i in data["sections"][0]["items"]] == ["在用列"]
        # 含停用列视图按快照带出
        resp = await ac.get(
            "/api/v1/qa/apr/summary",
            params={
                "product_id": product["id"],
                "year": 2025,
                "include_inactive": "true",
            },
        )
        items = resp.json()["data"]["sections"][0]["items"]
        assert {i["name_cn"] for i in items} == {"锁定前停用", "在用列"}
        assert next(i for i in items if i["name_cn"] == "锁定前停用")["is_active"] is False
        # 解锁后按实时配置：该列已启用，计数归零
        resp = await ac.post(
            f"/api/v1/qa/apr/annual-reviews/{product['id']}/2025/unlock"
        )
        assert resp.status_code == 200, resp.text
        resp = await ac.get(
            "/api/v1/qa/apr/summary",
            params={"product_id": product["id"], "year": 2025},
        )
        assert resp.json()["data"]["inactive_item_count"] == 0


# ───────────────────────── 多值字段（同组多行） ─────────────────────────


async def test_multi_value_item_create_and_shared_config() -> None:
    """建多值字段一次生成 N 行同组列：共享配置一致、标签有序、排序相邻。"""
    async with _client(MANAGE) as (ac, _):
        product = await _mk_product(ac)
        section = await _mk_section(ac, product["id"])
        resp = await ac.post(
            "/api/v1/qa/apr/items",
            json={
                "section_id": section["id"],
                "name_cn": "培养温度",
                "category": "cpp",
                "unit": "℃",
                "spec_text": "27.0±1.0℃",
                "spec_min": 26.0,
                "spec_max": 28.0,
                "series_labels": ["最低", "最高"],
                "required": True,
            },
        )
        assert resp.status_code == 201, resp.text
        anchor = resp.json()["data"]
        group_id = anchor["series_group_id"]
        assert group_id and anchor["series_label"] == "最低"

        resp = await ac.get(
            "/api/v1/qa/apr/sections", params={"product_id": product["id"]}
        )
        items = resp.json()["data"][0]["items"]
        members = [item for item in items if item["series_group_id"] == group_id]
        assert [item["series_label"] for item in members] == ["最低", "最高"]
        assert all(
            item["name_cn"] == "培养温度"
            and item["spec_min"] == 26.0
            and item["spec_max"] == 28.0
            and item["unit"] == "℃"
            and item["required"] is True
            for item in members
        )
        assert members[1]["sort_order"] == members[0]["sort_order"] + 10
        assert len({item["code"] for item in members}) == 2

        single = await _mk_item(ac, section["id"], name_cn="pH")
        assert single["series_group_id"] is None
        assert single["series_label"] is None

        for payload in (
            {"name_cn": "文字多值", "value_type": "text", "series_labels": ["A", "B"]},
            {"name_cn": "只有一个", "series_labels": ["唯一"]},
            {"name_cn": "重名", "series_labels": ["A", "A"]},
        ):
            resp = await ac.post(
                "/api/v1/qa/apr/items",
                json={"section_id": section["id"], **payload},
            )
            assert resp.status_code == 422, resp.text


async def test_multi_value_trend_and_summary_merge() -> None:
    """多值字段趋势出 N 条序列、统计合并；汇总同一份统计挂到每个成员。"""
    async with _client(MANAGE | ENTER) as (ac, _):
        product = await _mk_product(ac)
        section = await _mk_section(ac, product["id"], data_kind="production")
        spec = {
            "name_cn": "培养温度",
            "category": "cpp",
            "unit": "℃",
            "spec_text": "26-28℃",
            "spec_min": 26.0,
            "spec_max": 28.0,
            "oot_min": 26.5,
            "oot_max": 27.5,
            "series_labels": ["最低", "最高"],
        }
        anchor = await _mk_item(ac, section["id"], **spec)
        resp = await ac.get(
            "/api/v1/qa/apr/sections", params={"product_id": product["id"]}
        )
        items = resp.json()["data"][0]["items"]
        low, high = [
            item for item in items if item["series_group_id"] == anchor["series_group_id"]
        ]
        b1 = await _mk_batch(ac, section["id"], batch_no="MV250101", seq=1)
        b2 = await _mk_batch(ac, section["id"], batch_no="MV250102", seq=2)
        for batch, low_value, high_value in (
            (b1, 26.6, 27.6),
            (b2, 25.9, 27.4),
        ):
            resp = await ac.put(
                f"/api/v1/qa/apr/batches/{batch['id']}/values",
                json={
                    "values": [
                        {"item_id": low["id"], "value_num": low_value},
                        {"item_id": high["id"], "value_num": high_value},
                    ]
                },
            )
            assert resp.status_code == 200, resp.text

        resp = await ac.get(
            "/api/v1/qa/apr/trends",
            params={"item_id": low["id"], "year": 2025},
        )
        assert resp.status_code == 200, resp.text
        data = resp.json()["data"]
        assert [entry["label"] for entry in data["series"]] == ["最低", "最高"]
        assert len(data["categories"]) == 2
        assert all(len(entry["points"]) == 2 for entry in data["series"])
        assert data["stats"]["count"] == 4
        assert data["stats"]["batch_count"] == 2
        assert data["stats"]["mean"] == pytest.approx((26.6 + 27.6 + 25.9 + 27.4) / 4)
        assert [point["status"] for point in data["series"][0]["points"]] == [
            "normal",
            "oos",
        ]
        assert [point["status"] for point in data["series"][1]["points"]] == [
            "oot",
            "normal",
        ]

        resp = await ac.get(
            "/api/v1/qa/apr/summary",
            params={"product_id": product["id"], "year": 2025},
        )
        payload = resp.json()["data"]["sections"][0]
        low_stats = payload["column_stats"][low["id"]]
        high_stats = payload["column_stats"][high["id"]]
        assert low_stats == high_stats
        assert low_stats["count"] == 4
        assert low_stats["batch_count"] == 2
        row1 = payload["rows"][0]
        assert row1["cells"][low["id"]]["status"] == "normal"
        assert row1["cells"][high["id"]]["status"] == "oot"
        assert resp.json()["data"]["inactive_item_count"] == 0


async def test_multi_value_update_reconcile_and_guards() -> None:
    """series 对账：改名/追加/删除无值成员/有值成员拒绝/退化单值/跨组 id 拒绝。"""
    async with _client(MANAGE | ENTER) as (ac, _):
        product = await _mk_product(ac)
        section = await _mk_section(ac, product["id"], data_kind="production")
        anchor = await _mk_item(
            ac,
            section["id"],
            name_cn="培养温度",
            category="cpp",
            spec_min=26.0,
            spec_max=28.0,
            series_labels=["最低", "最高"],
        )
        resp = await ac.get(
            "/api/v1/qa/apr/sections", params={"product_id": product["id"]}
        )
        items = resp.json()["data"][0]["items"]
        low, high = [
            item for item in items if item["series_group_id"] == anchor["series_group_id"]
        ]
        batch = await _mk_batch(ac, section["id"])
        resp = await ac.put(
            f"/api/v1/qa/apr/batches/{batch['id']}/values",
            json={"values": [{"item_id": high["id"], "value_num": 27.2}]},
        )
        assert resp.status_code == 200, resp.text

        # 改名 + 共享字段同步整组
        resp = await ac.patch(
            f"/api/v1/qa/apr/items/{low['id']}",
            json={
                "name_cn": "培养温度X",
                "unit": "K",
                "series": [
                    {"id": low["id"], "label": "低"},
                    {"id": high["id"], "label": "高"},
                ],
            },
        )
        assert resp.status_code == 200, resp.text
        resp = await ac.get(
            "/api/v1/qa/apr/sections", params={"product_id": product["id"]}
        )
        members = [
            item
            for item in resp.json()["data"][0]["items"]
            if item["series_group_id"] == anchor["series_group_id"]
        ]
        assert [item["series_label"] for item in members] == ["低", "高"]
        assert all(item["name_cn"] == "培养温度X" and item["unit"] == "K" for item in members)

        # 追加取值
        resp = await ac.patch(
            f"/api/v1/qa/apr/items/{low['id']}",
            json={
                "series": [
                    {"id": low["id"], "label": "低"},
                    {"id": high["id"], "label": "高"},
                    {"label": "平均"},
                ]
            },
        )
        assert resp.status_code == 200, resp.text
        resp = await ac.get(
            "/api/v1/qa/apr/sections", params={"product_id": product["id"]}
        )
        members = [
            item
            for item in resp.json()["data"][0]["items"]
            if item["series_group_id"] == anchor["series_group_id"]
        ]
        assert [item["series_label"] for item in members] == ["低", "高", "平均"]
        average = members[2]

        # 删除无值成员
        resp = await ac.patch(
            f"/api/v1/qa/apr/items/{low['id']}",
            json={
                "series": [
                    {"id": low["id"], "label": "低"},
                    {"id": high["id"], "label": "高"},
                ]
            },
        )
        assert resp.status_code == 200, resp.text
        resp = await ac.get(
            "/api/v1/qa/apr/sections", params={"product_id": product["id"]}
        )
        member_ids = {
            item["id"]
            for item in resp.json()["data"][0]["items"]
            if item["series_group_id"] == anchor["series_group_id"]
        }
        assert average["id"] not in member_ids

        # 删除有值成员 → 422
        resp = await ac.patch(
            f"/api/v1/qa/apr/items/{low['id']}",
            json={"series": [{"id": low["id"], "label": "低"}]},
        )
        assert resp.status_code == 422, resp.text
        assert "已录入数据" in resp.json()["message"]

        # 删掉无值的低值、只留高值 → 退化为单值，高值数据保留
        resp = await ac.patch(
            f"/api/v1/qa/apr/items/{low['id']}",
            json={"series": [{"id": high["id"], "label": "高"}]},
        )
        assert resp.status_code == 200, resp.text
        single = resp.json()["data"]
        assert single["id"] == high["id"]
        assert single["series_group_id"] is None
        assert single["series_label"] is None
        resp = await ac.get(f"/api/v1/qa/apr/batches/{batch['id']}/values")
        assert resp.json()["data"]["values"][0]["value_num"] == pytest.approx(27.2)

        # 跨组 id 拒绝
        other = await _mk_item(
            ac,
            section["id"],
            name_cn="另一组",
            category="cpp",
            series_labels=["A", "B"],
        )
        resp = await ac.get(
            "/api/v1/qa/apr/sections", params={"product_id": product["id"]}
        )
        other_members = [
            item
            for item in resp.json()["data"][0]["items"]
            if item["series_group_id"] == other["series_group_id"]
        ]
        resp = await ac.patch(
            f"/api/v1/qa/apr/items/{high['id']}",
            json={
                "series": [
                    {"id": other_members[0]["id"], "label": "X"},
                    {"id": other_members[1]["id"], "label": "Y"},
                ]
            },
        )
        assert resp.status_code == 422, resp.text


async def test_multi_value_reorder_delete_and_copy() -> None:
    """整组重排必须相邻；删除整组按有无值停用/软删；复制段生成新 group id。"""
    async with _client(MANAGE | ENTER) as (ac, _):
        product = await _mk_product(ac)
        section = await _mk_section(ac, product["id"], data_kind="production")
        anchor = await _mk_item(
            ac,
            section["id"],
            name_cn="培养温度",
            category="cpp",
            spec_min=26.0,
            spec_max=28.0,
            series_labels=["最低", "最高"],
        )
        single = await _mk_item(ac, section["id"], name_cn="pH")
        resp = await ac.get(
            "/api/v1/qa/apr/sections", params={"product_id": product["id"]}
        )
        items = resp.json()["data"][0]["items"]
        low, high = [
            item for item in items if item["series_group_id"] == anchor["series_group_id"]
        ]
        # 拆开同组 → 422
        resp = await ac.put(
            f"/api/v1/qa/apr/sections/{section['id']}/items/order",
            json={"item_ids": [low["id"], single["id"], high["id"]]},
        )
        assert resp.status_code == 422, resp.text
        # 相邻 → 200
        resp = await ac.put(
            f"/api/v1/qa/apr/sections/{section['id']}/items/order",
            json={"item_ids": [low["id"], high["id"], single["id"]]},
        )
        assert resp.status_code == 200, resp.text

        # 复制段：新段里的组是新 group id，取值名/顺序保留
        target = await _mk_product(ac, name="复制目标")
        resp = await ac.post(
            f"/api/v1/qa/apr/sections/{section['id']}/copy",
            json={"product_id": target["id"], "name": "复制段"},
        )
        assert resp.status_code == 201, resp.text
        resp = await ac.get(
            "/api/v1/qa/apr/sections", params={"product_id": target["id"]}
        )
        copied = resp.json()["data"][0]["items"]
        copied_group = {
            item["series_group_id"]
            for item in copied
            if item["name_cn"] == "培养温度"
        }
        assert copied_group and anchor["series_group_id"] not in copied_group
        labels = [
            item["series_label"]
            for item in copied
            if item["series_group_id"] in copied_group
        ]
        assert labels == ["最低", "最高"]

        # 有值删除 → 整组停用
        batch = await _mk_batch(ac, section["id"])
        resp = await ac.put(
            f"/api/v1/qa/apr/batches/{batch['id']}/values",
            json={"values": [{"item_id": low["id"], "value_num": 26.8}]},
        )
        assert resp.status_code == 200, resp.text
        resp = await ac.delete(f"/api/v1/qa/apr/items/{low['id']}")
        assert resp.status_code == 200, resp.text
        assert resp.json()["data"]["is_active"] is False
        resp = await ac.get(
            "/api/v1/qa/apr/sections", params={"product_id": product["id"]}
        )
        inactive = [
            item
            for item in resp.json()["data"][0]["items"]
            if item["series_group_id"] == anchor["series_group_id"]
        ]
        assert len(inactive) == 2
        assert all(item["is_active"] is False for item in inactive)

        # 无值删除 → 整组软删
        empty = await _mk_item(
            ac,
            section["id"],
            name_cn="空组",
            category="cpp",
            series_labels=["A", "B"],
        )
        resp = await ac.delete(f"/api/v1/qa/apr/items/{empty['id']}")
        assert resp.status_code == 200, resp.text
        resp = await ac.get(
            "/api/v1/qa/apr/sections", params={"product_id": product["id"]}
        )
        assert not any(
            item["series_group_id"] == empty["series_group_id"]
            for item in resp.json()["data"][0]["items"]
        )


async def test_multi_value_lock_snapshot_keeps_old_labels() -> None:
    """锁定年度按快照保留多值字段的字名/取值名；解锁/跨年走实时配置。"""
    async with _client(MANAGE | ENTER | LOCK) as (ac, _):
        product = await _mk_product(ac)
        section = await _mk_section(ac, product["id"], data_kind="production")
        anchor = await _mk_item(
            ac,
            section["id"],
            name_cn="培养温度",
            category="cpp",
            spec_min=26.0,
            spec_max=28.0,
            series_labels=["最低", "最高"],
        )
        resp = await ac.get(
            "/api/v1/qa/apr/sections", params={"product_id": product["id"]}
        )
        items = resp.json()["data"][0]["items"]
        low, high = [
            item for item in items if item["series_group_id"] == anchor["series_group_id"]
        ]
        batch = await _mk_batch(ac, section["id"], year=2025)
        resp = await ac.put(
            f"/api/v1/qa/apr/batches/{batch['id']}/values",
            json={
                "values": [
                    {"item_id": low["id"], "value_num": 26.8},
                    {"item_id": high["id"], "value_num": 27.2},
                ]
            },
        )
        assert resp.status_code == 200, resp.text
        resp = await ac.post(
            f"/api/v1/qa/apr/annual-reviews/{product['id']}/2025/lock"
        )
        assert resp.status_code == 200, resp.text

        # 锁定后改实时配置的字名/取值名
        resp = await ac.patch(
            f"/api/v1/qa/apr/items/{low['id']}",
            json={
                "name_cn": "培养温度新",
                "series": [
                    {"id": low["id"], "label": "最低X"},
                    {"id": high["id"], "label": "最高X"},
                ],
            },
        )
        assert resp.status_code == 200, resp.text

        # 指定锁定年度：按快照的老字名/标签
        resp = await ac.get(
            "/api/v1/qa/apr/trends",
            params={"item_id": low["id"], "year": 2025},
        )
        assert resp.status_code == 200, resp.text
        data = resp.json()["data"]
        assert data["item"]["name_cn"] == "培养温度"
        assert [entry["label"] for entry in data["series"]] == ["最低", "最高"]

        resp = await ac.get(
            "/api/v1/qa/apr/summary",
            params={"product_id": product["id"], "year": 2025},
        )
        items = resp.json()["data"]["sections"][0]["items"]
        snapshot_members = [
            item for item in items if item["series_group_id"] == anchor["series_group_id"]
        ]
        assert [item["series_label"] for item in snapshot_members] == ["最低", "最高"]
        assert all(item["name_cn"] == "培养温度" for item in snapshot_members)

        # 跨年（实时）：新字名/新标签
        resp = await ac.get(
            "/api/v1/qa/apr/trends", params={"item_id": low["id"]}
        )
        assert resp.status_code == 200, resp.text
        data = resp.json()["data"]
        assert data["item"]["name_cn"] == "培养温度新"
        assert [entry["label"] for entry in data["series"]] == ["最低X", "最高X"]


async def test_multi_value_swap_labels() -> None:
    """同组两个取值名对调：两段式改名不撞唯一索引 uq_qa_apr_items_series_label。

    唯一索引是语句级校验，直接按 id 逐条 UPDATE 会让第一条改名撞上另一行
    当前占用的标签（500）。这里断言对调能成功、标签真的换过来。
    """
    async with _client(MANAGE) as (ac, _):
        product = await _mk_product(ac)
        section = await _mk_section(ac, product["id"])
        anchor = await _mk_item(
            ac,
            section["id"],
            name_cn="培养温度",
            category="cpp",
            series_labels=["最低", "最高"],
        )
        resp = await ac.get(
            "/api/v1/qa/apr/sections", params={"product_id": product["id"]}
        )
        items = resp.json()["data"][0]["items"]
        low, high = [
            item
            for item in items
            if item["series_group_id"] == anchor["series_group_id"]
        ]

        resp = await ac.patch(
            f"/api/v1/qa/apr/items/{low['id']}",
            json={
                "series": [
                    {"id": low["id"], "label": "最高"},
                    {"id": high["id"], "label": "最低"},
                ]
            },
        )
        assert resp.status_code == 200, resp.text

        resp = await ac.get(
            "/api/v1/qa/apr/sections", params={"product_id": product["id"]}
        )
        members = [
            item
            for item in resp.json()["data"][0]["items"]
            if item["series_group_id"] == anchor["series_group_id"]
        ]
        assert [item["series_label"] for item in members] == ["最高", "最低"]


async def test_single_value_item_converted_to_multi_value() -> None:
    """单值列在编辑里切成多值：原列成为第一个取值，已录入的数据和列位置都跟着原列。

    前端切换时发 series=[{id: 原列, label}, {label: 新取值}]。原列的
    series_group_id 还是空，两段式改名若先把取值名腾成临时值而没先入组，
    会撞 ck_qa_apr_items_series_pair（有取值名无分组）直接 500。
    """
    async with _client(MANAGE | ENTER) as (ac, _):
        product = await _mk_product(ac)
        section = await _mk_section(ac, product["id"], data_kind="production")
        origin = await _mk_item(
            ac,
            section["id"],
            name_cn="培养温度",
            category="cpp",
            spec_min=26.0,
            spec_max=28.0,
            oot_min=None,
            oot_max=None,
        )
        neighbor = await _mk_item(ac, section["id"], name_cn="pH")
        batch = await _mk_batch(ac, section["id"])
        resp = await ac.put(
            f"/api/v1/qa/apr/batches/{batch['id']}/values",
            json={"values": [{"item_id": origin["id"], "value_num": 27.2}]},
        )
        assert resp.status_code == 200, resp.text

        resp = await ac.patch(
            f"/api/v1/qa/apr/items/{origin['id']}",
            json={
                "series": [
                    {"id": origin["id"], "label": "最低"},
                    {"label": "最高"},
                ]
            },
        )
        assert resp.status_code == 200, resp.text
        group_id = resp.json()["data"]["series_group_id"]
        assert group_id

        resp = await ac.get(
            "/api/v1/qa/apr/sections", params={"product_id": product["id"]}
        )
        items = resp.json()["data"][0]["items"]
        members = [item for item in items if item["series_group_id"] == group_id]
        assert len(members) == 2
        assert members[0]["id"] == origin["id"]
        assert [item["series_label"] for item in members] == ["最低", "最高"]
        assert all(item["name_cn"] == "培养温度" for item in members)
        # 整组仍站在原列的位置上，后面的列顺延、不被插队
        assert max(item["sort_order"] for item in members) < next(
            item["sort_order"] for item in items if item["id"] == neighbor["id"]
        )
        # 原列的数据跟着原列走
        resp = await ac.get(f"/api/v1/qa/apr/batches/{batch['id']}/values")
        values = resp.json()["data"]["values"]
        assert [(entry["item_id"], entry["value_num"]) for entry in values] == [
            (origin["id"], pytest.approx(27.2))
        ]


async def test_sort_order_rejects_landing_inside_multi_value_group() -> None:
    """显式列顺序落在多值字段的取值之间时拒绝：成员必须始终相邻。

    前端按相邻成员成组渲染、导出按相邻合并表头，插进中间会把一个字段拆成
    两半（列头只剩字段名、取值名丢掉）。新建和编辑两条路径都要拦。
    """
    async with _client(MANAGE) as (ac, _):
        product = await _mk_product(ac)
        section = await _mk_section(ac, product["id"])
        anchor = await _mk_item(
            ac,
            section["id"],
            name_cn="培养温度",
            category="cpp",
            series_labels=["最低", "最高"],
        )
        # 该组占 10/20，插在中间的 15 应被拒绝
        resp = await ac.post(
            "/api/v1/qa/apr/items",
            json={
                "section_id": section["id"],
                "name_cn": "插队列",
                "category": "test",
                "sort_order": 15,
            },
        )
        assert resp.status_code == 422, resp.text
        assert "取值之间" in resp.json()["message"]

        # 排到组之后（> 最后一个取值）允许
        created = await _mk_item(
            ac, section["id"], name_cn="插队列", category="test", sort_order=30
        )
        # 编辑路径同样拦：把已有列改回 15
        resp = await ac.patch(
            f"/api/v1/qa/apr/items/{created['id']}", json={"sort_order": 15}
        )
        assert resp.status_code == 422, resp.text
        assert "取值之间" in resp.json()["message"]

        resp = await ac.get(
            "/api/v1/qa/apr/sections", params={"product_id": product["id"]}
        )
        items = resp.json()["data"][0]["items"]
        ids = [item["id"] for item in items]
        member_ids = [
            item["id"]
            for item in items
            if item["series_group_id"] == anchor["series_group_id"]
        ]
        assert ids.index(member_ids[1]) == ids.index(member_ids[0]) + 1


# ───────────────────────── 同分组内列名唯一 ─────────────────────────


async def test_item_same_name_ungrouped_rejected() -> None:
    """同一模板段内两个无分组列不能同名：第二个 409，并指明是未分组列撞名。"""
    async with _client(MANAGE) as (ac, _):
        product = await _mk_product(ac)
        section = await _mk_section(ac, product["id"])
        await _mk_item(ac, section["id"], name_cn="温度")
        resp = await ac.post(
            "/api/v1/qa/apr/items",
            json={"section_id": section["id"], "name_cn": "温度"},
        )
        assert resp.status_code == 409, resp.text
        assert "未分组的列里已有同名列「温度」" in resp.json()["message"]


async def test_item_same_name_in_same_group_rejected() -> None:
    """同一模板段内同一表头分组下不能有同名列：第二个 409，并带上分组名。"""
    async with _client(MANAGE) as (ac, _):
        product = await _mk_product(ac)
        section = await _mk_section(ac, product["id"])
        await _mk_item(ac, section["id"], name_cn="温度", group_name="解吸")
        resp = await ac.post(
            "/api/v1/qa/apr/items",
            json={"section_id": section["id"], "name_cn": "温度", "group_name": "解吸"},
        )
        assert resp.status_code == 409, resp.text
        assert "分组「解吸」下已有同名列「温度」" in resp.json()["message"]


async def test_item_same_name_in_other_group_allowed() -> None:
    """不同表头分组下可以同名：跨分组再建同名列 201，各归各的列。"""
    async with _client(MANAGE) as (ac, _):
        product = await _mk_product(ac)
        section = await _mk_section(ac, product["id"])
        await _mk_item(ac, section["id"], name_cn="温度", group_name="解吸")
        other = await _mk_item(ac, section["id"], name_cn="温度", group_name="脱钙")
        assert other["group_name"] == "脱钙"


async def test_item_same_name_as_multi_value_field_rejected() -> None:
    """多值字段按一个字段算：同分组下不能再建一个同名的单值列（409）。"""
    async with _client(MANAGE) as (ac, _):
        product = await _mk_product(ac)
        section = await _mk_section(ac, product["id"], data_kind="production")
        await _mk_item(
            ac,
            section["id"],
            name_cn="培养温度",
            category="cpp",
            group_name="发酵",
            series_labels=["最低", "最高"],
        )
        resp = await ac.post(
            "/api/v1/qa/apr/items",
            json={"section_id": section["id"], "name_cn": "培养温度", "group_name": "发酵"},
        )
        assert resp.status_code == 409, resp.text


async def test_item_rename_into_same_group_name_rejected() -> None:
    """编辑列定义把名称改成同分组已有的列名 → 409，提示带分组名。"""
    async with _client(MANAGE) as (ac, _):
        product = await _mk_product(ac)
        section = await _mk_section(ac, product["id"])
        await _mk_item(ac, section["id"], name_cn="温度", group_name="解吸")
        other = await _mk_item(ac, section["id"], name_cn="时间", group_name="解吸")
        resp = await ac.patch(
            f"/api/v1/qa/apr/items/{other['id']}", json={"name_cn": "温度"}
        )
        assert resp.status_code == 409, resp.text
        assert "分组「解吸」下已有同名列「温度」" in resp.json()["message"]


async def test_item_move_into_group_with_same_name_rejected() -> None:
    """只改表头分组、名称不动，落进已有同名列的分组 → 409。"""
    async with _client(MANAGE) as (ac, _):
        product = await _mk_product(ac)
        section = await _mk_section(ac, product["id"])
        await _mk_item(ac, section["id"], name_cn="温度", group_name="解吸")
        await _mk_item(ac, section["id"], name_cn="温度", group_name="脱钙")
        moving = await _mk_item(ac, section["id"], name_cn="温度", group_name="浓缩")
        resp = await ac.patch(
            f"/api/v1/qa/apr/items/{moving['id']}", json={"group_name": "脱钙"}
        )
        assert resp.status_code == 409, resp.text
        assert "分组「脱钙」下已有同名列「温度」" in resp.json()["message"]


async def test_item_resave_own_name_allowed() -> None:
    """保存时原样重传自己的名称（前端每次都带）不能被自己绊成 409。"""
    async with _client(MANAGE) as (ac, _):
        product = await _mk_product(ac)
        section = await _mk_section(ac, product["id"])
        item = await _mk_item(ac, section["id"], name_cn="温度", group_name="解吸")
        resp = await ac.patch(
            f"/api/v1/qa/apr/items/{item['id']}",
            json={"name_cn": "温度", "group_name": "解吸", "unit": "℃"},
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["data"]["unit"] == "℃"


async def test_item_inactive_name_can_be_reused() -> None:
    """停用列不占名：同分组停用一个列后，可以重建一个同名的新列。"""
    async with _client(MANAGE) as (ac, _):
        product = await _mk_product(ac)
        section = await _mk_section(ac, product["id"])
        old = await _mk_item(ac, section["id"], name_cn="温度", group_name="解吸")
        resp = await ac.patch(
            f"/api/v1/qa/apr/items/{old['id']}", json={"is_active": False}
        )
        assert resp.status_code == 200, resp.text
        await _mk_item(ac, section["id"], name_cn="温度", group_name="解吸")


async def test_item_reactivate_with_name_conflict_rejected() -> None:
    """重新启用一列，名称已被同分组的新列占用 → 409。"""
    async with _client(MANAGE) as (ac, _):
        product = await _mk_product(ac)
        section = await _mk_section(ac, product["id"])
        old = await _mk_item(ac, section["id"], name_cn="温度", group_name="解吸")
        resp = await ac.patch(
            f"/api/v1/qa/apr/items/{old['id']}", json={"is_active": False}
        )
        assert resp.status_code == 200, resp.text
        await _mk_item(ac, section["id"], name_cn="温度", group_name="解吸")
        resp = await ac.patch(
            f"/api/v1/qa/apr/items/{old['id']}", json={"is_active": True}
        )
        assert resp.status_code == 409, resp.text
        assert "分组「解吸」下已有同名列「温度」" in resp.json()["message"]


async def test_multi_value_resave_same_name_allowed() -> None:
    """编辑多值字段时原样重传名称：成员共用名称不算冲突，保存成功。"""
    async with _client(MANAGE) as (ac, _):
        product = await _mk_product(ac)
        section = await _mk_section(ac, product["id"], data_kind="production")
        field = await _mk_item(
            ac,
            section["id"],
            name_cn="培养温度",
            category="cpp",
            group_name="发酵",
            series_labels=["最低", "最高"],
        )
        resp = await ac.patch(
            f"/api/v1/qa/apr/items/{field['id']}",
            json={"name_cn": "培养温度", "unit": "℃"},
        )
        assert resp.status_code == 200, resp.text


# ───────────────────────── 显示名判重（与 Excel 导入同一口径）─────────────────────────


async def test_item_display_name_collision_with_single_value_rejected() -> None:
    """同组单值列的显示名撞上多值字段某取值的显示名 → 409。"""
    async with _client(MANAGE) as (ac, _):
        product = await _mk_product(ac)
        section = await _mk_section(ac, product["id"], data_kind="production")
        await _mk_item(
            ac,
            section["id"],
            name_cn="培养温度",
            category="cpp",
            group_name="发酵",
            series_labels=["最低", "最高"],
        )
        resp = await ac.post(
            "/api/v1/qa/apr/items",
            json={
                "section_id": section["id"],
                "name_cn": "培养温度（最低）",
                "group_name": "发酵",
            },
        )
        assert resp.status_code == 409, resp.text
        assert "同名列「培养温度（最低）」" in resp.json()["message"]


async def test_item_multi_value_label_collides_with_existing_single_name() -> None:
    """新建多值字段的取值显示名撞上同组已有单值列 → 409。"""
    async with _client(MANAGE) as (ac, _):
        product = await _mk_product(ac)
        section = await _mk_section(ac, product["id"], data_kind="production")
        await _mk_item(
            ac,
            section["id"],
            name_cn="培养温度（最低）",
            group_name="发酵",
        )
        resp = await ac.post(
            "/api/v1/qa/apr/items",
            json={
                "section_id": section["id"],
                "name_cn": "培养温度",
                "category": "cpp",
                "group_name": "发酵",
                "series_labels": ["最低", "最高"],
            },
        )
        assert resp.status_code == 409, resp.text
        assert "同名列「培养温度（最低）」" in resp.json()["message"]


async def test_item_nfkc_equivalent_name_rejected() -> None:
    """只差全角/半角的列名归一后同名 → 409（导入按 NFKC 匹配）。"""
    async with _client(MANAGE) as (ac, _):
        product = await _mk_product(ac)
        section = await _mk_section(ac, product["id"])
        await _mk_item(ac, section["id"], name_cn="温度（1）", group_name="解吸")
        resp = await ac.post(
            "/api/v1/qa/apr/items",
            json={
                "section_id": section["id"],
                "name_cn": "温度(1)",
                "group_name": "解吸",
            },
        )
        assert resp.status_code == 409, resp.text
        assert "同名列「温度(1)」" in resp.json()["message"]


async def test_item_nfkc_equivalent_group_rejected() -> None:
    """只差全角/半角的分组名归一后算同一分组，同名列仍被拒。"""
    async with _client(MANAGE) as (ac, _):
        product = await _mk_product(ac)
        section = await _mk_section(ac, product["id"])
        await _mk_item(ac, section["id"], name_cn="温度", group_name="解吸（A）")
        resp = await ac.post(
            "/api/v1/qa/apr/items",
            json={
                "section_id": section["id"],
                "name_cn": "温度",
                "group_name": "解吸(A)",
            },
        )
        assert resp.status_code == 409, resp.text


async def test_item_series_label_change_into_name_conflict_rejected() -> None:
    """改多值字段取值名，让成员显示名撞上同组单值列 → 409。"""
    async with _client(MANAGE) as (ac, _):
        product = await _mk_product(ac)
        section = await _mk_section(ac, product["id"], data_kind="production")
        await _mk_item(
            ac,
            section["id"],
            name_cn="培养温度（最低）",
            group_name="发酵",
        )
        field = await _mk_item(
            ac,
            section["id"],
            name_cn="培养温度",
            category="cpp",
            group_name="发酵",
            series_labels=["第1次", "第2次"],
        )
        resp = await ac.patch(
            f"/api/v1/qa/apr/items/{field['id']}",
            json={
                "series": [
                    {"id": field["id"], "label": "最低"},
                    {"label": "最高"},
                ]
            },
        )
        assert resp.status_code == 409, resp.text
        assert "同名列「培养温度（最低）」" in resp.json()["message"]


async def test_item_legacy_duplicate_other_fields_editable() -> None:
    """旧数据里同组同名的启用列：重传原名称改其它字段不会被新校验拦住。"""
    async with _client(MANAGE) as (ac, session):
        product = await _mk_product(ac)
        section = await _mk_section(ac, product["id"])
        item = await _mk_item(ac, section["id"], name_cn="温度", group_name="解吸")
        session.add(
            AprItem(
                section_id=UUID(section["id"]),
                code=f"LEG{uuid4().hex[:6]}",
                name_cn="温度",
                group_name="解吸",
                sort_order=999,
            )
        )
        await session.flush()
        resp = await ac.patch(
            f"/api/v1/qa/apr/items/{item['id']}",
            json={"name_cn": "温度", "group_name": "解吸", "unit": "℃"},
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["data"]["unit"] == "℃"
