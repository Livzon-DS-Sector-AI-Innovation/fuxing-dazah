"""招聘域请求/响应模型。"""

from datetime import date, datetime, time
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator


class JobRequirementCreate(BaseModel):
    position_name: str = Field(..., max_length=64)
    department: str = Field(..., max_length=64)
    headcount: int = Field(default=1, ge=1)
    requirements: str | None = None
    duties: str | None = Field(default=None, description="岗位职责（胜任度报告用）")
    urgency: str | None = Field(default=None, max_length=8, description="紧急/普通")
    owner: str | None = Field(default=None, max_length=64, description="用人部门负责人姓名（推送审核默认发给此人）")
    deadline: date | None = None


class JobRequirementUpdate(BaseModel):
    position_name: str | None = Field(default=None, max_length=64)
    department: str | None = Field(default=None, max_length=64)
    headcount: int | None = Field(default=None, ge=1)
    requirements: str | None = None
    duties: str | None = Field(default=None, description="岗位职责（胜任度报告用）")
    status: str | None = Field(default=None, max_length=16)
    urgency: str | None = Field(default=None, max_length=8)
    owner: str | None = Field(default=None, max_length=64, description="用人部门负责人姓名（推送审核默认发给此人）")
    deadline: date | None = None


class JobRequirementResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    position_name: str
    department: str
    headcount: int
    hired_count: int
    requirements: str | None = None
    duties: str | None = None
    status: str
    urgency: str | None = None
    owner: str | None = None
    deadline: date | None = None
    created_at: datetime | None = None


# 岗位描述是给人和 AI 筛简历读的短文本，不是文档；留足余量即可
RECRUITMENT_INFO_MAX_LENGTH = 20000


class RecruitmentPositionInfoUpdate(BaseModel):
    """保存招聘岗位信息。两项都可不填；传空串或 null 表示清空该项。"""
    duties: str | None = Field(default=None, max_length=RECRUITMENT_INFO_MAX_LENGTH, description="岗位职责")
    requirements: str | None = Field(default=None, max_length=RECRUITMENT_INFO_MAX_LENGTH, description="任职要求")

    @field_validator("duties", "requirements")
    @classmethod
    def _blank_to_none(cls, value: str | None) -> str | None:
        return (value.strip() or None) if value else None


class RecruitmentPositionInfoResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    position_id: UUID
    department: str
    position_name: str
    duties: str | None = None
    requirements: str | None = None
    configured: bool = False
    updated_at: datetime | None = None
    updated_by_name: str | None = None


class RecruitmentPositionInfoSummary(BaseModel):
    """列表用的概要：不带描述正文，只有是否已配置、字数和最后修改信息。"""
    position_id: UUID
    department: str
    position_name: str
    configured: bool
    duties_length: int
    requirements_length: int
    # 描述开头的一小段（职责优先，换行压成空格），列表里一眼认出是哪份描述
    excerpt: str | None = None
    updated_at: datetime | None = None
    updated_by_name: str | None = None


class CandidateCreate(BaseModel):
    name: str = Field(..., max_length=64)
    phone: str | None = Field(default=None, max_length=32)
    email: str | None = Field(default=None, max_length=128)
    position: str | None = Field(default=None, max_length=64)
    department: str | None = Field(default=None, max_length=64)
    gender: str | None = Field(default=None, max_length=8)
    school: str | None = Field(default=None, max_length=128)
    education: str | None = Field(default=None, max_length=16)
    major: str | None = Field(default=None, max_length=64)
    graduation_date: date | None = None
    resume_url: str | None = Field(default=None, max_length=512)
    status: str = Field(default="待筛选", max_length=16)
    recommendation_level: str | None = Field(default=None, max_length=8)
    job_requirement_id: UUID | None = None
    candidate_type: str = Field(default="职能", max_length=8, description="普工/职能")
    source: str | None = Field(default=None, max_length=32)
    expected_salary: str | None = Field(default=None, max_length=32)
    current_company: str | None = Field(default=None, max_length=128)
    work_years: int | None = None
    match_report: str | None = None
    notes: str | None = None


