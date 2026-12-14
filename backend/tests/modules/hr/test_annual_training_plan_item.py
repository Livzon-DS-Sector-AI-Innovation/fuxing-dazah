"""年度培训计划项 — 业务规则测试。

覆盖计划项的列表查询、批量更新（全量替换）等核心规则。
走 service 层（真实 DB 回滚）。
"""

import uuid
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import NotFoundException
from app.modules.hr.models import AnnualTrainingPlan
from app.modules.hr.schemas import (
    AnnualTrainingPlanCreate,
    AnnualTrainingPlanItemBatchUpdate,
    AnnualTrainingPlanItemCreate,
)
from app.modules.hr.service import (
    AnnualTrainingPlanItemService,
    AnnualTrainingPlanService,
)
from tests.modules.hr.conftest import _rand

# ── 辅助函数 ──

async def _make_plan(
    db: AsyncSession,
    *,
    year: int = 2025,
    department: str | None = None,
) -> AnnualTrainingPlan:
    """经 service 创建一个年度培训计划并返回。"""
    svc = AnnualTrainingPlanService(db)
    data = AnnualTrainingPlanCreate(
        year=year,
        department=department or _rand("ITEMPLAN"),
    )
    return await svc.create_plan(data)


# ═══════════════════════════════════════════════════════════════
# 查询
# ═══════════════════════════════════════════════════════════════

@pytest.mark.asyncio
async def test_list_items_empty(db_session: AsyncSession) -> None:
    """新建计划无明细项，列表为空。"""
    plan = await _make_plan(db_session)
    svc = AnnualTrainingPlanItemService(db_session)
    items = await svc.list_items(plan.id)
    assert items == []


# ═══════════════════════════════════════════════════════════════
# 批量更新
# ═══════════════════════════════════════════════════════════════

@pytest.mark.asyncio
async def test_batch_update_items(db_session: AsyncSession) -> None:
    """批量更新计划项：全量替换旧明细。"""
    plan = await _make_plan(db_session)
    svc = AnnualTrainingPlanItemService(db_session)

    items_data = [
        AnnualTrainingPlanItemCreate(content_and_textbook="GMP基础知识", month="1月"),
        AnnualTrainingPlanItemCreate(content_and_textbook="安全操作规范", month="3月"),
        AnnualTrainingPlanItemCreate(content_and_textbook="设备维护保养", month="6月"),
    ]
    batch = AnnualTrainingPlanItemBatchUpdate(items=items_data)
    results = await svc.batch_update_items(plan.id, batch)

    assert len(results) == 3
    # 验证 sort_order 按输入顺序从 0 递增
    for idx, item in enumerate(results):
        assert item.sort_order == idx
    assert results[0].content_and_textbook == "GMP基础知识"
    assert results[1].content_and_textbook == "安全操作规范"
    assert results[2].content_and_textbook == "设备维护保养"


@pytest.mark.asyncio
async def test_batch_update_items_replaces_existing(db_session: AsyncSession) -> None:
    """批量更新应删除旧明细，只保留新明细。"""
    plan = await _make_plan(db_session)
    svc = AnnualTrainingPlanItemService(db_session)

    # 第一次批量更新：3 项
    first_batch = AnnualTrainingPlanItemBatchUpdate(items=[
        AnnualTrainingPlanItemCreate(content_and_textbook="项目A"),
        AnnualTrainingPlanItemCreate(content_and_textbook="项目B"),
        AnnualTrainingPlanItemCreate(content_and_textbook="项目C"),
    ])
    await svc.batch_update_items(plan.id, first_batch)

    # 第二次批量更新：2 项（替换旧数据）
    second_batch = AnnualTrainingPlanItemBatchUpdate(items=[
        AnnualTrainingPlanItemCreate(content_and_textbook="项目X"),
        AnnualTrainingPlanItemCreate(content_and_textbook="项目Y"),
    ])
    results = await svc.batch_update_items(plan.id, second_batch)

    assert len(results) == 2
    assert results[0].content_and_textbook == "项目X"
    assert results[1].content_and_textbook == "项目Y"


@pytest.mark.asyncio
async def test_batch_update_items_empty_list(db_session: AsyncSession) -> None:
    """空明细列表批量更新：清空所有计划项。"""
    plan = await _make_plan(db_session)
    svc = AnnualTrainingPlanItemService(db_session)

    # 先添加一些项
    batch = AnnualTrainingPlanItemBatchUpdate(items=[
        AnnualTrainingPlanItemCreate(content_and_textbook="待清除项目"),
    ])
    await svc.batch_update_items(plan.id, batch)

    # 空列表替换
    empty_batch = AnnualTrainingPlanItemBatchUpdate(items=[])
    results = await svc.batch_update_items(plan.id, empty_batch)
    assert results == []


# ═══════════════════════════════════════════════════════════════
# 边界
# ═══════════════════════════════════════════════════════════════

