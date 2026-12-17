"""签字固化事件链模型：只追加的 SHA-256 哈希链。

归档固化（签字观测、归档冻结）与每日时间戳锚定的存证都落这张表。链沿
seq（PG identity 单调递增）从头走到尾；row_hash＝SHA-256(上一行 row_hash |
事件类型 | 规范 payload)。数据库层在迁移里建了 BEFORE UPDATE/DELETE 触发
器，任何改删直接报错——这张表只许 insert，应用层也不提供改删路径。
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import JSON, BigInteger, Identity, Index, String, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from app.shared.base_model import BaseModel


class SignatureEvent(BaseModel):
    """固化事件链的一行：签字观测、归档冻结、每日时间戳锚定。"""

    __tablename__ = "signature_events"
    __table_args__ = (
        Index("uq_safety_signature_events_seq", "seq", unique=True),
        Index("uq_safety_signature_events_row_hash", "row_hash", unique=True),
        Index("ix_safety_signature_events_archive_id", "archive_id"),
        {"schema": "safety"},
    )

    seq: Mapped[int] = mapped_column(
        BigInteger,
        Identity(),
        nullable=False,
        comment="链序（PG identity 单调递增；验证时按它从头走到尾）",
    )
    event_type: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        comment="事件类型（signature_observed 签字观测 / archive_frozen 归档冻结 / day_anchored 每日锚定）",
    )
    archive_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        nullable=True,
        comment="档案 id（training_archives.id，不建外键；锚定事件为空）",
    )
    prev_hash: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
        comment="上一行的 row_hash（创世行用全零）",
    )
    row_hash: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
        comment="本行哈希＝SHA-256(prev_hash|event_type|规范 payload)",
    )
    payload: Mapped[dict[str, Any]] = mapped_column(
        JSON,
        nullable=False,
        comment="事件内容（验证时按同一规范序列化重算 row_hash）",
    )
