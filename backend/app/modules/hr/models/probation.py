"""试用期转正相关 ORM 模型。"""

from datetime import date, datetime
from uuid import UUID

from sqlalchemy import (
    Boolean,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.shared.base_model import BaseModel


class ProbationReview(BaseModel):
    """试用期转正评估：直属上级评 → 部门经理审 → 分管领导审（飞书卡片逐级流转）。

    三级全同意自动生效（回写源表「员工性质」=正式，同步派生将产出在职，
    避免每日对账把本地在职打回试用期）；直属上级「不通过」或后级「退回」
    直接完结；HR 可对 pending_step3 记录在面板兜底确认生效（源表回写失败
    重试入口）。延长 = 写 probation_end_date 后重走一轮。
    """

    __tablename__ = "probation_reviews"
    __table_args__ = (
        Index(
            "uq_pr_employee_active",
            "employee_id",
            unique=True,
            postgresql_where=text(
                "status IN ('pending_step1', 'pending_step2', 'pending_step3') AND is_deleted = false"
            ),
        ),
        {"schema": "hr"},
    )

    employee_id: Mapped[UUID] = mapped_column(
        ForeignKey("hr.employees.id"),
        nullable=False, comment="员工档案ID",
    )
    current_step: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default="1",
        comment="当前审批级: 1直属上级/2部门经理/3分管领导",
    )
    # ── 三级审批人（平台卡流程发起时解析保存；飞书原生发起时留空）──
    direct_manager_name: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="直属上级姓名")
    direct_manager_open_id: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="直属上级飞书open_id")
    dept_manager_name: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="部门经理姓名")
    dept_manager_open_id: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="部门经理飞书open_id")
    leader_name: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="分管领导姓名")
    leader_open_id: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="分管领导飞书open_id")
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="pending_step1", server_default="pending_step1",
        comment="pending_step1直属上级待评/pending_step2部门经理待审/pending_step3分管领导待审"
                "/effective已生效/rejected未通过或退回/cancelled已取消",
    )
    # ── 第一级：直属上级评估 ──
    conclusion: Mapped[str | None] = mapped_column(
        String(8), nullable=True, comment="直属上级结论: 通过/延长/不通过",
    )
    comment: Mapped[str | None] = mapped_column(Text, nullable=True, comment="直属上级评语")
    proposed_probation_end: Mapped[date | None] = mapped_column(
        Date, nullable=True, comment="延长时建议的新到期日",
    )
    direct_manager_decided_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, comment="直属上级提交时间",
    )
    # ── 第二级：部门经理审批 ──
    dept_manager_decision: Mapped[str | None] = mapped_column(
        String(8), nullable=True, comment="部门经理审批: 同意/退回",
    )
    dept_manager_comment: Mapped[str | None] = mapped_column(Text, nullable=True, comment="部门经理审批意见")
    dept_manager_decided_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, comment="部门经理审批时间",
    )
    # ── 第三级：分管领导审批 ──
    leader_decision: Mapped[str | None] = mapped_column(
        String(8), nullable=True, comment="分管领导审批: 同意/退回",
    )
    leader_comment: Mapped[str | None] = mapped_column(Text, nullable=True, comment="分管领导审批意见")
    leader_decided_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, comment="分管领导审批时间",
    )
    hr_note: Mapped[str | None] = mapped_column(String(256), nullable=True, comment="HR 附注/生效回写重试说明")
    reviewed_by: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="HR 操作人（兜底生效/取消）")
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, comment="HR 操作时间")
    # ── 员工飞书原生发起（转正申请审批流程）──
    source: Mapped[str] = mapped_column(
        String(16), nullable=False, default="platform", server_default="platform",
        comment="流程来源: platform 平台三级卡片 / feishu 员工飞书原生审批发起",
    )
    feishu_instance_code: Mapped[str | None] = mapped_column(
        String(64), nullable=True, comment="飞书原生审批实例码（source=feishu）",
    )
    current_node: Mapped[str | None] = mapped_column(
        String(64), nullable=True, comment="飞书审批当前节点名（approval_task 事件同步）",
    )
    employee_summary: Mapped[str | None] = mapped_column(
        Text, nullable=True, comment="员工个人总结（飞书表单回读）",
    )
    safety_exam_note: Mapped[str | None] = mapped_column(
        String(256), nullable=True, comment="安全考试情况（飞书表单回读，重点岗位跟进用）",
    )
    extend_requested: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false",
        comment="部门经理建议延长试用期（并行补充卡片，不阻塞飞书审批）",
    )
    extend_card_sent: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false",
        comment="延长建议卡片已私发（approval_task 事件重复到达防重发）",
    )
    extend_to: Mapped[date | None] = mapped_column(
        Date, nullable=True, comment="建议延长至",
    )
    extend_by: Mapped[str | None] = mapped_column(
        String(64), nullable=True, comment="延长建议人（部门经理）",
    )
    extend_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, comment="延长建议提交时间",
    )
    # ── 部门经理评估意见（飞书审批「部门经理审批」节点的并行补充卡片，不阻塞审批）──
    manager_conclusion: Mapped[str | None] = mapped_column(
        String(16), nullable=True, comment="评估结论: agree同意转正/extend建议延长",
    )
    manager_opinion: Mapped[str | None] = mapped_column(
        Text, nullable=True, comment="评估意见（归入员工档案）",
    )
    manager_open_id: Mapped[str | None] = mapped_column(
        String(64), nullable=True, comment="评估意见提交人 open_id",
    )


class ProbationSafetyExam(BaseModel):
    """试用期安全考试结果（安全办线下组织后录入）。

    重点岗位入职满 60 天须参加安全办考试；有任一合格记录方可发起转正审批。
    """

    __tablename__ = "probation_safety_exams"
    __table_args__ = (
        Index("ix_pse_employee", "employee_id"),
        {"schema": "hr"},
    )

    employee_id: Mapped[UUID] = mapped_column(nullable=False, comment="员工档案ID")
    exam_date: Mapped[date] = mapped_column(Date, nullable=False, comment="考试日期")
    passed: Mapped[bool] = mapped_column(Boolean, nullable=False, comment="是否合格")
    score: Mapped[float | None] = mapped_column(Float, nullable=True, comment="分数")
    entered_by: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="录入人（安全办）")
    remark: Mapped[str | None] = mapped_column(String(256), nullable=True, comment="备注")


class ProbationRemindLog(BaseModel):
    """试用期节点提醒记录（每员工每类型只提醒一次，防重复轰炸）。"""

    __tablename__ = "probation_remind_logs"
    __table_args__ = (
        Index(
            "uq_prl_once",
            "employee_id", "remind_type",
            unique=True,
            postgresql_where=text("is_deleted = false"),
        ),
        {"schema": "hr"},
    )

    TYPE_SAFETY_EXAM_60D = "safety_exam_60d"
    TYPE_PROBATION_30D = "probation_30d"

    employee_id: Mapped[UUID] = mapped_column(nullable=False, comment="员工档案ID")
    remind_type: Mapped[str] = mapped_column(
        String(32), nullable=True,
        comment="提醒类型: safety_exam_60d满60天安全考试/probation_30d转正前30天",
    )
    reminded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, comment="提醒时间")
