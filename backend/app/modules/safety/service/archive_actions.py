"""自动归档（M6，06 卡）：条件齐即入档，入档即固定。

条件（story 12）：三级培训全部完成、应开的签字点全部取证通过（含上岗证点）。
满足即在推进入口（签字取证、上岗证取证）当场归档：总状态「已归档」、归档时间、
逐字段留痕（操作人＝系统），不发任何卡；员工移出「签字人」角色（尽力而为）。
在册异常不阻断归档，条数随留痕可见。

归档之后：更正接口、签字卡重发、重置签字点一律拒绝；一期没有撤销归档。
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.safety import repository
from app.modules.safety.constants import (
    LEVEL_COMPLETED,
    SIGN_CAPTURED,
    SIGN_LEVEL_WORK_CERT,
    SIGN_ROLE_EDUCATEE,
    SIGN_ROLE_EDUCATOR,
    SIGN_ROLE_MANAGER,
    STATUS_ARCHIVED,
    Level,
)
from app.modules.safety.models import SignRecord, TrainingArchive, TrainingLevelProgress
from app.modules.safety.service import archive_freeze, base_access
from app.modules.safety.service.change_log import (
    ENTITY_ARCHIVE,
    Operator,
    record_change,
)
from app.modules.safety.service.config import load_settings
from app.modules.safety.service.progress import touch_transit
from app.modules.safety.service.transit_sync import SessionFactory

logger = logging.getLogger(__name__)

AUTO_ARCHIVE_REASON = "考试合格且签字全部取证，系统自动归档"
SYSTEM_ARCHIVER_NAME = "系统自动归档"


def _sign_records_complete(
    records: list[SignRecord], levels: list[TrainingLevelProgress]
) -> bool:
    """应开的签字点全部取证通过。

    某一级开过签字记录（含已作废）→ 该级两个点都必须已取证；某一级没有任何
    签字记录且级次已完成 → M4 之前的存量（只开上岗证点、不补签六级），跳过；
    上岗证点必须有且已取证。
    """
    by_point = {(r.level_code, r.sign_role): r for r in records}
    work_cert = by_point.get((SIGN_LEVEL_WORK_CERT, SIGN_ROLE_MANAGER))
    if work_cert is None or work_cert.status != SIGN_CAPTURED:
        return False
    for level in Level:
        opened = any(r.level_code == level.value for r in records)
        row = next((r for r in levels if r.level_code == level.value), None)
        if not opened:
            if row is None or row.level_status != LEVEL_COMPLETED:
                return False
            continue
        for role in (SIGN_ROLE_EDUCATEE, SIGN_ROLE_EDUCATOR):
            record = by_point.get((level.value, role))
            if record is None or record.status != SIGN_CAPTURED:
                return False
    return True


def _levels_complete(levels: list[TrainingLevelProgress]) -> bool:
    return all(row.level_status == LEVEL_COMPLETED for row in levels)


async def auto_archive_if_ready(
    db: AsyncSession,
    archive: TrainingArchive,
    levels: list[TrainingLevelProgress],
    *,
    at: datetime,
    reason: str = AUTO_ARCHIVE_REASON,
    client: Any = None,
) -> bool:
    """条件齐（三级完成＋签字全取证）就归档：落库、逐字段留痕、移出签字人。

    不满足（差一个签字点、还有级次没完成）原样返回 False，等下一个推进入口再查。
    已归档／已终止的档案不再动（入档即固定）。不提交事务，也不发任何卡。
    """
    if archive.overall_status in (STATUS_ARCHIVED, "已终止"):
        return False
    records = await repository.list_sign_records(db, archive.id)
    if not (_levels_complete(levels) and _sign_records_complete(records, levels)):
        return False
    return await _archive_now(db, archive, at=at, reason=reason, client=client)


async def _archive_now(
    db: AsyncSession,
    archive: TrainingArchive,
    *,
    at: datetime,
    reason: str,
    client: Any,
) -> bool:
    settings = await load_settings(db)
    old_status = archive.overall_status
    archive.overall_status = STATUS_ARCHIVED
    archive.archived_at = at
    archive.archived_by_name = SYSTEM_ARCHIVER_NAME
    archive.archived_by_user_id = None
    suffix = f"（在册异常 {len(archive.issues or [])} 项一并留痕）" if archive.issues else ""
    for field, old, new in (
        ("overall_status", old_status, STATUS_ARCHIVED),
        ("archived_at", None, at.isoformat()),
        ("archived_by_name", None, SYSTEM_ARCHIVER_NAME),
    ):
        await record_change(
            db,
            archive_id=archive.id,
            entity=ENTITY_ARCHIVE,
            entity_id=str(archive.id),
            field_name=field,
            old_value=old,
            new_value=new,
            operator=Operator.system(),
            reason=reason + suffix if field == "overall_status" else reason,
        )
    touch_transit(archive, at)
    if settings.freeze_enabled:
        # 归档固化：签字观测落链＋冻结 PDF＋PAdES 自签；失败不阻断归档
        try:
            await archive_freeze.freeze_archive(db, archive, at=at, settings=settings)
        except Exception as exc:  # noqa: BLE001 — 固化是加固，不是归档的前置
            logger.warning(
                "safety 归档固化失败（归档不受影响，%s）：%s", archive.archive_no, exc
            )
    if client is not None and archive.feishu_user_id:
        try:
            await base_access.drop_signer_membership(
                client, settings, archive.feishu_user_id
            )
        except Exception as exc:  # noqa: BLE001 — 尽力而为
            logger.warning("safety 归档后移出「签字人」失败：%s", exc)
    logger.info("safety 档案已自动归档：%s", archive.archive_no)
    return True


async def auto_archive_by_id(
    session_factory: SessionFactory,
    archive_id: Any,
    *,
    at: datetime,
    client: Any = None,
) -> bool:
    """按档案 id 查 condition 并归档（推进入口与归档不在同一会话时用）。"""
    async with session_factory() as db:
        archive = await repository.get_archive(db, archive_id)
        if archive is None:
            return False
        levels = await repository.list_level_progress(db, archive_id)
        archived = await auto_archive_if_ready(db, archive, levels, at=at, client=client)
        if archived:
            await db.commit()
        return archived
