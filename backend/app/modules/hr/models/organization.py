"""组织架构 ORM 模型：部门、职位、编制。"""

from datetime import date

from sqlalchemy import Date, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.shared.base_model import BaseModel


class HrDepartment(BaseModel):
    __tablename__ = "departments"
    __table_args__ = (
        Index("ix_departments_code", "code"),
        {"schema": "hr"},
    )

    name: Mapped[str] = mapped_column(String(64), nullable=False, comment="部门名称")
    code: Mapped[str] = mapped_column(
        String(32), unique=True, nullable=False, comment="部门编码"
    )
    description: Mapped[str | None] = mapped_column(
        String(256), nullable=True, comment="部门描述"
    )
    department_manager_name: Mapped[str | None] = mapped_column(
        String(64), nullable=True, comment="部门负责人（转正审批第二级）"
    )
    supervising_leader_name: Mapped[str | None] = mapped_column(
        String(64), nullable=True, comment="分管领导（转正审批第三级）"
    )

    # 非表列（普通类属性，不映射）：部门列表逐行算出的在册人数，由 DepartmentService 填充
    employee_count: int = 0


class HrPosition(BaseModel):
    """部门职位表：按部门存储可选职位列表"""
    __tablename__ = "positions"
    __table_args__ = (
        Index("ix_positions_department", "department"),
        {"schema": "hr"},
    )

    department: Mapped[str] = mapped_column(
        String(128), nullable=False, comment="部门名称"
    )
    name: Mapped[str] = mapped_column(
        String(128), nullable=False, comment="职位名称"
    )
    sort_order: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0", comment="排序"
    )
    headcount: Mapped[int | None] = mapped_column(
        Integer, nullable=True, comment="编制人数（人力看板编制达成率依据）"
    )
    # 招聘岗位信息：每个岗位一份可复用的岗位描述。新建岗位需求时带出到需求上（需求存的是当时的副本，可单独改）
    recruitment_duties: Mapped[str | None] = mapped_column(
        Text, nullable=True, comment="招聘岗位信息：岗位职责"
    )
    recruitment_requirements: Mapped[str | None] = mapped_column(
        Text, nullable=True, comment="招聘岗位信息：任职要求"
    )


class HeadcountPlan(BaseModel):
    """部门定编表：随员工档案同步从飞书多维表格「定编数」表单向拉取。

    现有人数/缺编不在本表存储：页面按 hr.employees 实时统计（口径更准），
    飞书手填的「现有人数」仅留档 source_current_count 供对账参考。
    """

    __tablename__ = "headcount_plans"
    __table_args__ = (
        UniqueConstraint("department", name="uq_headcount_plans_department"),
        Index("ix_headcount_plans_record_id", "feishu_record_id"),
        {"schema": "hr"},
    )

    department: Mapped[str] = mapped_column(
        String(64), nullable=False, comment="部门名称（与定编表一致）"
    )
    department_quota: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0",
        comment="部门定编人数",
    )
    position_detail: Mapped[str] = mapped_column(
        Text, nullable=False, default="", server_default="",
        comment="岗位明细原文（如「经理×1; 副经理×1」）",
    )
    sort_order: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0", comment="排序"
    )
    source_current_count: Mapped[int | None] = mapped_column(
        Integer, nullable=True, comment="飞书表手填「现有人数」（仅参考，不做计算口径）"
    )
    feishu_record_id: Mapped[str | None] = mapped_column(
        String(32), nullable=True, comment="飞书多维表格 record_id"
    )
    feishu_synced_at: Mapped[date | None] = mapped_column(
        Date, nullable=True, comment="上次飞书同步时间"
    )
