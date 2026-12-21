"""模块设置、部门安全员配置、培训内容清单的请求／响应模型。"""

from __future__ import annotations

from datetime import date, time
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.modules.hr.public_api import normalize_department

# ── 模块设置 ──


class ExamPaperIn(BaseModel):
    """一张考试卷的配置：开关开着必须配全，链接必须是 http(s)。"""

    model_config = ConfigDict(extra="forbid")

    vid: str = Field(min_length=1, max_length=32)
    url: str = Field(min_length=1, max_length=255)
    title: str = Field(min_length=1, max_length=128)
    question_count: int = Field(ge=1)
    total_score: float = Field(gt=0)

    @field_validator("url")
    @classmethod
    def _url_must_be_http(cls, value: str) -> str:
        if not value.strip().startswith(("http://", "https://")):
            raise ValueError("试卷链接必须是 http(s) 地址")
        return value.strip()


class ExamPaperOut(BaseModel):
    """试卷配置的当前值。"""

    vid: str
    url: str
    title: str
    question_count: int
    total_score: float


class SafetySettingsIn(BaseModel):
    """模块设置的部分更新：没传的字段不动，传 null 表示清空。"""

    model_config = ConfigDict(extra="forbid")

    archive_enabled_date: date | None = None
    archive_gray_departments: list[str] | None = None
    exam_pass_score: int | None = Field(default=None, ge=0, le=100)
    exam_pass_score_version: str | None = Field(default=None, max_length=32)
    followup_remind_days: dict[
        Literal["company", "department", "team"], int
    ] | None = None
    push_enabled: bool | None = None
    push_quiet_start: time | None = None
    push_quiet_end: time | None = None
    trainer_company_name: str | None = Field(default=None, max_length=64)
    default_dept_officer_name: str | None = Field(default=None, max_length=64)
    correction_recipient_name: str | None = Field(default=None, max_length=64)
    correction_recipient_employee_no: str | None = Field(default=None, max_length=32)
    bitable_app_token: str | None = Field(default=None, max_length=64)
    bitable_employee_role_id: str | None = Field(default=None, max_length=64)
    bitable_person_table_id: str | None = Field(default=None, max_length=64)
    bitable_person_field_ids: dict[str, str] | None = None
    exam_company_enabled: bool | None = None
    exam_department_enabled: bool | None = None
    exam_team_enabled: bool | None = None
    exam_company_paper: ExamPaperIn | None = None
    exam_department_paper: ExamPaperIn | None = None
    exam_team_paper: ExamPaperIn | None = None
    exam_retake_limit: int | None = Field(default=None, ge=0, le=10)
    exam_retake_cooldown_hours: int | None = Field(default=None, ge=1, le=720)
    bitable_signer_role_id: str | None = Field(default=None, max_length=64)
    sign_typed_stroke_threshold: float | None = Field(default=None, ge=1, le=20)
    sign_typed_uncertain_band: float | None = Field(default=None, ge=0, le=10)
    sign_max_returns: int | None = Field(default=None, ge=1, le=10)
    followup_daily_time: time | None = None
    followup_repeat_days: int | None = Field(default=None, ge=0, le=90)
    followup_unreached_days: int | None = Field(default=None, ge=1, le=90)
    followup_team_confirm_days: int | None = Field(default=None, ge=1, le=90)
    followup_task_days: int | None = Field(default=None, ge=1, le=90)
    followup_complete_days: int | None = Field(default=None, ge=1, le=90)
    followup_exam_hours: int | None = Field(default=None, ge=1, le=720)
    followup_no_exam_days: int | None = Field(default=None, ge=1, le=90)
    followup_score_error_hours: int | None = Field(default=None, ge=1, le=720)
    followup_sign_hours: int | None = Field(default=None, ge=1, le=720)
    followup_work_cert_hours: int | None = Field(default=None, ge=1, le=720)
    learn_daily_hour_cap: int | None = Field(default=None, ge=1, le=24)
    learn_challenge_interval_minutes: int | None = Field(default=None, ge=2, le=60)
    learn_challenge_timeout_seconds: int | None = Field(default=None, ge=30, le=300)
    learn_max_upload_mb: int | None = Field(default=None, ge=50, le=2048)
    learn_assign_deadline_days: int | None = Field(default=None, ge=1, le=180)
    learn_auto_assign_by_level: bool | None = None
    learn_gate_required: bool | None = None
    followup_learn_days: int | None = Field(default=None, ge=1, le=90)
    learn_face_mode: Literal["required", "optional", "off"] | None = None
    learn_face_interval_minutes: int | None = Field(default=None, ge=10, le=240)
    learn_face_liveness: bool | None = None
    learn_face_threshold: int | None = Field(default=None, ge=50, le=95)
    learn_snapshot_retention_days: int | None = Field(default=None, ge=0, le=3650)
    learn_enroll_id_check: bool | None = None
    sign_freeze_enabled: bool | None = None
    sign_freeze_tsa_url: str | None = Field(default=None, max_length=255)
    sign_freeze_daily_time: time | None = None
    resp_enabled: bool | None = None
    resp_auto_enroll_new: bool | None = None
    resp_reminder_enabled: bool | None = None
    resp_reminder_weekday: int | None = Field(default=None, ge=1, le=7)
    resp_auto_annual_enabled: bool | None = None
    resp_auto_annual_date: str | None = Field(default=None, max_length=5)
    resp_judge_threshold: float | None = Field(default=None, ge=1, le=20)

    @field_validator("resp_auto_annual_date")
    @classmethod
    def _annual_date_is_mmdd(cls, value: str | None) -> str | None:
        """年度自动发起日期必须是 MM-DD 且月日在合理范围（运行时另有兜底）。"""
        if value is None:
            return None
        parts = value.split("-")
        if len(parts) != 2 or not all(part.isdigit() and len(part) == 2 for part in parts):
            raise ValueError("年度发起日期格式必须是 MM-DD")
        month, day = int(parts[0]), int(parts[1])
        if not (1 <= month <= 12 and 1 <= day <= 31):
            raise ValueError("年度发起日期不合法")
        return value

    @field_validator("followup_remind_days")
    @classmethod
    def _remind_days_not_negative(
        cls, value: dict[str, int] | None
    ) -> dict[str, int] | None:
        if value is not None and any(days < 0 for days in value.values()):
            raise ValueError("催办天数不能为负数")
        return value

    @field_validator("archive_gray_departments")
    @classmethod
    def _normalize_departments(cls, value: list[str] | None) -> list[str] | None:
        """部门名归一（去首尾空白、全角空格转半角、合并空白）并去重，与 HR 侧一致。"""
        if value is None:
            return None
        names: list[str] = []
        for entry in value:
            name = normalize_department(entry)
            if name and name not in names:
                names.append(name)
        return names


