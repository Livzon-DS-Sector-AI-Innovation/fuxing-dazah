"""招聘域 ORM 模型。"""

from datetime import date, datetime, time
from typing import Any
from uuid import UUID

from sqlalchemy import (
    JSON,
    Date,
    DateTime,
    Float,
    Index,
    Integer,
    String,
    Text,
    Time,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.shared.base_model import BaseModel


class ResumeScreeningResult(BaseModel):
    """AI 简历筛选结果：按岗位要求对 PDF 简历全文打分排名，辅助初筛过滤。

    报告结构对齐培训管理的《岗位适配度分析+复试推荐意见》范例，并按 HR 飞书
    AI 直聘筛选表补充：候选人信息卡片 / 核心评价一句话 / 四维分组打分 / 人才分类。
    """

    __tablename__ = "resume_screening_results"
    __table_args__ = (
        Index("ix_rsr_job_requirement", "job_requirement_id"),
        Index("ix_rsr_total_score", "total_score"),
        Index("ix_rsr_candidate", "candidate_id"),
        {"schema": "hr"},
    )

    job_requirement_id: Mapped[UUID] = mapped_column(nullable=False, comment="筛选时依据的岗位需求")
    # 岗位侧候选人简历直接初筛时回链候选人（上传初筛→转候选人的老链路为空）
    candidate_id: Mapped[UUID | None] = mapped_column(nullable=True, comment="关联的候选人（岗位侧直接初筛时回写）")
    # JD 快照：岗位要求后续被编辑也不影响历史筛选结果的解读
    jd_snapshot: Mapped[str] = mapped_column(Text, nullable=False, comment="筛选时的岗位要求文本快照")
    file_name: Mapped[str] = mapped_column(String(256), nullable=False, comment="简历文件名")
    resume_file_path: Mapped[str | None] = mapped_column(
        String(512), nullable=True, comment="简历 PDF 存储路径（转候选人时挂到 resume_url）",
    )
    candidate_name: Mapped[str | None] = mapped_column(
        String(64), nullable=True, comment="AI 从简历中识别的姓名",
    )
    core_evaluation: Mapped[str | None] = mapped_column(
        String(512), nullable=True, comment="核心评价一句话：优势+但书+待确认点（对齐 AI 直聘表）",
    )
    talent_category: Mapped[str | None] = mapped_column(
        String(2), nullable=True, comment="人才分类：A-关键人才/B-潜力人才/C-普通简历",
    )
    candidate_profile: Mapped[dict[str, Any] | None] = mapped_column(
        JSON, nullable=True,
        comment="候选人信息卡片（AI 结构化解析）：{education, school, major, current_position, "
                "current_company, expected_position, intended_city, work_years, age, gender, "
                "employment_status, skills, phone, email}",
    )
    dimension_assessment: Mapped[dict[str, Any] | None] = mapped_column(
        JSON, nullable=True,
        comment="能力维度评估：{组: [{label, text}]}，四组固定（专业能力/基础匹配/发展潜力/软实力），"
                "基础匹配项带 ✅/⚠️/❌ 标记",
    )
    match_report: Mapped[str | None] = mapped_column(
        Text, nullable=True,
        comment="候选人匹配度报告全文（信息卡片+评估概览+维度评估+综合结论，结构化字段拼装，可直接转发）",
    )

    total_score: Mapped[int] = mapped_column(Integer, nullable=False, comment="综合胜任度总分 0-100")
    recommendation: Mapped[str] = mapped_column(
        String(16), nullable=False, comment="推荐档位：强烈推荐/推荐/待定/不推荐",
    )
    # ── 适配度分析报告 ──
    advantages: Mapped[list[dict[str, Any]] | None] = mapped_column(
        JSON, nullable=True, comment="优势分析：[{title, detail}]",
    )
    flaws: Mapped[list[dict[str, Any]] | None] = mapped_column(
        JSON, nullable=True, comment="核心硬伤：[{title, detail}]",
    )
    score_table: Mapped[list[dict[str, Any]] | None] = mapped_column(
        JSON, nullable=True,
        comment="胜任度打分表：[{group, dimension, score, comment}]（四组固定：专业能力/基础匹配/发展潜力/软实力，组内维度按岗位定制）",
    )
    final_verdict: Mapped[str | None] = mapped_column(
        Text, nullable=True, comment="最终推荐意见结论（一句话）",
    )
    final_reasons: Mapped[list[str] | None] = mapped_column(
        JSON, nullable=True, comment="最终推荐意见支撑理由：[string]",
    )
    resume_excerpt: Mapped[str | None] = mapped_column(
        Text, nullable=True, comment="简历全文开头摘录（回看/复筛用）",
    )
    model_version: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="AI 模型版本")
    created_by_name: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="筛选操作人")


