"""系统设置请求模型。"""

from typing import Any
from uuid import UUID

from pydantic import BaseModel, Field, RootModel


class SystemSettingsUpdate(RootModel[dict[str, Any]]):
    """保存系统设置请求体：键为配置键、值为任意 JSON 值（存储时统一字符串化）。"""


# ─── 邮件通知记录（offer / 离职证明发送日志） ───


class NotificationLogBatchDelete(BaseModel):
    ids: list[UUID] = Field(min_length=1, max_length=200, description="要删除的通知记录 id")
