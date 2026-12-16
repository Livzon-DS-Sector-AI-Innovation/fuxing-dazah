"""人脸抓拍审计与留存（L4-04）：注册/核验的抓拍行、带权限的图片接口、到期清理。

结果记录永远保留；图片对象到 ``learn.snapshot_retention_days`` 天后由清理轮
删除（先删对象、全部成功才打 ``object_deleted_at``，失败的下一轮重试）。
底照不在本表（它不受留存期影响，见 ``learn_enroll``）。
"""

from __future__ import annotations

import logging
import uuid
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.safety.constants import (
    SNAPSHOT_ENROLL,
    SNAPSHOT_FAILED,
    SNAPSHOT_LIVENESS_FAILED,
    SNAPSHOT_PASSED,
    SNAPSHOT_VERIFY,
)
from app.modules.safety.models import LearnSnapshot

logger = logging.getLogger(__name__)

__all__ = [
    "SNAPSHOT_ENROLL",
    "SNAPSHOT_FAILED",
    "SNAPSHOT_LIVENESS_FAILED",
    "SNAPSHOT_PASSED",
    "SNAPSHOT_VERIFY",
    "cleanup_expired",
    "get_snapshot",
    "list_snapshots",
    "list_snapshots_for_admin",
    "read_snapshot_image",
    "record_snapshot",
    "record_view_event",
]


async def record_snapshot(
    db: AsyncSession,
    *,
    employee_no: str,
    kind: str,
    result: str,
    assignment_id: uuid.UUID | None = None,
    lesson_id: uuid.UUID | None = None,
    session_id: uuid.UUID | None = None,
    challenge_id: uuid.UUID | None = None,
    score: float | None = None,
    image: bytes | None = None,
    moment: datetime | None = None,
) -> LearnSnapshot:
    """记一张抓拍（有图就存对象；活体不过/超时没图的行 object_key 为空）。"""
    from app.modules.safety.service import learn_media_store  # noqa: PLC0415

    row = LearnSnapshot(
        employee_no=employee_no,
        assignment_id=assignment_id,
        lesson_id=lesson_id,
        session_id=session_id,
        challenge_id=challenge_id,
        kind=kind,
        result=result,
        score=score,
        object_key="",  # flush 拿到 id 后再写
    )
    db.add(row)
    await db.flush()
    if image is not None:
        row.object_key = f"learn/face/snap-{row.id.hex}.jpg"
        await learn_media_store.store_bytes(row.object_key, image, "image/jpeg")
        await db.flush()
    return row


async def get_snapshot(db: AsyncSession, snapshot_id: uuid.UUID) -> LearnSnapshot | None:
    return (
        await db.execute(
            select(LearnSnapshot).where(
                LearnSnapshot.id == snapshot_id,
                LearnSnapshot.is_deleted.is_(False),
            )
        )
    ).scalar_one_or_none()


async def read_snapshot_image(
    db: AsyncSession, snapshot: LearnSnapshot
) -> tuple[bytes, str] | None:
    """读抓拍图（对象已删除或本来没图返回 None）。"""
    if not snapshot.object_key:
        return None
    from app.modules.safety.service import learn_media_store  # noqa: PLC0415

    return await learn_media_store.read_bytes(snapshot.object_key)


async def list_snapshots_for_admin(
    db: AsyncSession,
    *,
    keyword: str | None = None,
    result: str | None = None,
    date_from: datetime | None = None,
    date_to: datetime | None = None,
    page: int = 1,
    page_size: int = 20,
) -> tuple[list[dict[str, Any]], int]:
    """审计列表（管理端装配版）：姓名/工号关键字经 HR 在职名单解析成工号集合，
    行带 HR 现名（快照兜底空串）——路由层只做 HTTP 装配。"""
    from app.modules.hr import public_api as hr  # noqa: PLC0415

    briefs = await hr.list_employees(db, statuses=hr.ACTIVE_STATUSES)
    name_map = {brief.employee_number: brief.name for brief in briefs}
    employee_nos: list[str] | None = None
    if keyword:
        like = keyword.strip()
        employee_nos = [no for no, name in name_map.items() if like in name or like in no]
        if not employee_nos:
            employee_nos = [like]  # 工号直查（可能不在 HR 在职名单里）
    rows, total = await list_snapshots(
        db,
        employee_nos=employee_nos,
        result=result,
        date_from=date_from,
        date_to=date_to,
        page=page,
        page_size=page_size,
    )
    data = [
        {
            "id": str(row.id),
            "employee_no": row.employee_no,
            "employee_name": name_map.get(row.employee_no, ""),
            "kind": row.kind,
            "result": row.result,
            "score": row.score,
            "created_at": row.created_at.isoformat(),
            "has_image": bool(row.object_key) and row.object_deleted_at is None,
        }
        for row in rows
    ]
    return data, total


