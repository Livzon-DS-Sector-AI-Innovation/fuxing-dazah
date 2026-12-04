"""档案、级次进度、变更记录与档案更正的请求／响应模型。不 import ORM model。"""

from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator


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
    training_start_date: date | None = None
    training_end_date: date | None = None
    level_started_date: date | None = None
    level_completed_date: date | None = None
    training_content_version: str | None = None
    training_content_snapshot: list[dict[str, Any]] | None = None
    trainer_confirmed_name: str | None = None
    trainer_confirmed_feishu_user_id: str | None = None
    trainer_confirmed_at: datetime | None = None
    exam_session_no: str | None = None
    exam_score: Decimal | None = None
    exam_result: str | None = None
    pass_score_version: str | None = None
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


class ArchiveDetailOut(ArchiveOut):
    """档案详情：主表＋三级进度＋变更记录。"""

    levels: list[LevelProgressOut]
    change_logs: list[ChangeLogOut]


# ── 档案更正 ──


class CorrectionFieldsIn(BaseModel):
    """允许更正的档案字段（白名单）；白名单之外的字段会被拒绝。"""

    model_config = ConfigDict(extra="forbid")

    company_trainer_name: str | None = Field(default=None, max_length=64)
    department_trainer_name: str | None = Field(default=None, max_length=64)
    team_trainer_name: str | None = Field(default=None, max_length=64)
    department_manager_name: str | None = Field(default=None, max_length=64)
    feishu_user_id: str | None = Field(default=None, max_length=128)


class ArchiveCorrectionIn(BaseModel):
    """一次档案更正：必须填原因。"""

    model_config = ConfigDict(extra="forbid")

    reason: str = Field(min_length=1, max_length=256)
    fields: CorrectionFieldsIn

    @field_validator("reason")
    @classmethod
    def _reason_not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("更正原因不能为空")
        return value.strip()