class JobRequirement(BaseModel):
    __tablename__ = "job_requirements"
    __table_args__ = (
        Index("ix_job_req_department", "department"),
        Index("ix_job_req_status", "status"),
        {"schema": "hr"},
    )

    position_name: Mapped[str] = mapped_column(String(64), nullable=False, comment="岗位名称")
    department: Mapped[str] = mapped_column(String(64), nullable=False, comment="需求部门")
    headcount: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1", comment="招聘人数")
    hired_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0", comment="已入职人数")
    requirements: Mapped[str | None] = mapped_column(Text, nullable=True, comment="岗位要求描述")
    duties: Mapped[str | None] = mapped_column(Text, nullable=True, comment="岗位职责描述（胜任度报告「岗位要求回顾」用）")
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="招聘中", server_default="招聘中", comment="招聘中/已关闭")
    urgency: Mapped[str | None] = mapped_column(String(8), nullable=True, comment="紧急程度")
    owner: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="用人部门负责人姓名")
    deadline: Mapped[date | None] = mapped_column(Date, nullable=True, comment="期望到岗日期")


class Candidate(BaseModel):
    __tablename__ = "candidates"
    __table_args__ = (
        Index("ix_candidates_status", "status"),
        Index("ix_candidates_email", "email"),
        Index("ix_candidates_job_requirement_id", "job_requirement_id"),
        {"schema": "hr"},
    )

    name: Mapped[str] = mapped_column(String(64), nullable=False, comment="姓名")
    phone: Mapped[str | None] = mapped_column(String(32), nullable=True, comment="手机")
    email: Mapped[str | None] = mapped_column(String(128), nullable=True, comment="邮箱")
    position: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="应聘岗位")
    department: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="部门")
    gender: Mapped[str | None] = mapped_column(String(8), nullable=True, comment="性别")
    school: Mapped[str | None] = mapped_column(String(128), nullable=True, comment="学校")
    education: Mapped[str | None] = mapped_column(String(16), nullable=True, comment="学历")
    major: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="专业")
    graduation_date: Mapped[date | None] = mapped_column(Date, nullable=True, comment="毕业时间")
    resume_url: Mapped[str | None] = mapped_column(String(512), nullable=True, comment="简历文件路径")
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="待筛选", server_default="待筛选", comment="状态: 待筛选/已筛选/待部门审核/面试中/已面试/录用中/已录用/待入职审批/已入职/已拒绝")
    recommendation_level: Mapped[str | None] = mapped_column(String(8), nullable=True, comment="推荐等级")
    match_report: Mapped[str | None] = mapped_column(Text, nullable=True, comment="匹配报告")
    job_requirement_id: Mapped[UUID | None] = mapped_column(nullable=True, comment="关联岗位需求")
    candidate_type: Mapped[str] = mapped_column(String(8), nullable=False, default="职能", server_default="职能", comment="候选人类型: 普工/职能")
    offer_status: Mapped[str | None] = mapped_column(String(16), nullable=True, comment="Offer状态: 已发送/已接受/已拒绝/已过期")
    offer_sent_at: Mapped[date | None] = mapped_column(Date, nullable=True, comment="Offer发送时间")
    source: Mapped[str | None] = mapped_column(String(32), nullable=True, comment="简历来源")
    expected_salary: Mapped[str | None] = mapped_column(String(32), nullable=True, comment="期望薪资")
    current_company: Mapped[str | None] = mapped_column(String(128), nullable=True, comment="当前公司")
    work_years: Mapped[int | None] = mapped_column(Integer, nullable=True, comment="工作年限")
    notes: Mapped[str | None] = mapped_column(Text, nullable=True, comment="备注")