@pytest.mark.asyncio
async def test_batch_update_items_nonexistent_plan_raises(db_session: AsyncSession) -> None:
    """对不存在的计划批量更新应抛 NotFoundException。"""
    svc = AnnualTrainingPlanItemService(db_session)
    batch = AnnualTrainingPlanItemBatchUpdate(items=[
        AnnualTrainingPlanItemCreate(content_and_textbook="孤立项"),
    ])
    with pytest.raises(NotFoundException):
        await svc.batch_update_items(uuid.uuid4(), batch)


# ═══════════════════════════════════════════════════════════════
# API 层
# ═══════════════════════════════════════════════════════════════

@pytest.mark.asyncio
async def test_api_get_plan_items(client: AsyncClient) -> None:
    """GET /api/v1/hr/annual-training-plans/{plan_id}/items 返回 200。"""
    dept = _rand("APIITEM")
    plan_resp = await client.post("/api/v1/hr/annual-training-plans", json={
        "year": 2025,
        "department": dept,
    })
    plan_id = plan_resp.json()["data"]["id"]

    resp = await client.get(f"/api/v1/hr/annual-training-plans/{plan_id}/items")
    assert resp.status_code == 200
    assert resp.json()["data"] == []


@pytest.mark.asyncio
async def test_api_batch_update_plan_items(client: AsyncClient) -> None:
    """PUT 批量更新计划项→GET 验证。"""
    dept = _rand("APIBATCH")
    plan_resp = await client.post("/api/v1/hr/annual-training-plans", json={
        "year": 2025,
        "department": dept,
    })
    plan_id = plan_resp.json()["data"]["id"]

    resp = await client.put(
        f"/api/v1/hr/annual-training-plans/{plan_id}/items/batch",
        json={
            "items": [
                {"content_and_textbook": "API项目1", "month": "1月"},
                {"content_and_textbook": "API项目2", "month": "3月"},
            ],
        },
    )
    assert resp.status_code == 200
    assert len(resp.json()["data"]) == 2

    # 验证列表
    list_resp = await client.get(f"/api/v1/hr/annual-training-plans/{plan_id}/items")
    assert list_resp.status_code == 200
    assert len(list_resp.json()["data"]) == 2


# ═══════════════════════════════════════════════════════════════
# API 层：修改单条明细（行内「编辑」）
# ═══════════════════════════════════════════════════════════════

async def _make_plan_and_item(
    client: AsyncClient,
    *,
    tag: str,
    item_data: dict[str, Any],
) -> tuple[str, str]:
    """经 API 建一个计划 + 一条明细，返回 (plan_id, item_id)。"""
    plan_resp = await client.post("/api/v1/hr/annual-training-plans", json={
        "year": 2025,
        "department": _rand(tag),
    })
    plan_id = plan_resp.json()["data"]["id"]
    item_resp = await client.post(
        f"/api/v1/hr/annual-training-plans/{plan_id}/items", json=item_data,
    )
    assert item_resp.status_code == 201, item_resp.text
    return plan_id, item_resp.json()["data"]["id"]


