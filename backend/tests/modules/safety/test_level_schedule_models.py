"""级次进度排期字段（M6，01 卡）：选中培训日集合的读写往返。

外部行为：scheduled_dates 存升序 ISO 日期字符串数组（JSONB，培训师可改的「选中的那几天」），
读回一致；不预选时为 None。状态常量「待确认时间」见 constants。
"""

from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.safety.models import TrainingLevelProgress

ARCHIVE = uuid.uuid4()


async def test_scheduled_dates_roundtrip(db_session: AsyncSession) -> None:
    row = TrainingLevelProgress(
        archive_id=ARCHIVE,
        level_code="company",
        level_status="待确认时间",
        required_hours=8,
        scheduled_dates=["2026-12-10"],
    )
    db_session.add(row)
    await db_session.flush()

    read_back = (
        await db_session.execute(
            select(TrainingLevelProgress).where(
                TrainingLevelProgress.archive_id == ARCHIVE,
                TrainingLevelProgress.level_code == "company",
            )
        )
    ).scalar_one()
    assert read_back.scheduled_dates == ["2026-12-10"]
    assert read_back.level_status == "待确认时间"


async def test_scheduled_dates_default_none(db_session: AsyncSession) -> None:
    row = TrainingLevelProgress(
        archive_id=ARCHIVE,
        level_code="department",
        level_status="待启动",
        required_hours=16,
    )
    db_session.add(row)
    await db_session.flush()
    read_back = (
        await db_session.execute(
            select(TrainingLevelProgress).where(
                TrainingLevelProgress.archive_id == ARCHIVE,
                TrainingLevelProgress.level_code == "department",
            )
        )
    ).scalar_one()
    assert read_back.scheduled_dates is None
