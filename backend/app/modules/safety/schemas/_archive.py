"""档案、级次进度、变更记录与档案更正的请求／响应模型。不 import ORM model。"""

from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class ScanStatsOut(BaseModel):
    """一轮建档扫描的统计。"""

    model_config = ConfigDict(from_attributes=True)

    enabled: bool
    skipped_reason: str = ""
    scanned: int = 0
    built: int = 0
    failed: int = 0
    duplicates: int = 0
    transit_synced: int = 0
    transit_failed: int = 0


class IssueOut(BaseModel):
    """档案的一条异常标记。"""

    code: str
    message: str
    field: str | None = None


class TrainerCandidateOut(BaseModel):
    """一位班组级培训师候选。"""

    employee_number: str | None
    name: str
    position: str | None
    source_rule: str


class ArchiveOut(BaseModel):
    """档案主表。"""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    archive_no: str
    employee_number: str
    name: str
    department: str
    team: str | None = None
    position: str
    employment_type: str | None = None
    hire_date: date
    feishu_user_id: str | None = None
    company_trainer_name: str | None = None
    company_trainer_feishu_user_id: str | None = None
    department_trainer_name: str | None = None
    department_trainer_feishu_user_id: str | None = None
    team_trainer_name: str | None = None
    team_trainer_feishu_user_id: str | None = None
    department_manager_name: str | None = None
    department_manager_feishu_user_id: str | None = None
    current_level: str | None = None
    overall_status: str
    approved_work_date: date | None = None
    archived_at: datetime | None = None
    archived_by_name: str | None = None
    remark: str | None = None
    issues: list[IssueOut] | None = None
    transit_progress_record_id: str | None = None
    transit_level_record_ids: dict[str, str] | None = None
    transit_synced_at: datetime | None = None
    transit_sync_error: str | None = None
    created_at: datetime


class LevelProgressOut(BaseModel):
    """一行的级次进度。"""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    archive_id: uuid.UUID
    level_code: str
    level_status: str
    required_hours: int
    actual_hours: Decimal | None = None
    scheduled_dates: list[str] | None = None
    training_start_date: date | None = None
    training_end_date: date | None = None
    level_started_date: date | None = None
    level_completed_date: date | None = None
    training_content_version: str | None = None
    training_content_snapshot: list[dict[str, Any]] | None = None
    trainer_confirmed_name: str | None = None
    trainer_confirmed_feishu_user_id: str | None = None
    trainer_confirmed_at: datetime | None = None
    trainer_candidates: list[TrainerCandidateOut] | None = None


class ChangeLogOut(BaseModel):
    """一条变更记录。"""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    archive_id: uuid.UUID | None = None
    entity: str
    entity_id: str
    field_name: str
    old_value: str | None = None
    new_value: str | None = None
    operator_type: str
    operator_name: str
    reason: str | None = None
    changed_at: datetime


class CardDeliveryOut(BaseModel):
    """一张卡的投递记录：发给谁、发没发出去、试了几次、卡在哪。"""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    card_type: str
    level_code: str | None = None
    audience: str
    recipient_feishu_user_id: str | None = None
    status: str
    attempts: int
    error: str | None = None
    created_at: datetime
    sent_at: datetime | None = None
    #: 退避或静默时段结束、下次再试的时间
    next_attempt_at: datetime | None = None


class AccessStatusOut(BaseModel):
    """中转表「只看本人那一行」权限的授予情况（运行状态，不记变更）。"""

    granted_to: str | None
    attempts: int
    error: str | None = None


class ExamSessionOut(BaseModel):
    """一场考试尝试（只读）：状态与成绩，供详情页与排查用。"""

    model_config = ConfigDict(from_attributes=True)

    session_no: int
    level_code: str
    status: str
    invited_at: datetime | None
    score: Decimal | None
    result: str | None
    pass_score: int
    pass_score_version: str
    wjx_jid: int | None
    wjx_index: int | None
    submitted_at: datetime | None
    fetched_at: datetime | None


