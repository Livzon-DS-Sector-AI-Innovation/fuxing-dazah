"""配置类模型：培训内容清单、部门安全员、模块设置。"""

from __future__ import annotations

from sqlalchemy import Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.modules.safety.models._shared import NOT_DELETED
from app.shared.base_model import BaseModel


class TrainingContentItem(BaseModel):
    """培训内容清单：按级次预置，条目文字为清单原文。"""

    __tablename__ = "training_content_items"
    __table_args__ = (
        Index(
            "uq_safety_training_content_items_level_item_version",
            "level_code",
            "item_no",
            "version",
            unique=True,
            postgresql_where=NOT_DELETED,
        ),
        {"schema": "safety"},
    )

    level_code: Mapped[str] = mapped_column(String(16), nullable=False, comment="级次")
    item_no: Mapped[int] = mapped_column(Integer, nullable=False, comment="条目序号")
    text: Mapped[str] = mapped_column(Text, nullable=False, comment="条目文字（清单原文）")
    version: Mapped[str] = mapped_column(String(32), nullable=False, comment="清单版本")


class DeptSafetyOfficer(BaseModel):
    """部门 → 分管安全员配置：部门级培训师按它取。"""

    __tablename__ = "dept_safety_officers"
    __table_args__ = (
        Index(
            "uq_safety_dept_safety_officers_department",
            "department_name",
            unique=True,
            postgresql_where=NOT_DELETED,
        ),
        {"schema": "safety"},
    )

    department_name: Mapped[str] = mapped_column(
        String(64), nullable=False, comment="部门名（归一后）"
    )
    leader_name: Mapped[str | None] = mapped_column(
        String(64), nullable=True, comment="部门负责人"
    )
    supervising_leader_name: Mapped[str | None] = mapped_column(
        String(64), nullable=True, comment="分管领导"
    )
    safety_officer_name: Mapped[str | None] = mapped_column(
        String(64), nullable=True, comment="分管安全员（空＝未配置，需补正）"
    )


class ModuleSetting(BaseModel):
    """模块设置（键值）。业务配置进数据库，不进环境变量。"""

    __tablename__ = "module_settings"
    __table_args__ = (
        Index(
            "uq_safety_module_settings_key",
            "key",
            unique=True,
            postgresql_where=NOT_DELETED,
        ),
        {"schema": "safety"},
    )

    key: Mapped[str] = mapped_column(String(64), nullable=False, comment="设置键")
    value: Mapped[str] = mapped_column(
        Text, nullable=False, server_default="", comment="设置值（标量或 JSON 文本）"
    )
    description: Mapped[str | None] = mapped_column(String(256), nullable=True, comment="说明")