class CandidateStatusLog(BaseModel):
    __tablename__ = "candidate_status_logs"
    __table_args__ = (
        Index("ix_csl_candidate_id", "candidate_id"),
        {"schema": "hr"},
    )

    candidate_id: Mapped[UUID] = mapped_column(nullable=False, comment="候选人ID")
    from_status: Mapped[str | None] = mapped_column(String(16), nullable=True, comment="原状态")
    to_status: Mapped[str] = mapped_column(String(16), nullable=False, comment="新状态")
    operator: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="操作人")
    remark: Mapped[str | None] = mapped_column(String(256), nullable=True, comment="备注")


class Interview(BaseModel):
    # 允许非 Mapped 注解存在（calendar_sync_error 为运行期属性，不映射列）
    __allow_unmapped__ = True
    __tablename__ = "interviews"
    __table_args__ = (
        Index("ix_interviews_candidate_id", "candidate_id"),
        Index("ix_interviews_interview_date", "interview_date"),
        Index("ix_interviews_interviewer_date", "interviewer", "interview_date"),
        {"schema": "hr"},
    )

    candidate_id: Mapped[UUID] = mapped_column(nullable=False, comment="候选人ID")
    job_requirement_id: Mapped[UUID | None] = mapped_column(nullable=True, comment="关联岗位需求")
    interview_type: Mapped[str] = mapped_column(String(16), nullable=False, default="初试", server_default="初试", comment="初试/复试/终试")
    interview_date: Mapped[date | None] = mapped_column(Date, nullable=True, comment="面试日期")
    start_time: Mapped[time | None] = mapped_column(Time, nullable=True, comment="面试开始时间（钟点）")
    end_time: Mapped[time | None] = mapped_column(Time, nullable=True, comment="面试结束时间（钟点）")
    interviewer: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="面试官")
    location: Mapped[str | None] = mapped_column(String(256), nullable=True, comment="面试地点")
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="待安排", server_default="待安排", comment="待安排/已安排/已完成/已取消")
    transcript_text: Mapped[str | None] = mapped_column(Text, nullable=True, comment="面试逐字稿（HR粘贴）")
    notes: Mapped[str | None] = mapped_column(Text, nullable=True, comment="备注")
    calendar_event_id: Mapped[str | None] = mapped_column(String(128), nullable=True, comment="飞书日历事件ID")
    # 面试官评分卡推送记录：推送后面试官在飞书卡上直接打分提交，回写人工面试评价
    score_push_open_id: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="最近一次评分卡推送的面试官 open_id")
    score_pushed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, comment="最近一次评分卡推送时间")

    # 非持久化属性（非 Mapped 注解，SQLAlchemy 不映射）：
    # 飞书日历同步失败原因，服务层赋值、随响应返回供前端提示
    calendar_sync_error: str | None = None


class InterviewStatusLog(BaseModel):
    """面试状态流转日志（镜像 CandidateStatusLog 模式）。"""

    __tablename__ = "interview_status_logs"
    __table_args__ = (
        Index("ix_isl_interview_id", "interview_id"),
        {"schema": "hr"},
    )

    interview_id: Mapped[UUID] = mapped_column(nullable=False, comment="面试ID")
    from_status: Mapped[str | None] = mapped_column(String(16), nullable=True, comment="原状态")
    to_status: Mapped[str] = mapped_column(String(16), nullable=False, comment="新状态")
    operator: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="操作人")
    remark: Mapped[str | None] = mapped_column(String(256), nullable=True, comment="备注")


