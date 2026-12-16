"""职称评审 API 契约（v2 投票制多级评审）。"""

import re
from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator


def _strip_pasted_token(v: str | None) -> str | None:
    """粘贴飞书 token/table_id 时常带首尾空白，入库前去掉（防止绑定报 TableIdNotFound）。"""
    return v.strip() if isinstance(v, str) else v


_APP_TOKEN_RE = re.compile(r"^[A-Za-z0-9]{20,32}$")
_TABLE_ID_RE = re.compile(r"^tbl[A-Za-z0-9]{10,40}$")


def _table_id_validator(v: str | None) -> str | None:
    v = _strip_pasted_token(v)
    if v is not None and v and not _TABLE_ID_RE.match(v):
        raise ValueError("table_id 格式不正确：应为以 tbl 开头的字母数字（检查是否粘贴丢字符）")
    return v


def _app_token_validator(v: str | None) -> str | None:
    v = _strip_pasted_token(v)
    if v is not None and v and not _APP_TOKEN_RE.match(v):
        raise ValueError("app_token 格式不正确：应为 20-32 位字母数字（检查是否粘贴丢字符）")
    return v

# ─── 活动与职级组 ───

class TitleReviewLevelIn(BaseModel):
    sequence: str = Field(..., max_length=32, description="序列：技术职级/职业技能")
    level_name: str = Field(..., max_length=32, description="职级名")


class TitleReviewActivityCreate(BaseModel):
    name: str = Field(..., max_length=128, description="活动名称，如：2026年度技术职级评定")
    apply_deadline: datetime | None = Field(default=None, description="申报截止时间")
    review_deadline: datetime | None = Field(default=None, description="评审截止时间")
    pass_ratio: float = Field(default=2 / 3, gt=0, le=1, description="通过比例（默认三分之二）")
    feishu_app_token: str | None = Field(default=None, max_length=64, description="绑定飞书多维表格 app_token")
    apply_table_id: str | None = Field(default=None, max_length=64, description="申报表 table_id")
    vote_table_id: str | None = Field(default=None, max_length=64, description="投票表 table_id")
    approval_code: str | None = Field(default=None, max_length=64, description="飞书审批定义编码（审批先行模式）")
    levels: list[TitleReviewLevelIn] | None = Field(default=None, description="职级组（缺省用 10 条默认模板）")

    @field_validator("feishu_app_token", mode="before")
    @classmethod
    def _clean_app_token(cls, v: str | None) -> str | None:
        return _app_token_validator(v)

    @field_validator("apply_table_id", "vote_table_id", mode="before")
    @classmethod
    def _clean_table_ids(cls, v: str | None) -> str | None:
        return _table_id_validator(v)

    @field_validator("approval_code", mode="before")
    @classmethod
    def _clean_approval_code(cls, v: str | None) -> str | None:
        return _strip_pasted_token(v)


class TitleReviewActivityUpdate(BaseModel):
    name: str | None = Field(default=None, max_length=128)
    apply_deadline: datetime | None = Field(default=None, description="申报截止时间（传 null 清空）")
    review_deadline: datetime | None = Field(default=None, description="评审截止时间（传 null 清空）")
    pass_ratio: float | None = Field(default=None, gt=0, le=1)
    feishu_app_token: str | None = Field(default=None, max_length=64)
    apply_table_id: str | None = Field(default=None, max_length=64)
    vote_table_id: str | None = Field(default=None, max_length=64)
    approval_code: str | None = Field(default=None, max_length=64, description="飞书审批定义编码")
    levels: list[TitleReviewLevelIn] | None = Field(default=None, description="职级组全量替换（仅 draft）")

    @field_validator("feishu_app_token", mode="before")
    @classmethod
    def _clean_app_token(cls, v: str | None) -> str | None:
        return _app_token_validator(v)

    @field_validator("apply_table_id", "vote_table_id", mode="before")
    @classmethod
    def _clean_table_ids(cls, v: str | None) -> str | None:
        return _table_id_validator(v)

    @field_validator("approval_code", mode="before")
    @classmethod
    def _clean_approval_code(cls, v: str | None) -> str | None:
        return _strip_pasted_token(v)


class TitleReviewLevelOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    activity_id: UUID
    sequence: str
    level_name: str
    sort_order: int


class TitleReviewDimensionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    activity_id: UUID
    name: str
    feishu_field_name: str
    feishu_field_id: str | None
    sort_order: int


class TitleReviewActivityOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    name: str
    status: str
    apply_deadline: datetime | None
    review_deadline: datetime | None
    pass_ratio: float
    feishu_app_token: str | None
    apply_table_id: str | None
    vote_table_id: str | None
    approval_code: str | None
    created_at: datetime | None = None
    levels: list[TitleReviewLevelOut] = []


class TitleReviewActivityListOut(TitleReviewActivityOut):
    application_count: int = 0
    voted_judge_count: int = 0
    total_judge_count: int = 0


# ─── 部门评审组 ───

class TitleReviewCommitteeMemberIn(BaseModel):
    employee_id: UUID = Field(..., description="hr.employees.id")
    name: str = Field(..., max_length=64)
    employee_no: str | None = Field(default=None, max_length=32)


class TitleReviewDeptCommitteeIn(BaseModel):
    department: str = Field(..., max_length=64, description="部门名称")
    committee_members: list[TitleReviewCommitteeMemberIn] = Field(
        default_factory=list, description="评定小组成员（默认评委）"
    )


class TitleReviewDeptCommitteeOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    department: str
    committee_members: list[dict[str, Any]] | None


# ─── 申报 ───

class TitleReviewApplicationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    activity_id: UUID
    employee_id: UUID | None
    employee_no: str
    name: str
    department: str | None
    sequence: str | None
    tech_domain: str | None
    apply_level: str | None
    current_level: str | None
    is_exception: bool
    exception_reason: str | None
    tenure_start: datetime | None
    tenure_end: datetime | None
    self_evaluations: dict[str, Any] | None
    work_statements: dict[str, Any] | None
    attachments: dict[str, Any] | None
    profile: dict[str, Any] | None
    feishu_record_id: str | None
    approval_instance_code: str | None
    status: str
    agree_votes: int
    oppose_votes: int
    abstain_votes: int
    final_result: str | None
    final_opinion: str | None
    result_notified_at: datetime | None
    created_at: datetime | None = None


# ─── 评委 ───

class TitleReviewJudgeAssignItemIn(BaseModel):
    employee_id: UUID = Field(..., description="hr.employees.id")
    role: str = Field(default="评委", max_length=32, description="评审人角色")


class TitleReviewJudgeAssignIn(BaseModel):
    judges: list[TitleReviewJudgeAssignItemIn] = Field(..., min_length=1)


class TitleReviewJudgeOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    application_id: UUID
    judge_employee_id: UUID
    judge_name: str
    judge_employee_no: str | None
    judge_code: str
    judge_role: str | None
    feishu_record_id: str | None
    vote_result: str | None
    comprehensive_grade: str | None
    review_comment: str | None
    voted_at: datetime | None




class TitleReviewJudgeVoteIn(BaseModel):
    vote_result: str | None = Field(default=None, description="（废弃）投票结果由 7 维评价自动计算")
    comprehensive_grade: str | None = Field(default=None, description="（废弃）综合等级由 7 维评价自动计算")
    dimension_grades: dict[str, str] = Field(default_factory=dict, description="7 维评价 {维度名: 优秀/合格/不合格}")
    review_comment: str | None = Field(default=None, description="评审意见")


# ─── 评审结果（scores:read 权限才可见） ───

class TitleReviewScoreOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    judge_id: UUID
    dimension_id: UUID
    dimension_name: str
    grade: str | None
    voted_at: datetime | None
