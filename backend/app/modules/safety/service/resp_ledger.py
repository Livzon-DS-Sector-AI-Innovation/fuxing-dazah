"""责任书台账与统计：跨任务的签署记录查询、进度统计、归档件读取。

签署率＝已签（已取证＋已固化）/应签（全部未作废记录），口径与 ESG 披露一致。
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppException
from app.core.file_storage import read_object
from app.modules.safety.constants import (
    RESP_STATUS_CAPTURED,
    RESP_STATUS_FROZEN,
    RESP_STATUS_INCONSISTENT,
    RESP_STATUS_PENDING_SIGN,
    RESP_STATUS_ROW_PENDING,
    RESP_STATUS_VOIDED,
)
from app.modules.safety.models import RespSignature


async def ledger_page(
    db: AsyncSession,
    *,
    task_id: uuid.UUID | None = None,
    department: str | None = None,
    status: str | None = None,
    keyword: str | None = None,
    page: int = 1,
    page_size: int = 50,
) -> tuple[list[RespSignature], int]:
    """台账分页：按任务/部门/状态/关键字（姓名、工号、编号）筛选，编号排序。"""
    conditions: list[Any] = [RespSignature.is_deleted.is_(False)]
    if task_id is not None:
        conditions.append(RespSignature.task_id == task_id)
    if department:
        conditions.append(RespSignature.department == department)
    if status:
        conditions.append(RespSignature.status == status)
    if keyword:
        like = f"%{keyword.strip()}%"
        conditions.append(
            or_(
                RespSignature.employee_name.ilike(like),
                RespSignature.employee_no.ilike(like),
                RespSignature.resp_no.ilike(like),
            )
        )
    total = await db.scalar(
        select(func.count()).select_from(RespSignature).where(*conditions)
    )
    rows = list(
        (
            await db.scalars(
                select(RespSignature)
                .where(*conditions)
                .order_by(RespSignature.resp_no)
                .offset((page - 1) * page_size)
                .limit(page_size)
            )
        ).all()
    )
    return rows, int(total or 0)


async def _counts(db: AsyncSession, task_id: uuid.UUID | None) -> dict[str, float | int]:
    base: list[Any] = [RespSignature.is_deleted.is_(False)]
    if task_id is not None:
        base.append(RespSignature.task_id == task_id)
    signed_statuses = (RESP_STATUS_CAPTURED, RESP_STATUS_FROZEN)
    unsigned_statuses = (RESP_STATUS_ROW_PENDING, RESP_STATUS_PENDING_SIGN)

    total = await db.scalar(
        select(func.count()).select_from(RespSignature).where(
            *base,
            RespSignature.status != RESP_STATUS_VOIDED,
        )
    )
    signed = await db.scalar(
        select(func.count()).select_from(RespSignature).where(
            *base, RespSignature.status.in_(signed_statuses)
        )
    )
    unsigned = await db.scalar(
        select(func.count()).select_from(RespSignature).where(
            *base, RespSignature.status.in_(unsigned_statuses)
        )
    )
    inconsistent = await db.scalar(
        select(func.count()).select_from(RespSignature).where(
            *base, RespSignature.status == RESP_STATUS_INCONSISTENT
        )
    )
    frozen = await db.scalar(
        select(func.count()).select_from(RespSignature).where(
            *base, RespSignature.status == RESP_STATUS_FROZEN
        )
    )
    voided = await db.scalar(
        select(func.count()).select_from(RespSignature).where(
            *base, RespSignature.status == RESP_STATUS_VOIDED
        )
    )
    total_int = int(total or 0)
    signed_int = int(signed or 0)
    return {
        "total": total_int,
        "signed": signed_int,
        "unsigned": int(unsigned or 0),
        "inconsistent": int(inconsistent or 0),
        "frozen": int(frozen or 0),
        "voided": int(voided or 0),
        "sign_rate": round(signed_int / total_int, 4) if total_int else 0.0,
    }


async def task_stats(db: AsyncSession, task_id: uuid.UUID) -> dict[str, float | int]:
    """一个任务的签署进度统计。"""
    return await _counts(db, task_id)


async def overall_stats(db: AsyncSession) -> dict[str, float | int]:
    """全部任务的汇总统计（跨任务口径）。"""
    return await _counts(db, None)


async def archive_pdf(db: AsyncSession, signature_id: uuid.UUID) -> tuple[bytes, str]:
    """读归档件（仅已固化记录），返回（字节, 建议文件名）。"""

    signature = await db.get(RespSignature, signature_id)
    if signature is None or signature.is_deleted:
        raise AppException(404, "签署记录不存在")
    if signature.status != RESP_STATUS_FROZEN or not signature.frozen_pdf_key:
        raise AppException(400, "该记录尚未固化，暂无归档件")
    stored = read_object("safety", signature.frozen_pdf_key)
    if stored is None:
        raise AppException(404, "归档件文件缺失")
    content, _content_type = stored
    return content, f"{signature.resp_no}.pdf"
