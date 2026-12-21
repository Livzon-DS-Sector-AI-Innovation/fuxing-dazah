"""责任书模板管理接口（R1-T01）：上传、版本、启停的对外行为。"""

from __future__ import annotations

import hashlib

from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.file_storage import read_object
from app.modules.safety.models import RespTemplate

#: 最小合法 PDF（%PDF 头开头）
MINIMAL_PDF = b"%PDF-1.4\n% Minimal test PDF for resp template\n%%EOF\n"

TEMPLATE_NAME = "安全生产责任书·一线操作岗"


async def _upload(
    client: AsyncClient,
    *,
    name: str = TEMPLATE_NAME,
    data: bytes = MINIMAL_PDF,
    filename: str = "template.pdf",
) -> AsyncClient:
    return await client.post(
        "/api/v1/safety/resp/templates",
        params={"name": name, "filename": filename},
        content=data,
    )


async def test_upload_creates_active_version_1(db_client: AsyncClient, db_session: AsyncSession):
    res = await _upload(db_client)
    assert res.status_code == 200
    body = res.json()["data"]
    assert body["name"] == TEMPLATE_NAME
    assert body["version"] == 1
    assert body["status"] == "active"
    assert body["audience"] == "worker"
    assert body["sha256"] == hashlib.sha256(MINIMAL_PDF).hexdigest()


async def test_upload_stores_pdf_in_file_storage(db_client: AsyncClient, db_session: AsyncSession):
    res = await _upload(db_client)
    assert res.status_code == 200
    row = (
        await db_session.execute(select(RespTemplate).where(RespTemplate.name == TEMPLATE_NAME))
    ).scalar_one()
    stored = read_object("safety", row.storage_key)
    assert stored is not None
    content, content_type = stored
    assert content == MINIMAL_PDF
    assert content_type == "application/pdf"


async def test_reupload_bumps_version_and_retires_old(
    db_client: AsyncClient, db_session: AsyncSession
):
    await _upload(db_client)
    res = await _upload(db_client, data=MINIMAL_PDF + b"\n% revised")
    assert res.status_code == 200
    assert res.json()["data"]["version"] == 2
    rows = (
        await db_session.execute(
            select(RespTemplate)
            .where(RespTemplate.name == TEMPLATE_NAME)
            .order_by(RespTemplate.version)
        )
    ).scalars().all()
    assert [row.version for row in rows] == [1, 2]
    assert rows[0].status == "retired"
    assert rows[1].status == "active"


async def test_upload_rejects_non_pdf(db_client: AsyncClient):
    res = await _upload(db_client, data=b"not a pdf at all")
    assert res.status_code == 400


async def test_upload_requires_manage_permission(
    db_client: AsyncClient, db_session: AsyncSession, no_safety_permissions
):
    res = await _upload(db_client)
    assert res.status_code == 403


async def test_list_templates_shows_versions(db_client: AsyncClient):
    await _upload(db_client)
    await _upload(db_client, name="安全生产责任书·班组长")
    res = await db_client.get("/api/v1/safety/resp/templates")
    assert res.status_code == 200
    items = res.json()["data"]
    names = {item["name"] for item in items}
    assert names == {TEMPLATE_NAME, "安全生产责任书·班组长"}
    worker_versions = [i["version"] for i in items if i["name"] == TEMPLATE_NAME]
    assert worker_versions == [1]


async def test_set_template_status(db_client: AsyncClient, db_session: AsyncSession):
    await _upload(db_client)
    row = (
        await db_session.execute(select(RespTemplate).where(RespTemplate.name == TEMPLATE_NAME))
    ).scalar_one()
    res = await db_client.put(
        f"/api/v1/safety/resp/templates/{row.id}/status", json={"status": "retired"}
    )
    assert res.status_code == 200
    assert res.json()["data"]["status"] == "retired"
    res = await db_client.put(
        f"/api/v1/safety/resp/templates/{row.id}/status", json={"status": "active"}
    )
    assert res.status_code == 200
    assert res.json()["data"]["status"] == "active"


async def test_set_template_status_rejects_unknown_value(
    db_client: AsyncClient, db_session: AsyncSession
):
    await _upload(db_client)
    row = (
        await db_session.execute(select(RespTemplate).where(RespTemplate.name == TEMPLATE_NAME))
    ).scalar_one()
    res = await db_client.put(
        f"/api/v1/safety/resp/templates/{row.id}/status", json={"status": "bogus"}
    )
    assert res.status_code == 422
