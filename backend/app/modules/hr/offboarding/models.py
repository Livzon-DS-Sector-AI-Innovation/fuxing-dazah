"""离职管理 ORM 模型：台账保存视图 + 导出留痕。

离职管理只剩「离职台账」（飞书离职人员管理表同步 + 补开证明）——行数据在
hr.departure_records（models/records.py），签署情况在平台的签字记录里；这里只有
台账自己的两张附属表。
"""

from typing import Any
from uuid import UUID

from sqlalchemy import JSON, Boolean, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.shared.base_model import BaseModel


class DepartureSavedView(BaseModel):
    """离职台账保存视图：个人维度，筛选条件与导出字段一键调用。"""

    __tablename__ = "departure_saved_views"
    __table_args__ = (
        Index("ix_departure_views_owner", "owner_user_id"),
        {"schema": "hr"},
    )

    owner_user_id: Mapped[UUID] = mapped_column(nullable=False, comment="归属用户ID")
    name: Mapped[str] = mapped_column(String(64), nullable=False, comment="视图名称")
    filters: Mapped[dict[str, Any] | None] = mapped_column(
        JSON, nullable=True, comment="筛选条件（键=后端筛选参数名）",
    )
    columns: Mapped[list[Any] | None] = mapped_column(
        JSON, nullable=True, comment="导出字段 key 列表",
    )
    is_default: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false", comment="默认视图",
    )


class HrExportLog(BaseModel):
    """HR 台账导出留痕（通用设计，module 区分台账；需求「导出行为留存记录」）。"""

    __tablename__ = "export_logs"
    __table_args__ = (
        Index("ix_export_logs_module", "module"),
        Index("ix_export_logs_created_at", "created_at"),
        {"schema": "hr"},
    )

    module: Mapped[str] = mapped_column(String(32), nullable=False, comment="台账: departure 起步")
    operator_id: Mapped[UUID | None] = mapped_column(nullable=True, comment="操作人用户ID")
    operator_name: Mapped[str | None] = mapped_column(
        String(64), nullable=True, comment="操作人姓名",
    )
    filters: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True, comment="筛选条件")
    columns: Mapped[list[Any] | None] = mapped_column(JSON, nullable=True, comment="导出字段")
    row_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0", comment="导出条数",
    )
    note: Mapped[str | None] = mapped_column(Text, nullable=True, comment="备注")