async def record_view_event(
    db: AsyncSession, snapshot: LearnSnapshot, *, viewer: str
) -> None:
    """打开抓拍图留痕（谁、哪张、何时；路由层在提交事务时一并落库）。"""
    from app.core.time import now  # noqa: PLC0415
    from app.modules.safety.constants import EVENT_FACE_SNAPSHOT_VIEWED  # noqa: PLC0415
    from app.modules.safety.models import LearnEvent  # noqa: PLC0415

    db.add(
        LearnEvent(
            employee_no=snapshot.employee_no,
            assignment_id=snapshot.assignment_id,
            session_id=snapshot.session_id,
            event_type=EVENT_FACE_SNAPSHOT_VIEWED,
            detail=f'{{"snapshot_id": "{snapshot.id}", "by": "{viewer}"}}',
            created_at=now(),
        )
    )
    await db.flush()


async def list_snapshots(
    db: AsyncSession,
    *,
    employee_nos: list[str] | None = None,
    result: str | None = None,
    date_from: datetime | None = None,
    date_to: datetime | None = None,
    page: int = 1,
    page_size: int = 20,
) -> tuple[list[LearnSnapshot], int]:
    """审计列表（管理端）：按人、结果、日期范围筛选；分页。"""
    stmt = select(LearnSnapshot).where(LearnSnapshot.is_deleted.is_(False))
    if employee_nos:
        stmt = stmt.where(LearnSnapshot.employee_no.in_(employee_nos))
    if result:
        stmt = stmt.where(LearnSnapshot.result == result)
    if date_from is not None:
        stmt = stmt.where(LearnSnapshot.created_at >= date_from)
    if date_to is not None:
        stmt = stmt.where(LearnSnapshot.created_at < date_to)
    total = int(
        (await db.execute(select(func.count()).select_from(stmt.subquery()))).scalar_one()
    )
    rows = (
        await db.execute(
            stmt.order_by(LearnSnapshot.created_at.desc(), LearnSnapshot.id)
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
    ).scalars()
    return list(rows), total


async def cleanup_expired(
    db: AsyncSession, *, retention_days: int, moment: datetime, limit: int = 50
) -> int:
    """到期清理：删对象、成功才打标记；返回本轮清理的条数（0＝没有到期对象）。

    挂在 30 秒处理轮的清理阶段；删失败的下一轮重试（先删后标记，与软删媒体
    清理同款写法）。
    """
    if retention_days <= 0:
        return 0
    from app.modules.safety.service import learn_media_store  # noqa: PLC0415

    cutoff = moment - timedelta(days=retention_days)
    rows = (
        (
            await db.execute(
                select(LearnSnapshot)
                .where(
                    LearnSnapshot.is_deleted.is_(False),
                    LearnSnapshot.object_key.isnot(None),
                    LearnSnapshot.object_key != "",
                    LearnSnapshot.object_deleted_at.is_(None),
                    LearnSnapshot.created_at < cutoff,
                )
                .order_by(LearnSnapshot.created_at, LearnSnapshot.id)
                .limit(limit)
            )
        )
        .scalars()
        .all()
    )
    if not rows:
        return 0
    failed = await learn_media_store.delete_keys([row.object_key for row in rows if row.object_key])
    failed_set = set(failed)
    cleaned = 0
    for row in rows:
        if row.object_key in failed_set:
            continue
        row.object_deleted_at = moment
        cleaned += 1
    await db.flush()
    if failed_set:
        logger.warning("safety 抓拍对象删除失败 %d 个，下一轮重试", len(failed_set))
    return cleaned
