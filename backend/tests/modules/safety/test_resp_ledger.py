"""责任书台账/统计/归档件下载接口（R1-T07 后端核心）。"""

from __future__ import annotations

import hashlib
import uuid
from datetime import datetime

from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.file_storage import store_object
from app.modules.safety.constants import (
    RESP_STATUS_CAPTURED,
    RESP_STATUS_FROZEN,
    RESP_STATUS_INCONSISTENT,
    RESP_STATUS_PENDING_SIGN,
    RESP_STATUS_ROW_PENDING,
)
from app.modules.safety.models import RespSignature, RespTask
from app.modules.safety.service import resp_templates
from tests.modules.safety.conftest import unique_tag
from tests.modules.safety.test_resp_freeze import (
    _operator,
    _signature_png,
    _template_pdf,
)


async def _seed(db_session: AsyncSession, *, count: int = 3):
    """造一个任务＋若干不同状态的签署记录，返回 (task_id, records)。"""
    operator_id = await _operator(db_session)
    template = await resp_templates.upload_template(
        db_session,
        name=f"R1TEST-台账模板{unique_tag()}",
        data=_template_pdf(1),
        operator_id=operator_id,
    )
    task = RespTask(
        title=f"R1TEST-台账任务{unique_tag()}",
        year=2027,
        template_id=template.id,
        template_version=template.version,
        template_sha256=template.sha256,
        scope_kind="departments",
        scope_payload={"departments": [f"R1TEST-台账车间{unique_tag()}"]},
        kind="annual",
        status="in_progress",
        total_count=count,
        created_by=operator_id,
    )
    db_session.add(task)
    await db_session.flush()

    statuses = [
        RESP_STATUS_ROW_PENDING,
        RESP_STATUS_PENDING_SIGN,
        RESP_STATUS_CAPTURED,
        RESP_STATUS_FROZEN,
        RESP_STATUS_INCONSISTENT,
    ][:count]
    records = []
    for idx, status in enumerate(statuses):
        record = RespSignature(
            task_id=task.id,
            employee_no=f"R1L-{idx:03d}",
            employee_name=f"R1LTEST-员工{idx}",
            department=f"R1LTEST-台账车间{idx % 2}",
            feishu_user_id=f"r1l{idx:03d}",
            resp_no=f"RZS-2027-7{idx:05d}",
            status=status,
            signer_user_id="r1l signer" if status in (RESP_STATUS_CAPTURED, RESP_STATUS_FROZEN) else None,
            signed_at=datetime(2027, 1, 9, 10, 0) if status != RESP_STATUS_ROW_PENDING else None,
        )
        if status == RESP_STATUS_FROZEN:
            png = _signature_png()
            key = f"resp_archives_test/{unique_tag()}.pdf"
            content = b"%PDF-1.4 archived\n" + png
            store_object("safety", key, content, content_type="application/pdf")
            record.frozen_pdf_key = key
            record.frozen_sha256 = hashlib.sha256(content).hexdigest()
            record.frozen_at = datetime(2027, 1, 10, 9, 0)
        records.append(record)
        db_session.add(record)
    await db_session.flush()
    return task.id, records


async def test_ledger_filter_and_pagination(db_client: AsyncClient, db_session: AsyncSession):
    task_id, records = await _seed(db_session, count=5)
    res = await db_client.get(
        "/api/v1/safety/resp/ledger", params={"task_id": str(task_id), "page_size": 3}
    )
    assert res.status_code == 200
    body = res.json()
    assert body["meta"]["total"] == 5
    assert len(body["data"]) == 3

    res = await db_client.get(
        "/api/v1/safety/resp/ledger",
        params={"task_id": str(task_id), "status": RESP_STATUS_PENDING_SIGN},
    )
    items = res.json()["data"]
    assert len(items) == 1
    assert items[0]["status"] == RESP_STATUS_PENDING_SIGN

    target = records[0]
    res = await db_client.get(
        "/api/v1/safety/resp/ledger", params={"keyword": target.resp_no}
    )
    assert res.json()["meta"]["total"] == 1


async def test_stats_counts_and_rate(db_client: AsyncClient, db_session: AsyncSession):
    task_id, _records = await _seed(db_session, count=5)
    res = await db_client.get("/api/v1/safety/resp/stats", params={"task_id": str(task_id)})
    assert res.status_code == 200
    data = res.json()["data"]
    assert data["total"] == 5
    assert data["signed"] == 2  # 已取证 + 已固化
    assert data["unsigned"] == 2  # 待建行 + 待签
    assert data["inconsistent"] == 1
    assert data["frozen"] == 1
    assert data["sign_rate"] == 0.4


async def test_overall_stats_endpoint(db_client: AsyncClient, db_session: AsyncSession):
    await _seed(db_session, count=3)
    res = await db_client.get("/api/v1/safety/resp/stats")
    assert res.status_code == 200
    data = res.json()["data"]
    assert data["total"] >= 3


async def test_archive_download(db_client: AsyncClient, db_session: AsyncSession):
    task_id, records = await _seed(db_session, count=5)
    frozen = next(r for r in records if r.status == RESP_STATUS_FROZEN)
    pending = next(r for r in records if r.status == RESP_STATUS_PENDING_SIGN)

    res = await db_client.get(f"/api/v1/safety/resp/signatures/{frozen.id}/archive.pdf")
    assert res.status_code == 200
    assert res.headers["content-type"] == "application/pdf"
    assert res.content.startswith(b"%PDF")

    res = await db_client.get(f"/api/v1/safety/resp/signatures/{pending.id}/archive.pdf")
    assert res.status_code == 400

    res = await db_client.get(f"/api/v1/safety/resp/signatures/{uuid.uuid4()}/archive.pdf")
    assert res.status_code == 404

    unused_task = await db_session.get(RespTask, task_id)
    assert unused_task is not None  # 保持会话活跃的轻断言


async def test_ledger_requires_read_permission(
    db_client: AsyncClient, db_session: AsyncSession, no_safety_permissions
):
    res = await db_client.get("/api/v1/safety/resp/ledger")
    assert res.status_code == 403