class InterviewFeedback(BaseModel):
    """人工面试评价：面试官结构化打分与结论（区别于 AI 胜任度报告）。

    每场面试一条（部分唯一索引）；dimensions 为固定四维度
    [{name, score(1-5), comment}]。
    """

    __tablename__ = "interview_feedbacks"
    __table_args__ = (
        Index(
            "uq_if_interview", "interview_id", unique=True,
            postgresql_where=text("is_deleted = false"),
        ),
        {"schema": "hr"},
    )

    interview_id: Mapped[UUID] = mapped_column(nullable=False, comment="面试ID")
    candidate_id: Mapped[UUID] = mapped_column(nullable=False, comment="候选人ID")
    evaluator: Mapped[str] = mapped_column(String(64), nullable=False, comment="评价人（面试官）")
    dimensions: Mapped[list[dict[str, Any]] | None] = mapped_column(
        JSON, nullable=True, comment="维度评分 [{name, score(1-5), comment}]"
    )
    overall_comment: Mapped[str | None] = mapped_column(Text, nullable=True, comment="总体评价")
    result: Mapped[str] = mapped_column(
        String(16), nullable=False, comment="结论：通过/待定/不通过"
    )


class CandidateAnalysisReport(BaseModel):
    """候选人胜任度多维分析报告：面试记录提交后 AI 自动生成。

    维度评分/星级/优势风险/综合评分/推荐等级/面试建议/培养建议。
    """

    __tablename__ = "candidate_analysis_reports"
    __table_args__ = (
        Index("ix_car_candidate", "candidate_id"),
        Index(
            "uq_car_interview", "interview_id", unique=True,
            postgresql_where=text("is_deleted = false"),
        ),
        {"schema": "hr"},
    )

    candidate_id: Mapped[UUID] = mapped_column(nullable=False, comment="候选人ID")
    job_requirement_id: Mapped[UUID | None] = mapped_column(nullable=True, comment="关联岗位需求")
    interview_id: Mapped[UUID] = mapped_column(nullable=False, comment="关联面试记录")
    basic_info: Mapped[list[dict[str, Any]] | None] = mapped_column(
        JSON, nullable=True, comment="候选人基本信息 [{label, value}]（AI 从简历正文/面试记录提取）"
    )
    jd_review: Mapped[str | None] = mapped_column(Text, nullable=True, comment="岗位要求回顾原文（生成时从JD拷贝存档）")
    dimensions: Mapped[list[dict[str, Any]] | None] = mapped_column(
        JSON, nullable=True, comment="维度评估 [{name, score, star, assessment}]"
    )
    strengths: Mapped[list[str] | None] = mapped_column(JSON, nullable=True, comment="核心优势 [str]")
    risks: Mapped[list[str] | None] = mapped_column(JSON, nullable=True, comment="潜在风险 [str]")
    total_score: Mapped[float | None] = mapped_column(Float, nullable=True, comment="综合胜任度评分（0-100）")
    recommend_level: Mapped[str | None] = mapped_column(
        String(16), nullable=True, comment="推荐等级：强烈推荐/推荐/待定/不推荐"
    )
    interview_suggestions: Mapped[list[str] | None] = mapped_column(
        JSON, nullable=True, comment="面试建议 [str]（联动写入面试备注）"
    )
    training_suggestions: Mapped[list[str] | None] = mapped_column(
        JSON, nullable=True, comment="录用后培养建议 [str]"
    )
    raw_text: Mapped[str | None] = mapped_column(Text, nullable=True, comment="AI 原始输出")
    model_version: Mapped[str | None] = mapped_column(String(32), nullable=True, comment="模型版本")
    generated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, comment="生成时间"
    )


