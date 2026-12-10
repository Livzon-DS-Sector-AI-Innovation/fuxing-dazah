"""催办留痕表（M5，07 卡）：活行唯一（档案, 情形, 第几次）；软删后可重插。"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.time import now
from app.modules.safety.models import FollowupLog


def _log(archive_id: uuid.UUID, occurrence: int = 1) -> FollowupLog:
    return FollowupLog(
        archive_id=archive_id,
        situation="task_not_scheduled",
        occurrence=occurrence,
        wait_text="已等待 2 天",
        action="重发任务卡",
        reminded_at=now(),
    )


async def test_same_archive_situation_occurrence_is_unique(
    db_session: AsyncSession,
) -> None:
    archive_id = uuid.uuid4()
    db_session.add(_log(archive_id))
    await db_session.flush()

    async with db_session.begin_nested():
        with pytest.raises(IntegrityError):
            db_session.add(_log(archive_id))
            await db_session.flush()


async def test_soft_deleted_row_does_not_block_reinsert(
    db_session: AsyncSession,
) -> None:
    archive_id = uuid.uuid4()
    first = _log(archive_id)
    db_session.add(first)
    await db_session.flush()
    first.is_deleted = True
    await db_session.flush()

    db_session.add(_log(archive_id))
    await db_session.flush()  # 不抛：软删行不占键

    other = _log(uuid.uuid4())
    db_session.add(other)
    await db_session.flush()  # 不同档案互不干扰
