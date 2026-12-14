"""汇总统计口径测试 + 权限门禁 401 冒烟（回滚式 db_session / client）。"""

import uuid

from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.quality.models import QualityTestTask
from app.modules.quality.repository import (
    create_test_results,
    create_test_task,
    get_summary_by_product,
)


def _rand_batch() -> str:
    return f"HAS{uuid.uuid4().hex[:6].upper()}"


async def _make_task(db: AsyncSession, product: str, batch: str, status: str, filled: bool) -> QualityTestTask:
    task = await create_test_task(
        db,
        product_name=product,
        batch_number=batch,
        production_date="2026-09-01",
        expiry_date="2028-08-31",
        specification=None,
        form_id=None,
        standard_document_id=None,
    )
    task.status = status
    await db.flush()
    rows = await create_test_results(db, task.id, [{
        "item_name": "水分", "sop_no": "SOP.03.1111", "standard_text": "≤3.0%",
        "operator": "≤", "limit_max": 3.0, "judge_mode": "auto", "source": "manual",
    }])
    if filled:
        for r in rows:
            r.is_pass = True
            r.result_value = 1.0
        await db.flush()
    return task


async def test_summary_counts_completed_and_in_progress(db_session: AsyncSession) -> None:
    product = f"汇总测试{uuid.uuid4().hex[:4]}"
    await _make_task(db_session, product, _rand_batch(), "completed", filled=True)
    await _make_task(db_session, product, _rand_batch(), "pending_review", filled=False)
    await _make_task(db_session, product, _rand_batch(), "in_progress", filled=False)

    s = await get_summary_by_product(db_session, product_name=product)
    assert s["total"] == 1
    assert s["pass_count"] == 1
    assert s["fail_count"] == 0
    assert s["in_progress"] == 2
    assert s["pass_rate"] == 100.0
    assert len(s["products"]) == 1
    assert s["products"][0]["in_progress"] == 2


async def test_task_create_requires_auth(client: AsyncClient) -> None:
    res = await client.post("/api/v1/quality/tasks", json={
        "product_name": "X", "batch_number": "Y",
    })
    assert res.status_code == 401


async def test_attachment_delete_requires_auth(client: AsyncClient) -> None:
    res = await client.delete(
        "/api/v1/quality/tasks/00000000-0000-0000-0000-000000000000/attachments/"
        "00000000-0000-0000-0000-000000000000"
    )
    assert res.status_code == 401


async def test_summary_date_to_includes_whole_end_day(db_session: AsyncSession) -> None:
    """结束日期过滤必须含当天全天（排他上界，次日 00:00 前）。

    业务目标：历史汇总选 date_to=2026-01-05 时当天创建的批次要计入、
    次日的批次不计入；此前 ``<= 当天00:00`` 把结束日整天数据静默丢掉。
    """
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from app.modules.quality.service.helpers import date_end_exclusive

    tz = ZoneInfo("Asia/Shanghai")
    product = f"汇总测试{uuid.uuid4().hex[:4]}"
    t_end_day = await _make_task(db_session, product, _rand_batch(), "completed", filled=True)
    t_end_day.created_at = datetime(2026, 1, 5, 14, 30, tzinfo=tz)
    t_next_day = await _make_task(db_session, product, _rand_batch(), "completed", filled=True)
    t_next_day.created_at = datetime(2026, 1, 6, 9, 0, tzinfo=tz)
    await db_session.flush()

    upper = date_end_exclusive("2026-01-05")
    assert upper == datetime(2026, 1, 6, 0, 0, 0)  # 纯日期 → 次日 00:00（会话时区解释）
    s = await get_summary_by_product(db_session, product_name=product, date_to=upper)
    assert s["total"] == 1  # 只含 1/5 当天那批，1/6 的不计入
