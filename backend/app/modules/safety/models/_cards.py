"""发卡出口与回调收件箱模型。

出口表先入库再发送：状态机推进时只往这里插一行，发送器按表发送，可重试、不重发。
收件箱先落库再处理：长连接收到卡片回调先写进这里并应答，再异步处理，失败可重试、不丢。
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import JSON, DateTime, Index, Integer, String, Text, Uuid, text
from sqlalchemy.orm import Mapped, mapped_column

from app.modules.safety.constants import (
    DELIVERY_PENDING,
    EVENT_RECEIVED,
)
from app.modules.safety.models._shared import NOT_DELETED
from app.shared.base_model import BaseModel


class CardDelivery(BaseModel):
    """一张待发／已发的卡：档案、级次、类型、收件人、消息与发送状态。"""

    __tablename__ = "card_deliveries"
    __table_args__ = (
        Index(
            "uq_safety_card_deliveries_dedupe_key",
            "dedupe_key",
            unique=True,
            postgresql_where=NOT_DELETED,
        ),
        Index(
            "uq_safety_card_deliveries_message_id",
            "message_id",
            unique=True,
            postgresql_where=text("message_id IS NOT NULL AND is_deleted = false"),
        ),
        Index("ix_safety_card_deliveries_archive_id", "archive_id"),
        Index("ix_safety_card_deliveries_status_next", "status", "next_attempt_at"),
        {"schema": "safety"},
    )

    archive_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        nullable=True,
        comment="档案 id（training_archives.id，不建外键；与档案无关的卡为空）",
    )
    card_type: Mapped[str] = mapped_column(String(32), nullable=False, comment="卡片类型")
    level_code: Mapped[str | None] = mapped_column(
        String(16), nullable=True, comment="级次（与级次无关的卡为空）"
    )
    audience: Mapped[str] = mapped_column(
        String(32), nullable=False, comment="受众：employee/company_trainer/dept_trainer/team_trainer/safety_office/result"
    )
    dedupe_key: Mapped[str] = mapped_column(
        String(120), nullable=False, comment="去重键：同一个键只存在一行，同一张卡不重发"
    )
    payload: Mapped[dict[str, Any] | None] = mapped_column(
        JSON, nullable=True, comment="卡片参数（如待补正的原因、结果卡的文字）"
    )
    recipient_feishu_user_id: Mapped[str | None] = mapped_column(
        String(128), nullable=True, comment="收件人飞书 user_id（发送时确定）"
    )
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default=DELIVERY_PENDING, comment="发送状态"
    )
    attempts: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0", comment="已尝试发送次数"
    )
    next_attempt_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, comment="最早可发送时间（退避或静默时段）"
    )
    claimed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, comment="开始发送的时间（判断丢失用）"
    )
    message_id: Mapped[str | None] = mapped_column(
        String(64), nullable=True, comment="发出后的消息 id"
    )
    error: Mapped[str | None] = mapped_column(Text, nullable=True, comment="最近一次出错信息")
    sent_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, comment="送达时间"
    )


class CardEventLog(BaseModel):
    """一条卡片回调：原始载荷、解析出的关键字段与处理状态。"""

    __tablename__ = "card_callback_events"
    __table_args__ = (
        Index(
            "uq_safety_card_callback_events_event_id",
            "event_id",
            unique=True,
            postgresql_where=text("event_id IS NOT NULL AND is_deleted = false"),
        ),
        Index("ix_safety_card_callback_events_message_id", "message_id"),
        Index("ix_safety_card_callback_events_status_next", "status", "next_attempt_at"),
        {"schema": "safety"},
    )

    event_id: Mapped[str | None] = mapped_column(
        String(128), nullable=True, comment="飞书事件 id（事件头里的；旧格式卡片回调没有）"
    )
    event_type: Mapped[str] = mapped_column(
        String(64), nullable=False, comment="事件类型（card.action.trigger 或 card）"
    )
    message_id: Mapped[str | None] = mapped_column(
        String(64), nullable=True, comment="被点击的卡片消息 id"
    )
    delivery_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), nullable=True, comment="对应的发卡出口行 id（处理时回填）"
    )
    archive_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), nullable=True, comment="档案 id（处理时回填）"
    )
    action_name: Mapped[str | None] = mapped_column(
        String(64), nullable=True, comment="按钮动作名"
    )
    operator_feishu_user_id: Mapped[str | None] = mapped_column(
        String(128), nullable=True, comment="点按钮的人的飞书 user_id"
    )
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, comment="原始事件")
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default=EVENT_RECEIVED, comment="处理状态"
    )
    attempts: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0", comment="已尝试处理次数"
    )
    next_attempt_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, comment="失败后最早可重试时间"
    )
    result: Mapped[str | None] = mapped_column(
        String(256), nullable=True, comment="处理结果（给人的提示语）"
    )
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True, comment="最近一次出错信息")
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, comment="收到时间"
    )
    processed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, comment="处理完成时间"
    )
