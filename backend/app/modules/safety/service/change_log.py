"""变更记录：入档后任何修改的唯一留痕入口。

「数据入档后固定，不开放补录，任何修改都要留记录（原值、新值、操作人、时间、
原因）」——本模块的 record_change 是写变更记录的唯一函数；会修改档案或配置的
路径都必须经它，不允许存在不留痕的修改路径。

changed_at 由应用层逐行写入：数据库的 now() 在同一事务里是同一个值，一次更正
改了多个字段会得到几条时间完全相同的记录，无法排序。
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from datetime import date, datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.time import now
from app.modules.safety.models import ArchiveChangeLog
from app.platform.identity.models import User

# 实体类型
ENTITY_ARCHIVE = "archive"
ENTITY_LEVEL_PROGRESS = "level_progress"
ENTITY_DEPT_OFFICER = "dept_safety_officer"
ENTITY_MODULE_SETTING = "module_setting"

# 操作人类型
OPERATOR_USER = "user"
OPERATOR_SYSTEM = "system"

SYSTEM_OPERATOR_NAME = "系统"
#: 后台配置维护的默认原因
CONFIG_MAINTENANCE_REASON = "后台配置维护"


@dataclass(frozen=True, slots=True)
class Operator:
    """谁做的修改：平台用户，或系统任务。"""

    type: str
    name: str
    user_id: uuid.UUID | None = None

    @classmethod
    def from_user(cls, user: User) -> Operator:
        return cls(OPERATOR_USER, user.name or "", user.id)

    @classmethod
    def system(cls) -> Operator:
        return cls(OPERATOR_SYSTEM, SYSTEM_OPERATOR_NAME)


def serialize_value(value: object) -> str | None:
    """把字段值存成文本：空值存 NULL，字符串原样，其余存 JSON。"""
    if value is None:
        return None
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False, default=_json_default)


def _json_default(value: object) -> object:
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    return str(value)


async def record_change(
    db: AsyncSession,
    *,
    archive_id: uuid.UUID | None,
    entity: str,
    entity_id: str,
    field_name: str,
    old_value: object,
    new_value: object,
    operator: Operator,
    reason: str | None = None,
) -> None:
    """写一条变更记录（不提交事务）。"""
    db.add(
        ArchiveChangeLog(
            archive_id=archive_id,
            entity=entity,
            entity_id=entity_id,
            field_name=field_name,
            old_value=serialize_value(old_value),
            new_value=serialize_value(new_value),
            operator_type=operator.type,
            operator_name=operator.name,
            operator_user_id=operator.user_id,
            reason=reason,
            changed_at=now(),
        )
    )
    await db.flush()
