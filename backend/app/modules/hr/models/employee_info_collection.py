"""新员工信息收集 ORM 模型。"""

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import JSON, DateTime, ForeignKey, Index, String, text
from sqlalchemy.orm import Mapped, mapped_column

from app.shared.base_model import BaseModel


class EmployeeInfoCollection(BaseModel):
    """新员工基本信息自填收集任务。

    HR 发起 → 机器人私发表单卡片 → 员工飞书内提交（回调 upsert form_data）
    → HR 审核采纳（写飞书 Base 源表，同步链路拉回档案）或驳回（重发卡片）。
    同一员工同时只允许一个进行中任务（sent/submitted，部分唯一索引保证）。
    """

    __tablename__ = "employee_info_collections"
    __table_args__ = (
        Index(
            "uq_eic_employee_active",
            "employee_id",
            unique=True,
            postgresql_where=text("status IN ('sent', 'submitted') AND is_deleted = false"),
        ),
        {"schema": "hr"},
    )

    employee_id: Mapped[UUID] = mapped_column(
        ForeignKey("hr.employees.id"),
        nullable=False, comment="员工档案ID",
    )
    open_id: Mapped[str] = mapped_column(String(64), nullable=False, comment="卡片接收人飞书open_id")
    card_message_id: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="表单卡片消息ID")
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="sent", server_default="sent",
        comment="sent已发待填/submitted已提交待审/approved已采纳/rejected已驳回",
    )
    form_data: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=True, comment="员工提交的字段值 {orm字段: 值}")
    reject_reason: Mapped[str | None] = mapped_column(String(256), nullable=True, comment="驳回原因")
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, comment="员工提交时间")
    reviewed_by: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="审核人")
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, comment="审核时间")