class ExamResendIn(BaseModel):
    """重发考试邀请：指明哪一级（该级当前待作答的场次）。"""

    model_config = ConfigDict(extra="forbid")

    level_code: LevelCode


class SignRecordOut(BaseModel):
    """一个签字点的存证（只读）：状态、应签人、签字时间与退回情况，供详情页用。"""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    level_code: str
    sign_role: str
    signee_name: str | None
    status: str
    bitable_record_id: str | None
    card_edition: int
    signer_name: str | None
    signed_at: datetime | None
    captured_at: datetime | None
    return_count: int
    last_returned_at: datetime | None
    uncertain: bool
    error: str | None


class ArchiveDetailOut(ArchiveOut):
    """档案详情：主表＋三级进度＋变更记录＋卡片投递＋考试场次＋签字存证＋授权状态。"""

    levels: list[LevelProgressOut]
    change_logs: list[ChangeLogOut]
    cards: list[CardDeliveryOut]
    exam_sessions: list[ExamSessionOut] = Field(default_factory=list)
    sign_records: list[SignRecordOut] = Field(default_factory=list)
    access: AccessStatusOut


# ── 档案更正 ──


class CorrectionFieldsIn(BaseModel):
    """允许更正的档案字段（白名单）；白名单之外的字段会被拒绝。"""

    model_config = ConfigDict(extra="forbid")

    company_trainer_name: str | None = Field(default=None, max_length=64)
    department_trainer_name: str | None = Field(default=None, max_length=64)
    team_trainer_name: str | None = Field(default=None, max_length=64)
    department_manager_name: str | None = Field(default=None, max_length=64)
    feishu_user_id: str | None = Field(default=None, max_length=128)


#: 可更正培训记录的级次
LevelCode = Literal["company", "department", "team"]


class LevelCorrectionIn(BaseModel):
    """更正某一级的培训记录：培训开始日期、结束日期、实际学时。

    三个字段至少改一项；只更正、不清空（传 null 会被拒绝）。实际学时最多一位小数。
    """

    model_config = ConfigDict(extra="forbid")

    level_code: LevelCode
    training_start_date: date | None = None
    training_end_date: date | None = None
    actual_hours: Decimal | None = Field(default=None, gt=0, max_digits=5, decimal_places=1)

    @model_validator(mode="after")
    def _something_to_change(self) -> LevelCorrectionIn:
        provided = self.model_fields_set - {"level_code"}
        if not provided or any(getattr(self, name) is None for name in provided):
            raise ValueError("培训开始日期、结束日期、实际学时至少改一项，且不能传 null")
        return self


class ExamResetIn(BaseModel):
    """重置某一级的补考／重开某一级的考试：都只指明级次，前置条件由服务层校验。"""

    model_config = ConfigDict(extra="forbid")

    level_code: LevelCode


class SignResetIn(BaseModel):
    """重置一个签字点：删行重建、重发签字卡（已取证的一并作废，证据留存）。"""

    model_config = ConfigDict(extra="forbid")

    level_code: str = Field(min_length=1, max_length=16)
    sign_role: str = Field(min_length=1, max_length=16)

    @field_validator("sign_role")
    @classmethod
    def _known_role(cls, value: str) -> str:
        if value not in ("educatee", "educator", "manager"):
            raise ValueError("签字角色必须是 educatee／educator／manager")
        return value


