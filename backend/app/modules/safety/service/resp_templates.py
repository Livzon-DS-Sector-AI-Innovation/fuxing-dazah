"""责任书模板管理：上传（自动版本号）、列表、启停。

模板 PDF 原样进文件存储，SHA-256 入库；任务发起时对模板版本与哈希做
快照（resp_tasks），进行中的任务不随模板换版漂移。判定口径见设计文档 §5.1。
"""

from __future__ import annotations

import hashlib
import uuid

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppException
from app.core.file_storage import store_object
from app.modules.safety.constants import (
    RESP_AUDIENCE_WORKER,
    RESP_TEMPLATE_ACTIVE,
    RESP_TEMPLATE_RETIRED,
)
from app.modules.safety.models import RespTemplate

#: 单个模板文件大小上限（拟定值：责任书正文几页 PDF，10MB 足够宽裕）
RESP_TEMPLATE_MAX_BYTES = 10 * 1024 * 1024

#: 适用的对象取值
RESP_AUDIENCES = (RESP_AUDIENCE_WORKER,)


async def upload_template(
    db: AsyncSession,
    *,
    name: str,
    data: bytes,
    operator_id: uuid.UUID,
    audience: str = RESP_AUDIENCE_WORKER,
    remark: str | None = None,
) -> RespTemplate:
    """上传一个新版本：同名版本号自增，旧启用版自动停用。"""
    cleaned = name.strip()
    if not cleaned:
        raise AppException(400, "模板名不能为空")
    if len(cleaned) > 128:
        raise AppException(400, "模板名过长（≤128 字）")
    if audience not in RESP_AUDIENCES:
        raise AppException(400, "未知的责任书适用对象")
    if not data.startswith(b"%PDF"):
        raise AppException(400, "模板文件必须是 PDF")
    if len(data) > RESP_TEMPLATE_MAX_BYTES:
        raise AppException(400, "模板文件超过大小上限（10MB）")

    current_version = await db.scalar(
        select(func.max(RespTemplate.version)).where(
            RespTemplate.name == cleaned,
            RespTemplate.is_deleted.is_(False),
        )
    )
    next_version = (current_version or 0) + 1

    if current_version:
        previous = (
            await db.scalars(
                select(RespTemplate).where(
                    RespTemplate.name == cleaned,
                    RespTemplate.status == RESP_TEMPLATE_ACTIVE,
                    RespTemplate.is_deleted.is_(False),
                )
            )
        ).all()
        for row in previous:
            row.status = RESP_TEMPLATE_RETIRED
            row.updated_by = operator_id

    template = RespTemplate(
        name=cleaned,
        audience=audience,
        version=next_version,
        storage_key="",  # 先占位：键里有 id，落库拿到 id 后再存文件
        sha256=hashlib.sha256(data).hexdigest(),
        status=RESP_TEMPLATE_ACTIVE,
        remark=(remark or "").strip() or None,
        created_by=operator_id,
        updated_by=operator_id,
    )
    db.add(template)
    await db.flush()
    template.storage_key = f"resp_templates/{template.id}/{template.version}.pdf"
    store_object("safety", template.storage_key, data, content_type="application/pdf")
    await db.flush()
    return template


async def list_templates(db: AsyncSession) -> list[RespTemplate]:
    """全部模板版本，同名的按版本倒序（新版在前）。"""
    return list(
        (
            await db.scalars(
                select(RespTemplate)
                .where(RespTemplate.is_deleted.is_(False))
                .order_by(RespTemplate.name, RespTemplate.version.desc())
            )
        ).all()
    )


async def latest_active_template(db: AsyncSession) -> RespTemplate | None:
    """当前该用的模板：最新上传的启用版（自动发起与入职补签都用它；R1 口径）。"""
    template: RespTemplate | None = await db.scalar(
        select(RespTemplate)
        .where(
            RespTemplate.status == RESP_TEMPLATE_ACTIVE,
            RespTemplate.is_deleted.is_(False),
        )
        .order_by(RespTemplate.created_at.desc(), RespTemplate.id.desc())
        .limit(1)
    )
    return template


async def get_template(
    db: AsyncSession, template_id: uuid.UUID
) -> RespTemplate:
    """取一个模板；不存在 404。"""
    template = await db.get(RespTemplate, template_id)
    if template is None or template.is_deleted:
        raise AppException(404, "模板不存在")
    return template


async def set_template_status(
    db: AsyncSession,
    template_id: uuid.UUID,
    *,
    status: str,
    operator_id: uuid.UUID,
) -> RespTemplate:
    """启用/停用模板。停用只影响新任务，进行中的任务继续用快照版本。"""
    template = await get_template(db, template_id)
    template.status = status
    template.updated_by = operator_id
    await db.flush()
    return template
