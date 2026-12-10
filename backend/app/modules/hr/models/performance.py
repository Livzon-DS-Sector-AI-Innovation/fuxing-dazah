"""月度绩效考核 ORM 模型。"""

from datetime import datetime
from uuid import UUID

from sqlalchemy import DateTime, Float, ForeignKey, Index, Integer, String
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.shared.base_model import BaseModel


class MonthlyPerformanceEvaluation(BaseModel):
    """月度部门负责人绩效考核主表"""

    __tablename__ = "monthly_performance_evaluations"
    __table_args__ = (
        Index("ix_mpe_department", "department"),
        Index("ix_mpe_month", "evaluation_month"),
        Index("ix_mpe_status", "status"),
        {"schema": "hr"},
    )

    department: Mapped[str] = mapped_column(
        String(128), nullable=False, comment="部门名称"
    )
    department_head: Mapped[str] = mapped_column(
        String(64), nullable=False, comment="部门负责人姓名"
    )
    evaluator_leader: Mapped[str | None] = mapped_column(
        String(64), nullable=True, comment="分管领导姓名"
    )
    evaluation_month: Mapped[str] = mapped_column(
        String(7), nullable=False, comment="考核月份 YYYY-MM"
    )
    headcount: Mapped[int | None] = mapped_column(
        Integer, nullable=True, comment="考核定编"
    )
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="draft", server_default="draft",
        comment="状态: draft/self_submitted/leader_scored/confirmed",
    )
    self_submitted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, comment="自评提交时间"
    )
    leader_submitted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, comment="领导评分提交时间"
    )
    final_score: Mapped[float | None] = mapped_column(
        Float, nullable=True, comment="部门加权总分（多项目评分保存后自动计算）"
    )

    items: Mapped[list["PerformanceEvaluationItem"]] = relationship(
        "PerformanceEvaluationItem", back_populates="evaluation",
        lazy="select", cascade="all, delete-orphan",
    )


class PerformanceEvaluationItem(BaseModel):
    """绩效考核指标明细"""

    __tablename__ = "performance_evaluation_items"
    __table_args__ = (
        Index("ix_pei_evaluation_id", "evaluation_id"),
        {"schema": "hr"},
    )

    evaluation_id: Mapped[UUID] = mapped_column(
        ForeignKey("hr.monthly_performance_evaluations.id"),
        nullable=False, comment="关联考核主表",
    )
    category: Mapped[str] = mapped_column(
        String(16), nullable=False, default="key_work",
        comment="类别: key_work/routine_work/reward_penalty",
    )
    indicator: Mapped[str] = mapped_column(
        String(256), nullable=False, comment="考核指标"
    )
    standard: Mapped[str | None] = mapped_column(
        String(512), nullable=True, comment="考核标准/目标"
    )
    weight: Mapped[float] = mapped_column(
        Float, nullable=False, default=0, comment="权重(%)"
    )
    self_score: Mapped[float | None] = mapped_column(
        Float, nullable=True, comment="自评分"
    )
    leader_score: Mapped[float | None] = mapped_column(
        Float, nullable=True, comment="分管领导评分"
    )
    final_score: Mapped[float | None] = mapped_column(
        Float, nullable=True, comment="核定分"
    )
    completion: Mapped[str | None] = mapped_column(
        String(512), nullable=True, comment="完成情况"
    )
    sort_order: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0", comment="排序"
    )

    evaluation: Mapped["MonthlyPerformanceEvaluation"] = relationship(
        "MonthlyPerformanceEvaluation", back_populates="items",
    )


class PerformanceCategory(BaseModel):
    """考核项目配置（环保/安全/质量/人才/生产/综合 等）"""

    __tablename__ = "performance_categories"
    __table_args__ = (
        Index("ix_pc_is_active", "is_active"),
        {"schema": "hr"},
    )

    name: Mapped[str] = mapped_column(
        String(64), nullable=False, comment="考核项目名称"
    )
    weight: Mapped[float] = mapped_column(
        Float, nullable=False, default=0, comment="权重(%)"
    )
    evaluator: Mapped[str | None] = mapped_column(
        String(64), nullable=True, comment="项目负责人姓名"
    )
    is_active: Mapped[bool] = mapped_column(
        default=True, server_default="true", comment="是否启用"
    )
    sort_order: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0", comment="排序"
    )


class PerformanceDeptWeight(BaseModel):
    """各部门 × 考核项目 的权重配置"""

    __tablename__ = "performance_dept_weights"
    __table_args__ = (
        Index("ix_pdw_category_dept", "category_id", "department"),
        {"schema": "hr"},
    )

    category_id: Mapped[UUID] = mapped_column(
        ForeignKey("hr.performance_categories.id"),
        nullable=False, comment="关联考核项目",
    )
    department: Mapped[str] = mapped_column(
        String(128), nullable=False, comment="部门名称"
    )
    weight: Mapped[float] = mapped_column(
        Float, nullable=False, default=0, comment="该部门此项目权重(%)"
    )


class PerformanceCategoryScore(BaseModel):
    """各部门 × 考核项目 × 月度 的评分明细（含部门独立权重）"""

    __tablename__ = "performance_category_scores"
    __table_args__ = (
        Index("ix_pcs_evaluation_id", "evaluation_id"),
        Index("ix_pcs_category_id", "category_id"),
        {"schema": "hr"},
    )

    evaluation_id: Mapped[UUID] = mapped_column(
        ForeignKey("hr.monthly_performance_evaluations.id"),
        nullable=False, comment="关联考核主表",
    )
    category_id: Mapped[UUID] = mapped_column(
        ForeignKey("hr.performance_categories.id"),
        nullable=False, comment="关联考核项目",
    )
    weight: Mapped[float] = mapped_column(
        Float, nullable=False, default=0, comment="该部门此项目权重(%)"
    )
    score: Mapped[float | None] = mapped_column(
        Float, nullable=True, comment="分数(0-100)"
    )
    scored_by: Mapped[str | None] = mapped_column(
        String(64), nullable=True, comment="评分人"
    )
    scored_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, comment="评分时间"
    )
