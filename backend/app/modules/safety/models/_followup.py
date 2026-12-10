"""催办留痕模型：每次实际发出的催办一条（档案、情形、收件人、等待时长、动作）。

运行流水，不是档案内容——不进变更记录。同一（档案，情形，第几次）活行唯一：
催办的去重键 occurrence 从这里的条数推出来，软删不留（清理随软删口径）。
无外键约束。
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import DateTime, Index, Integer, String, Uuid
from sqlalchemy import text as sa_text
from sqlalchemy.orm import Mapped, mapped_column

from app.shared.base_model import BaseModel

#: 活行唯一（排除软删）
NOT_DELETED = sa_text("is_deleted = false")


class FollowupLog(BaseModel):
    """一条催办留痕。"""

    __tablename__ = "followup_logs"
    __table_args__ = (
        Index(
            "uq_safety_followup_logs_archive_situation_occurrence",
            "archive_id",
            "situation",
            "occurrence",
            unique=True,
            postgresql_where=NOT_DELETED,
        ),
        Index("ix_safety_followup_logs_archive_id", "archive_id"),
        {"schema": "safety"},
    )

    archive_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        nullable=True,
        comment="档案 id（training_archives.id，不建外键）；全局情形（取分链路异常）为空",
    )
    situation: Mapped[str] = mapped_column(
        String(length=32),
        nullable=False,
        comment="情形码（unreached/team_confirm/task_not_scheduled/…）",
    )
    occurrence: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        comment="第几次催办（该档案该情形从 1 递增；去重键的最后一截）",
    )
    recipient_name: Mapped[str | None] = mapped_column(
        String(length=64),
        nullable=True,
        comment="收件人姓名（解析不到时为空）",
    )
    recipient_user_id: Mapped[str | None] = mapped_column(
        String(length=128),
        nullable=True,
        comment="收件人飞书 user_id",
    )
    wait_text: Mapped[str] = mapped_column(
        String(length=64),
        nullable=False,
        comment="卡面上的等待时长文案（如「已等待 3 天」）",
    )
    action: Mapped[str] = mapped_column(
        String(length=64),
        nullable=False,
        comment="动作摘要（重发任务卡/重发签字卡/通知卡…）",
    )
    reminded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        comment="催办入队时间（重复催办的间隔从最近一条算起）",
    )
