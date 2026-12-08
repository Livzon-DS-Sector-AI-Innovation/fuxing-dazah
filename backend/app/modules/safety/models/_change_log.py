"""变更记录模型：只增不改。"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import DateTime, Index, String, Text, Uuid, func
from sqlalchemy.orm import Mapped, mapped_column

from app.shared.base_model import BaseModel


class ArchiveChangeLog(BaseModel):
    """变更记录：任何修改档案数据的路径都必须在这里留一行（原值、新值、操作人、时间、原因）。"""

    __tablename__ = "archive_change_logs"
    __table_args__ = (
        Index("ix_safety_archive_change_logs_archive_id", "archive_id"),
        {"schema": "safety"},
    )

    archive_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), nullable=True, comment="档案 id（配置类变更为空）"
    )
    entity: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        comment="实体：archive/level_progress/dept_safety_officer/module_setting",
    )
    entity_id: Mapped[str] = mapped_column(
        String(64), nullable=False, comment="实体 id：档案/进度行 id、部门名或设置键"
    )
    field_name: Mapped[str] = mapped_column(String(64), nullable=False, comment="被修改的字段")
    old_value: Mapped[str | None] = mapped_column(Text, nullable=True, comment="原值")
    new_value: Mapped[str | None] = mapped_column(Text, nullable=True, comment="新值")
    operator_type: Mapped[str] = mapped_column(
        String(16), nullable=False, comment="操作人类型：user/system"
    )
    operator_name: Mapped[str] = mapped_column(
        String(64), nullable=False, comment="操作人姓名（系统任务记「系统」）"
    )
    operator_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), nullable=True, comment="操作人平台用户 id"
    )
    operator_feishu_user_id: Mapped[str | None] = mapped_column(
        String(128), nullable=True, comment="操作人飞书 user_id（在卡片上点按钮的人）"
    )
    reason: Mapped[str | None] = mapped_column(String(256), nullable=True, comment="修改原因")
    changed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        comment="变更时间",
    )