@pytest.mark.asyncio
async def test_api_update_plan_item(client: AsyncClient) -> None:
    """PUT 修改单条明细只改目标条目：改完列表仍是一条、内容是改后的。"""
    plan_id, item_id = await _make_plan_and_item(client, tag="APIEDIT", item_data={
        "month": "2026-03", "content_and_textbook": "GMP基础知识", "duration_hours": 2,
    })

    resp = await client.put(
        f"/api/v1/hr/annual-training-plans/{plan_id}/items/{item_id}",
        json={
            "month": "2026-04", "content_and_textbook": "GMP基础知识（修订）",
            "training_method": "面授", "assessment_method": "笔试",
            "confirm_date": "2026-04-15",
        },
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert data["month"] == "2026-04"
    assert data["content_and_textbook"] == "GMP基础知识（修订）"
    assert data["training_method"] == "面授"
    assert data["confirm_date"] == "2026-04-15"

    # 编辑是原地修改不是重建：还是同一条、没多出新行
    items = (await client.get(f"/api/v1/hr/annual-training-plans/{plan_id}/items")).json()["data"]
    assert len(items) == 1
    assert items[0]["id"] == item_id


@pytest.mark.asyncio
async def test_api_update_plan_item_clears_fields_with_null(client: AsyncClient) -> None:
    """编辑弹窗整行回传、清空的字段显式传 null：后端清空该字段，没回传的字段不动。"""
    plan_id, item_id = await _make_plan_and_item(client, tag="APICLEAR", item_data={
        "content_and_textbook": "安全操作规范", "training_method": "面授",
        "confirm_date": "2026-05-20", "remarks": "老备注",
    })

    resp = await client.put(
        f"/api/v1/hr/annual-training-plans/{plan_id}/items/{item_id}",
        json={
            "content_and_textbook": "安全操作规范",
            "training_method": None, "confirm_date": None,
        },
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert data["training_method"] is None
    assert data["confirm_date"] is None
    # 请求里没带 remarks：保持原值
    assert data["remarks"] == "老备注"


@pytest.mark.asyncio
async def test_api_update_plan_item_not_found(client: AsyncClient) -> None:
    """改不存在的明细、或明细不属于这个计划 → 404，且不误建新明细。"""
    plan_id, item_id = await _make_plan_and_item(client, tag="APIEDIT404", item_data={
        "content_and_textbook": "设备维护保养",
    })
    other_plan_resp = await client.post("/api/v1/hr/annual-training-plans", json={
        "year": 2025, "department": _rand("APIEDIT404B"),
    })
    other_plan_id = other_plan_resp.json()["data"]["id"]

    # 明细不存在
    resp = await client.put(
        f"/api/v1/hr/annual-training-plans/{plan_id}/items/{uuid.uuid4()}",
        json={"content_and_textbook": "孤儿项"},
    )
    assert resp.status_code == 404

    # 明细挂在别的计划下：plan_id 对不上也 404
    resp = await client.put(
        f"/api/v1/hr/annual-training-plans/{other_plan_id}/items/{item_id}",
        json={"content_and_textbook": "串计划项"},
    )
    assert resp.status_code == 404

    # 两个计划都没有被误建出新明细
    assert len((await client.get(f"/api/v1/hr/annual-training-plans/{plan_id}/items")).json()["data"]) == 1
    assert len((await client.get(f"/api/v1/hr/annual-training-plans/{other_plan_id}/items")).json()["data"]) == 0


@pytest.mark.asyncio
async def test_api_update_plan_item_bad_confirm_date(client: AsyncClient) -> None:
    """实施日期不是合法日期 → 400，明细保持原值。"""
    plan_id, item_id = await _make_plan_and_item(client, tag="APIEDITBAD", item_data={
        "content_and_textbook": "安全操作规范", "confirm_date": "2026-05-20",
    })

    resp = await client.put(
        f"/api/v1/hr/annual-training-plans/{plan_id}/items/{item_id}",
        json={"confirm_date": "5月20日"},
    )
    assert resp.status_code == 400, resp.text

    items = (await client.get(f"/api/v1/hr/annual-training-plans/{plan_id}/items")).json()["data"]
    assert items[0]["confirm_date"] == "2026-05-20"


@pytest.mark.asyncio
async def test_api_update_plan_item_batch_route_not_swallowed(client: AsyncClient) -> None:
    """回归：新加的 PUT items/{item_id} 不吞 items/batch（路径参数路由吞子路径）。

    该路由若声明在 batch 之前，「batch」解析不了 UUID 会直接 422。
    """
    plan_id, _ = await _make_plan_and_item(client, tag="APIEDITROUTE", item_data={
        "content_and_textbook": "占位",
    })
    resp = await client.put(
        f"/api/v1/hr/annual-training-plans/{plan_id}/items/batch",
        json={"items": [{"content_and_textbook": "整表替换"}]},
    )
    assert resp.status_code == 200, resp.text
    saved = (await client.get(f"/api/v1/hr/annual-training-plans/{plan_id}/items")).json()["data"]
    assert [i["content_and_textbook"] for i in saved] == ["整表替换"]


@pytest.mark.asyncio
async def test_batch_update_soft_deletes_keeps_batch_reference(db_session: AsyncSession) -> None:
    """批量编辑明细改为软删：厂级批次引用的旧明细行仍可读（开班时点值不丢）。

    业务目标：此前批量编辑硬删旧明细再新建（新 UUID），已开批次的
    plan_item_id 悬空，材料生成的培训师/培训方式/考核方式静默退化为空。
    """
    from app.modules.hr.models import AnnualTrainingPlanItem
    from app.modules.hr.service.factory_training import load_plan_item

    plan = await _make_plan(db_session)
    svc = AnnualTrainingPlanItemService(db_session)
    first = await svc.batch_update_items(plan.id, AnnualTrainingPlanItemBatchUpdate(items=[
        AnnualTrainingPlanItemCreate(month="1月", content_and_textbook="旧课程", training_method="面授"),
    ]))
    old_item = first[0]

    # HR 批量编辑计划（旧明细被替换）
    await svc.batch_update_items(plan.id, AnnualTrainingPlanItemBatchUpdate(items=[
        AnnualTrainingPlanItemCreate(month="2月", content_and_textbook="新课程", training_method="自学"),
    ]))
    live = await svc.list_items(plan.id)
    assert [i.content_and_textbook for i in live] == ["新课程"]  # 列表只见新明细

    # 旧行仍存在（软删），批次按 plan_item_id 仍能读到开班时点的值
    row = await db_session.get(AnnualTrainingPlanItem, old_item.id)
    assert row is not None and row.is_deleted is True
    resolved = await load_plan_item(db_session, str(old_item.id))
    assert resolved is not None and resolved.training_method == "面授"
