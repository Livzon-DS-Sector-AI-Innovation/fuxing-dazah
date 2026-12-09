"""变更记录：入档后任何修改的唯一留痕入口。

「数据入档后固定，不开放补录，任何修改都要留记录（原值、新值、操作人、时间、
原因）」——本模块的 record_change 是写变更记录的唯一函数；会修改档案或配置的
路径都必须经它，不允许存在不留痕的修改路径。

不留痕的只有「运行状态」：中转表同步状态与出错信息、卡片的投递状态、授权状态、
权限初始化的出错信息。它们由系统按执行结果刷新，不是人对档案或配置的修改。

changed_at 由应用层逐行写入：数据库的 now() 在同一事务里是同一个值，一次更正
改了多个字段会得到几条时间完全相同的记录，无法排序。
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.time import now
from app.modules.safety.models import ArchiveChangeLog
from app.platform.identity.models import User

# 实体类型
ENTITY_ARCHIVE = "archive"
ENTITY_LEVEL_PROGRESS = "level_progress"
ENTITY_DEPT_OFFICER = "dept_safety_officer"
ENTITY_MODULE_SETTING = "module_setting"
ENTITY_EXAM_SESSION = "exam_session"
ENTITY_SIGN_RECORD = "sign_record"
ENTITY_SIGNATURE_RETURN = "signature_return"

# 操作人类型
OPERATOR_USER = "user"
OPERATOR_SYSTEM = "system"
#: 在飞书卡片上点按钮的人
OPERATOR_FEISHU = "feishu"

SYSTEM_OPERATOR_NAME = "系统"
#: 后台配置维护的默认原因
CONFIG_MAINTENANCE_REASON = "后台配置维护"
#: 配置或账号后来补齐、系统自动回填档案时的原因
AUTO_REPAIR_REASON = "配置或账号补全后自动回填"


@dataclass(frozen=True, slots=True)
class Operator:
    """谁做的修改：平台用户、系统任务，或在卡片上点按钮的飞书用户。"""

    type: str
    name: str
    user_id: uuid.UUID | None = None
    feishu_user_id: str | None = None

    @classmethod
    def from_user(cls, user: User) -> Operator:
        return cls(OPERATOR_USER, user.name or "", user.id)

    @classmethod
    def system(cls) -> Operator:
        return cls(OPERATOR_SYSTEM, SYSTEM_OPERATOR_NAME)

    @classmethod
    def from_feishu(cls, name: str, feishu_user_id: str | None) -> Operator:
        return cls(OPERATOR_FEISHU, name, feishu_user_id=feishu_user_id)


def serialize_value(value: object) -> str | None:
    """把字段值存成文本：空值存 NULL，字符串、日期、小数原样，其余存 JSON。"""
    if value is None:
        return None
    if isinstance(value, str):
        return value
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return f"{value:f}"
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
            operator_feishu_user_id=operator.feishu_user_id,
            reason=reason,
            changed_at=now(),
        )
    )
    await db.flush()