class SafetySettingsOut(BaseModel):
    """模块设置的当前值（含默认值兜底）。"""

    archive_enabled_date: date | None
    archive_gray_departments: list[str]
    exam_pass_score: int
    exam_pass_score_version: str
    followup_remind_days: dict[str, int]
    push_enabled: bool
    push_quiet_start: str
    push_quiet_end: str
    trainer_company_name: str
    default_dept_officer_name: str
    correction_recipient_name: str
    correction_recipient_employee_no: str
    correction_recipient_warning: str
    bitable_app_token: str
    bitable_employee_role_id: str
    bitable_access_setup_error: str
    bitable_person_table_id: str
    bitable_person_field_ids: dict[str, str]
    exam_company_enabled: bool
    exam_department_enabled: bool
    exam_team_enabled: bool
    exam_company_paper: ExamPaperOut | None
    exam_department_paper: ExamPaperOut | None
    exam_team_paper: ExamPaperOut | None
    exam_retake_limit: int
    exam_retake_cooldown_hours: int
    exam_check_warning: str
    bitable_signer_role_id: str
    sign_typed_stroke_threshold: float
    sign_typed_uncertain_band: float
    sign_max_returns: int
    followup_daily_time: str
    followup_repeat_days: int
    followup_unreached_days: int
    followup_team_confirm_days: int
    followup_task_days: int
    followup_complete_days: int
    followup_exam_hours: int
    followup_no_exam_days: int
    followup_score_error_hours: int
    followup_sign_hours: int
    followup_work_cert_hours: int
    followup_last_run_date: str
    exam_last_score_fetch_error_at: str
    learn_daily_hour_cap: int
    learn_challenge_interval_minutes: int
    learn_challenge_timeout_seconds: int
    learn_max_upload_mb: int
    learn_assign_deadline_days: int
    learn_auto_assign_by_level: bool
    learn_gate_required: bool
    followup_learn_days: int
    learn_face_mode: str
    learn_face_interval_minutes: int
    learn_face_liveness: bool
    learn_face_threshold: int
    learn_snapshot_retention_days: int
    learn_enroll_id_check: bool
    learn_face_warning: str
    sign_freeze_enabled: bool
    sign_freeze_tsa_url: str
    sign_freeze_daily_time: str
    freeze_last_run_date: str
    resp_enabled: bool
    resp_base_app_token: str
    resp_table_id: str
    resp_signer_role_id: str
    resp_auto_enroll_new: bool
    resp_reminder_enabled: bool
    resp_reminder_weekday: int
    resp_auto_annual_enabled: bool
    resp_auto_annual_date: str
    resp_judge_threshold: float
    resp_reminder_last_run_date: str


# ── 部门安全员配置 ──


class DeptOfficerIn(BaseModel):
    """新增或覆盖一个部门的配置：没传的字段保持原值，传 null 表示清空。"""

    model_config = ConfigDict(extra="forbid")

    department_name: str
    leader_name: str | None = Field(default=None, max_length=64)
    supervising_leader_name: str | None = Field(default=None, max_length=64)
    safety_officer_name: str | None = Field(default=None, max_length=64)

    @field_validator("department_name")
    @classmethod
    def _department_not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("部门名不能为空")
        return value


class DeptOfficerOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    department_name: str
    leader_name: str | None = None
    supervising_leader_name: str | None = None
    safety_officer_name: str | None = None


# ── 培训内容清单（只读）──


class TrainingContentItemOut(BaseModel):
    item_no: int
    text: str


class TrainingContentOut(BaseModel):
    """某一级的培训内容清单。"""

    level_code: str
    level_name: str
    required_hours: int
    version: str | None
    items: list[TrainingContentItemOut]