class CandidateUpdate(BaseModel):
    name: str | None = Field(default=None, max_length=64)
    phone: str | None = Field(default=None, max_length=32)
    email: str | None = Field(default=None, max_length=128)
    position: str | None = Field(default=None, max_length=64)
    department: str | None = Field(default=None, max_length=64)
    gender: str | None = Field(default=None, max_length=8)
    school: str | None = Field(default=None, max_length=128)
    education: str | None = Field(default=None, max_length=16)
    major: str | None = Field(default=None, max_length=64)
    graduation_date: date | None = None
    status: str | None = Field(default=None, max_length=16)
    recommendation_level: str | None = Field(default=None, max_length=8)
    job_requirement_id: UUID | None = None
    candidate_type: str | None = Field(default=None, max_length=8)
    offer_status: str | None = Field(default=None, max_length=16)
    offer_sent_at: date | None = None
    source: str | None = Field(default=None, max_length=32)
    expected_salary: str | None = Field(default=None, max_length=32)
    current_company: str | None = Field(default=None, max_length=128)
    work_years: int | None = None
    match_report: str | None = None
    notes: str | None = None
    resume_url: str | None = Field(default=None, max_length=512, description="简历文件路径（补传/更新简历）")


class CandidateResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    name: str
    phone: str | None = None
    email: str | None = None
    position: str | None = None
    department: str | None = None
    gender: str | None = None
    school: str | None = None
    education: str | None = None
    major: str | None = None
    graduation_date: date | None = None
    resume_url: str | None = None
    status: str
    recommendation_level: str | None = None
    job_requirement_id: UUID | None = None
    candidate_type: str
    offer_status: str | None = None
    offer_sent_at: date | None = None
    source: str | None = None
    expected_salary: str | None = None
    current_company: str | None = None
    work_years: int | None = None
    notes: str | None = None
    match_report: str | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None


class CandidateStatusTransition(BaseModel):
    """候选人状态流转请求"""
    status: str = Field(..., max_length=16)
    remark: str | None = Field(default=None, max_length=256)


class InterviewCreate(BaseModel):
    candidate_id: UUID
    job_requirement_id: UUID | None = None
    interview_type: str = Field(default="初试", max_length=16, description="初试/复试/终试")
    interview_date: date | None = None
    start_time: time | None = Field(default=None, description="面试开始时间（钟点，HH:MM）")
    end_time: time | None = Field(default=None, description="面试结束时间（钟点，HH:MM）")
    interviewer: str | None = Field(default=None, max_length=64)
    location: str | None = Field(default=None, max_length=256)
    notes: str | None = None
    create_calendar_event: bool = Field(default=False, description="是否创建飞书日历日程")
    force_conflict: bool = Field(default=False, description="面试官时段冲突时仍强制保存（前端二次确认后置 true）")


class InterviewUpdate(BaseModel):
    interview_type: str | None = Field(default=None, max_length=16)
    interview_date: date | None = None
    start_time: time | None = None
    end_time: time | None = None
    interviewer: str | None = Field(default=None, max_length=64)
    location: str | None = Field(default=None, max_length=256)
    status: str | None = Field(default=None, max_length=16, description="待安排/已安排/已完成/已取消")
    transcript_text: str | None = None
    notes: str | None = None
    create_calendar_event: bool = Field(default=False, description="为尚未创建日历的面试补建日程（已有日程则忽略）")
    force_conflict: bool = Field(default=False, description="面试官时段冲突时仍强制保存（前端二次确认后置 true）")


class InterviewResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    candidate_id: UUID
    job_requirement_id: UUID | None = None
    interview_type: str
    interview_date: date | None = None
    start_time: time | None = None
    end_time: time | None = None
    interviewer: str | None = None
    location: str | None = None
    status: str
    transcript_text: str | None = None
    notes: str | None = None
    calendar_event_id: str | None = None
    # 日历同步结果提示（保存后前端据此 toast 警告；None=未尝试或成功）
    calendar_sync_error: str | None = None
    # 评分卡推送记录（HR 推送评分表单卡给面试官后非空；前端显示「已推送待评分」）
    score_pushed_at: datetime | None = None
    created_at: datetime | None = None


class AiEvaluationResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    candidate_id: UUID
    job_requirement_id: UUID | None = None
    interview_id: UUID | None = None
    jd_match_score: float | None = None
    professional_score: float | None = None
    communication_score: float | None = None
    learning_score: float | None = None
    stability_score: float | None = None
    overall_score: float | None = None
    strengths: str | None = None
    weaknesses: str | None = None
    ai_summary: str | None = None
    risk_flags: str | None = None
    model_version: str | None = None
    evaluated_at: datetime | None = None
    created_at: datetime | None = None


class CandidateComparisonItem(BaseModel):
    """候选人对比视图单项"""
    candidate_id: UUID
    candidate_name: str
    evaluation: AiEvaluationResponse | None = None
    interviews: list[InterviewResponse] = Field(default_factory=list)
    recommendation_level: str | None = None
    status: str


class PushReviewRequest(BaseModel):
    pushed_by: str | None = Field(default=None, description="推送人")
    push_note: str | None = Field(default=None, description="HR推送备注")
    reviewer: str | None = Field(default=None, description="审核人姓名（用人部门负责人），不填则使用岗位负责人")


class DecideReviewRequest(BaseModel):
    review_id: str | None = Field(default=None, description="审核记录ID（为空时自动按候选人查找）")
    decision: str = Field(default="已同意", max_length=16, description="已同意/已拒绝")
    review_comment: str | None = Field(default=None, description="审核意见（拒绝时必填）")


class CandidateReviewResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    candidate_id: UUID
    job_requirement_id: UUID | None = None
    pushed_by: str | None = None
    push_note: str | None = None
    reviewer: str | None = None
    status: str
    review_comment: str | None = None
    reviewed_at: datetime | None = None
    created_at: datetime | None = None
    review_type: str | None = None  # "部门审核" / "入职审批"


class OnboardingTaskBase(BaseModel):
    task_type: str = Field(..., max_length=32, description="任务类型：体检/资料审核/合同签署/入职培训")
    sort_order: int = Field(default=0, description="排序")


class OnboardingTaskCreate(OnboardingTaskBase):
    candidate_id: UUID


class OnboardingTaskUpdate(BaseModel):
    status: str | None = Field(default=None, max_length=16, description="待完成 / 已完成")
    completed_by: str | None = Field(default=None, max_length=64)
    notes: str | None = Field(default=None)


class OnboardingTaskResponse(OnboardingTaskBase):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    candidate_id: UUID
    status: str
    completed_at: datetime | None = None
    completed_by: str | None = None
    notes: str | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None


class CandidateAnalysisReportIn(BaseModel):
    """生成胜任度分析报告请求体。"""
    interview_id: str = Field(..., description="面试记录ID")


class CandidateAnalysisReportOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    candidate_id: UUID
    job_requirement_id: UUID | None
    interview_id: UUID
    basic_info: list[Any] | None
    jd_review: str | None
    dimensions: list[Any] | None
    strengths: list[Any] | None
    risks: list[Any] | None
    total_score: float | None
    recommend_level: str | None
    interview_suggestions: list[Any] | None
    training_suggestions: list[Any] | None
    raw_text: str | None
    model_version: str | None
    generated_at: datetime | None


class InterviewOverviewItem(InterviewResponse):
    """面试总览行：面试字段 + 候选人姓名/岗位 + 人工评价结论/均分 + AI 综合分（跨候选人视图）。"""

    candidate_name: str | None = None
    candidate_position: str | None = None
    feedback_result: str | None = None
    feedback_score: float | None = None  # 面试官四维度均分（1-5）
    ai_total_score: float | None = None  # AI 综合胜任度（0-100）
    ai_recommend_level: str | None = None


class InterviewFeedbackDimension(BaseModel):
    name: str = Field(max_length=32, description="维度名")
    score: int = Field(ge=1, le=5, description="1-5 分")
    comment: str | None = Field(default=None, max_length=500)


class InterviewFeedbackIn(BaseModel):
    evaluator: str = Field(max_length=64, description="评价人（默认面试官）")
    dimensions: list[InterviewFeedbackDimension] = Field(default_factory=list)
    overall_comment: str | None = None
    result: str = Field(description="结论：通过/待定/不通过")


class InterviewFeedbackOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    interview_id: UUID
    candidate_id: UUID
    evaluator: str
    dimensions: list[Any] | None
    overall_comment: str | None
    result: str
    updated_at: datetime | None
    created_at: datetime | None