class CandidateAiEvaluation(BaseModel):
    __tablename__ = "candidate_ai_evaluations"
    __table_args__ = (
        Index("ix_cae_candidate_id", "candidate_id"),
        Index("ix_cae_interview_id", "interview_id"),
        {"schema": "hr"},
    )

    candidate_id: Mapped[UUID] = mapped_column(nullable=False, comment="候选人ID")
    job_requirement_id: Mapped[UUID | None] = mapped_column(nullable=True, comment="关联岗位需求")
    interview_id: Mapped[UUID | None] = mapped_column(nullable=True, comment="关联面试记录")

    # 评分（1-10）
    jd_match_score: Mapped[float | None] = mapped_column(nullable=True, comment="JD匹配度")
    professional_score: Mapped[float | None] = mapped_column(nullable=True, comment="专业能力")
    communication_score: Mapped[float | None] = mapped_column(nullable=True, comment="沟通表达")
    learning_score: Mapped[float | None] = mapped_column(nullable=True, comment="学习能力")
    stability_score: Mapped[float | None] = mapped_column(nullable=True, comment="稳定性评估")
    overall_score: Mapped[float | None] = mapped_column(nullable=True, comment="综合评分")

    # 文本评价
    strengths: Mapped[str | None] = mapped_column(Text, nullable=True, comment="优势")
    weaknesses: Mapped[str | None] = mapped_column(Text, nullable=True, comment="不足")
    ai_summary: Mapped[str | None] = mapped_column(Text, nullable=True, comment="AI综合评价")
    risk_flags: Mapped[str | None] = mapped_column(Text, nullable=True, comment="风险提示")

    # 快照与元数据
    jd_text_snapshot: Mapped[str | None] = mapped_column(Text, nullable=True, comment="评估时JD快照")
    transcript_snapshot: Mapped[str | None] = mapped_column(Text, nullable=True, comment="评估时逐字稿快照")
    model_version: Mapped[str | None] = mapped_column(String(32), nullable=True, comment="AI模型版本")
    evaluated_at: Mapped[datetime | None] = mapped_column(nullable=True, comment="评估时间")


class CandidateReview(BaseModel):
    __tablename__ = "candidate_reviews"
    __table_args__ = (
        Index("ix_cr_candidate_id", "candidate_id"),
        Index("ix_cr_status", "status"),
        Index("ix_cr_reviewer", "reviewer"),
        {"schema": "hr"},
    )

    candidate_id: Mapped[UUID] = mapped_column(nullable=False, comment="候选人ID")
    job_requirement_id: Mapped[UUID | None] = mapped_column(nullable=True, comment="关联岗位需求")
    pushed_by: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="推送人(HR)")
    push_note: Mapped[str | None] = mapped_column(Text, nullable=True, comment="推送备注")
    reviewer: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="审核人(用人部门负责人)")
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="待审核", server_default="待审核", comment="待审核/已同意/已拒绝")
    review_comment: Mapped[str | None] = mapped_column(Text, nullable=True, comment="审核意见")
    reviewed_at: Mapped[datetime | None] = mapped_column(nullable=True, comment="审核时间")
    review_type: Mapped[str] = mapped_column(
        String(16), nullable=False, default="部门审核", server_default="部门审核",
        comment="部门审核 / 入职审批"
    )


class OnboardingTask(BaseModel):
    """入职子任务（体检、资料审核、合同签署、入职培训）"""

    __tablename__ = "onboarding_tasks"
    __table_args__ = (
        Index("ix_onboarding_tasks_candidate", "candidate_id"),
        {"schema": "hr"},
    )

    candidate_id: Mapped[UUID] = mapped_column(nullable=False, comment="候选人ID")
    task_type: Mapped[str] = mapped_column(
        String(32), nullable=False, comment="任务类型：体检/资料审核/合同签署/入职培训"
    )
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="待完成", server_default="待完成",
        comment="待完成 / 已完成"
    )
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0, comment="排序")
    completed_at: Mapped[datetime | None] = mapped_column(nullable=True, comment="完成时间")
    completed_by: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="完成人")
    notes: Mapped[str | None] = mapped_column(Text, nullable=True, comment="备注")