class ArchiveCorrectionIn(BaseModel):
    """一次档案更正：必须填原因；档案字段、级次记录、考试处置、签字点重置至少做一项。"""

    model_config = ConfigDict(extra="forbid")

    reason: str = Field(min_length=1, max_length=256)
    fields: CorrectionFieldsIn = Field(default_factory=CorrectionFieldsIn)
    levels: list[LevelCorrectionIn] = Field(default_factory=list)
    exam_resets: list[ExamResetIn] = Field(default_factory=list)
    exam_reopens: list[ExamResetIn] = Field(default_factory=list)
    sign_resets: list[SignResetIn] = Field(default_factory=list)

    @field_validator("reason")
    @classmethod
    def _reason_not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("更正原因不能为空")
        return value.strip()

    @field_validator("levels")
    @classmethod
    def _levels_not_repeated(
        cls, value: list[LevelCorrectionIn]
    ) -> list[LevelCorrectionIn]:
        codes = [item.level_code for item in value]
        if len(codes) != len(set(codes)):
            raise ValueError("同一级的更正请合并成一条")
        return value

    @field_validator("exam_resets")
    @classmethod
    def _resets_not_repeated(cls, value: list[ExamResetIn]) -> list[ExamResetIn]:
        codes = [item.level_code for item in value]
        if len(codes) != len(set(codes)):
            raise ValueError("同一级的重置请合并成一条")
        return value

    @field_validator("exam_reopens")
    @classmethod
    def _reopens_not_repeated(cls, value: list[ExamResetIn]) -> list[ExamResetIn]:
        codes = [item.level_code for item in value]
        if len(codes) != len(set(codes)):
            raise ValueError("同一级的重开请合并成一条")
        return value

    @field_validator("sign_resets")
    @classmethod
    def _sign_resets_not_repeated(cls, value: list[SignResetIn]) -> list[SignResetIn]:
        keys = [(item.level_code, item.sign_role) for item in value]
        if len(keys) != len(set(keys)):
            raise ValueError("同一个签字点的重置请合并成一条")
        return value

    @model_validator(mode="after")
    def _at_least_one_change(self) -> ArchiveCorrectionIn:
        if (
            not self.fields.model_fields_set
            and not self.levels
            and not self.exam_resets
            and not self.exam_reopens
            and not self.sign_resets
        ):
            raise ValueError("没有要更正的内容")
        return self


# ── 培训记录（L3：线下培训日＋线上学习条目，按时间排在一起）──


class OfflineDayOut(BaseModel):
    """一个线下培训日（没确认的是「预选」）。"""

    model_config = ConfigDict(from_attributes=True)

    date: date
    is_scheduled: bool
    actual_hours: float | None = None
    trainer: str | None = None
    level_status: str = ""


class OnlineEntryOut(BaseModel):
    """一条线上学习条目（某天、某课程、某小节的有效时长；线上时长只用分钟展示）。"""

    model_config = ConfigDict(from_attributes=True)

    date: date
    course_title: str
    lesson_title: str
    record_type: str  # video / doc
    studied_seconds: float
    is_required: bool
    course_completed: bool  # 该（任务, 小节）是否学完——条目本身是小节级的，与导出样张口径一致
    challenge_issued: int = 0
    challenge_passed: int = 0
    challenge_timeout: int = 0
    verification_method: str = "tap"  # face / tap（该任务有过人脸通过 →「人脸核验」）


class LevelTrainingRecordsOut(BaseModel):
    """一级的培训记录。"""

    model_config = ConfigDict(from_attributes=True)

    level_code: str
    offline_days: list[OfflineDayOut] = []
    online_entries: list[OnlineEntryOut] = []
    online_total_seconds: float = 0.0


class TimelineItemOut(BaseModel):
    """合并时间线的一项（offline 线下日 / online 线上条目；同日线下在前）。"""

    kind: str
    date: str
    level_code: str
    # 线下日
    is_scheduled: bool | None = None
    actual_hours: float | None = None
    trainer: str | None = None
    level_status: str | None = None
    # 线上条目
    course_title: str | None = None
    lesson_title: str | None = None
    record_type: str | None = None
    studied_seconds: float | None = None
    is_required: bool | None = None
    course_completed: bool | None = None
    challenge_issued: int | None = None
    challenge_passed: int | None = None
    challenge_timeout: int | None = None
    verification_method: str | None = None


class ArchiveTrainingRecordsOut(BaseModel):
    """一份档案的培训记录汇总（档案详情页用；权限同档案详情）。"""

    model_config = ConfigDict(from_attributes=True)

    levels: list[LevelTrainingRecordsOut]
    timeline: list[TimelineItemOut]
    online_total_seconds: float
    required_pending_levels: list[str]
    required_pending_count: int = 0  # 未完成必修线上课的门数（总览「必修未完成 N 门」）
