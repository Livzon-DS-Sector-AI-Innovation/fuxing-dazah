"""档案查询：列表（分页、筛选）与详情。"""

from __future__ import annotations

import uuid
from collections.abc import Sequence

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.safety import repository
from app.modules.safety.constants import LEVEL_ORDER
from app.modules.safety.schemas import (
    AccessStatusOut,
    ArchiveDetailOut,
    ArchiveOut,
    CardDeliveryOut,
    ChangeLogOut,
    ExamSessionOut,
    LevelProgressOut,
    SignRecordOut,
)

_LEVEL_INDEX = {level.value: index for index, level in enumerate(LEVEL_ORDER)}


async def list_archives(
    db: AsyncSession,
    *,
    status: str | None = None,
    department: str | None = None,
    level: str | None = None,
    keyword: str | None = None,
    required_pending: bool = False,
    page: int = 1,
    page_size: int = 20,
) -> tuple[list[ArchiveOut], int]:
    """按总状态／部门／当前级次／关键字分页查档案，返回 (本页, 总数)。

    required_pending=True 只留「有未完成必修线上任务」的档案（L3-03 列表筛选，
    与推卷门槛/催办同一口径）。
    """
    rows, total = await repository.list_archives(
        db,
        status=status,
        department=department,
        level=level,
        keyword=keyword,
        required_pending=required_pending,
        offset=(page - 1) * page_size,
        limit=page_size,
    )
    return [ArchiveOut.model_validate(row) for row in rows], total


async def get_archive_detail(
    db: AsyncSession, archive_id: uuid.UUID
) -> ArchiveDetailOut | None:
    """档案详情：主表、三级进度、变更记录、卡片投递、授权状态。找不到返回 None。"""
    archive = await repository.get_archive(db, archive_id)
    if archive is None:
        return None
    level_rows = sorted(
        await repository.list_level_progress(db, archive_id),
        key=lambda row: _LEVEL_INDEX.get(row.level_code, len(_LEVEL_INDEX)),
    )
    levels: Sequence[LevelProgressOut] = [
        LevelProgressOut.model_validate(row) for row in level_rows
    ]
    logs: Sequence[ChangeLogOut] = [
        ChangeLogOut.model_validate(row)
        for row in await repository.list_change_logs(db, archive_id)
    ]
    cards: Sequence[CardDeliveryOut] = [
        CardDeliveryOut.model_validate(card)
        for card in await repository.list_card_deliveries(db, archive_id)
    ]
    exam_sessions: Sequence[ExamSessionOut] = [
        ExamSessionOut.model_validate(session)
        for session in await repository.list_exam_sessions(db, archive_id)
    ]
    sign_records: Sequence[SignRecordOut] = [
        SignRecordOut.model_validate(record)
        for record in await repository.list_sign_records(db, archive_id)
    ]
    return ArchiveDetailOut(
        **ArchiveOut.model_validate(archive).model_dump(),
        levels=list(levels),
        change_logs=list(logs),
        cards=list(cards),
        exam_sessions=list(exam_sessions),
        sign_records=list(sign_records),
        access=AccessStatusOut(
            granted_to=archive.access_granted_to,
            attempts=archive.access_attempts,
            error=archive.access_error,
        ),
    )
