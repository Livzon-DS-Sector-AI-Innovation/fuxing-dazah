"""系统设置 ORM 模型：KV 设置、邮件日志、多部门访问授权。"""

from uuid import UUID

from sqlalchemy import JSON, ForeignKey, Index, String, Text, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column

from app.shared.base_model import BaseModel


class SystemSetting(BaseModel):
    """系统设置键值表"""

    __tablename__ = "system_settings"
    __table_args__ = (
        UniqueConstraint("key"),
        Index("ix_system_settings_key", "key", unique=True),
        {"schema": "hr"},
    )

    key: Mapped[str] = mapped_column(String(64), nullable=False, comment="配置键")
    value: Mapped[str] = mapped_column(Text, server_default="", nullable=False, comment="配置值")
    description: Mapped[str | None] = mapped_column(String(256), nullable=True, comment="说明")


class EmailLog(BaseModel):
    """邮件发送日志"""

    __tablename__ = "email_logs"
    __table_args__ = (
        Index("ix_email_logs_employee_id", "employee_id"),
        {"schema": "hr"},
    )

    email_type: Mapped[str] = mapped_column(String(32), nullable=False, comment="类型: offer / departure_cert")
    employee_id: Mapped[UUID | None] = mapped_column(ForeignKey("hr.employees.id"), nullable=True, comment="员工ID")
    employee_name: Mapped[str | None] = mapped_column(String(64), nullable=True)
    recipient: Mapped[str] = mapped_column(String(256), nullable=False, comment="收件邮箱")
    subject: Mapped[str] = mapped_column(String(256), nullable=False, comment="邮件主题")
    status: Mapped[str] = mapped_column(String(16), server_default="sent", nullable=False, comment="sent / failed")
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True, comment="失败原因")


class HrUserDepartmentAccess(BaseModel):
    """多部门访问权限：允许用户访问其本部门之外的其他部门数据。"""

    __tablename__ = "user_department_access"
    __table_args__ = (
        Index("ix_uda_user_id", "user_id"),
        Index("uq_uda_user_dept_active", "user_id", "department", unique=True,
              postgresql_where=text("is_deleted = false")),
        {"schema": "hr"},
    )

    user_id: Mapped[UUID] = mapped_column(nullable=False, comment="用户ID (identity.users)")
    department: Mapped[str] = mapped_column(String(128), nullable=False, comment="可访问的部门名称")
    # 可管理内容：空 = 全部内容；取值见 hr.grant_scopes.GRANT_SCOPES。培训人员名单是基础项，不用列在这里
    scopes: Mapped[list[str] | None] = mapped_column(
        JSON, nullable=True,
        comment="可管理内容（空=全部）；培训人员名单恒生效，其余取值见 grant_scopes",
    )
    # 品种限定：空 = 不限定；非空 = 这个部门里只能看到/操作这些品种关联的人员
    # （匹配口径 = 名单的品种 ∪ 兼任品种，顿号拆单项；没填品种的人匹配不上，2026-12-17 起
    # 不再放行。规则见 employee_sync/variety_scope；下面的列注释还是建表时的话术，
    # 没为它单独加纯注释迁移）
    varieties: Mapped[list[str] | None] = mapped_column(
        JSON, nullable=True,
        comment="品种限定（空=不限定）；匹配=名单品种∪兼任品种，没填品种的人恒可见",
    )
    # 指定人员：空 = 没有；非空 = 这些工号的人在本授权下恒可见，不受品种限定、也不受部门限制
    # （兼任在别处体现的人：名单的体现部门/实际部门都不在授权部门里，部门规则带不进来）
    employee_numbers: Mapped[list[str] | None] = mapped_column(
        JSON, nullable=True,
        comment="指定人员（工号，空=无）；这些人恒可见，不受品种限定与部门限制",
    )
