"""培训内容清单的读取（按级次分组）。

清单是预置即固定的受控数据：只读，没有写接口；要改内容走新的迁移。
"""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.safety import repository
from app.modules.safety.constants import LEVEL_NAMES, LEVEL_ORDER, LEVEL_REQUIRED_HOURS
from app.modules.safety.schemas import TrainingContentItemOut, TrainingContentOut
from app.modules.safety.service.archive_builder import latest_content


async def list_training_contents(db: AsyncSession) -> list[TrainingContentOut]:
    """按级次顺序返回每级的清单（取该级最新版本）。"""
    content = latest_content(await repository.load_all_content_items(db))
    result: list[TrainingContentOut] = []
    for level in LEVEL_ORDER:
        snapshot = content.get(level)
        if snapshot is None:
            continue
        result.append(
            TrainingContentOut(
                level_code=level.value,
                level_name=LEVEL_NAMES[level],
                required_hours=LEVEL_REQUIRED_HOURS[level],
                version=snapshot.version,
                items=[
                    TrainingContentItemOut.model_validate(item) for item in snapshot.items
                ],
            )
        )
    return result
