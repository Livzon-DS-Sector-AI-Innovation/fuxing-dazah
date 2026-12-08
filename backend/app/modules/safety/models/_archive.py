"""档案与级次进度模型。

平台数据库是档案的唯一真相：这里只存关键信息，完整个人信息留在 HR 模块。
"""

from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    JSON,
    Date,
    DateTime,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    Uuid,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.modules.safety.models._shared import NOT_DELETED
from app.shared.base_model import BaseModel


class TrainingArchive(BaseModel):
    """档案主表：一人一行，建档时从 HR 带出关键信息并固定。"""

    __tablename__ = "training_archives"
    __table_args__ = (
        Index(
            "uq_safety_training_archives_archive_no",
            "archive_no",
            unique=True,
            postgresql_where=NOT_DELETED,
        ),
        Index(
            "uq_safety_training_archives_employee_number",
            "employee_number",
            unique=True,
            postgresql_where=NOT_DELETED,
        ),
        Index("ix_safety_training_archives_department", "department"),
        Index("ix_safety_training_archives_overall_status", "overall_status"),
        {"schema": "safety"},
    )

    archive_no: Mapped[str] = mapped_column(
        String(48), nullable=False, comment="档案编号（入职年份-工号）"
    )
    employee_number: Mapped[str] = mapped_column(String(32), nullable=False, comment="工号")
    name: Mapped[str] = mapped_column(String(64), nullable=False, comment="姓名")
    department: Mapped[str] = mapped_column(
        String(64), nullable=False, comment="部门（归一后）"
    )
    team: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="班组")
    position: Mapped[str] = mapped_column(String(64), nullable=False, comment="岗位")
    employment_type: Mapped[str | None] = mapped_column(
        String(32), nullable=True, comment="用工性质"
    )
    hire_date: Mapped[date] = mapped_column(Date, nullable=False, comment="入职日期")
    feishu_user_id: Mapped[str | None] = mapped_column(
        String(128), nullable=True, comment="员工飞书 user_id（未解析为空）"
    )

    company_trainer_name: Mapped[str | None] = mapped_column(
        String(64), nullable=True, comment="公司级培训师姓名"
    )
    company_trainer_feishu_user_id: Mapped[str | None] = mapped_column(
        String(128), nullable=True, comment="公司级培训师飞书 user_id"
    )
    department_trainer_name: Mapped[str | None] = mapped_column(
        String(64), nullable=True, comment="部门级培训师（分管安全员）姓名"
    )
    department_trainer_feishu_user_id: Mapped[str | None] = mapped_column(
        String(128), nullable=True, comment="部门级培训师飞书 user_id"
    )
    team_trainer_name: Mapped[str | None] = mapped_column(
        String(64), nullable=True, comment="班组级培训负责人姓名（分管安全员确认后写入）"
    )
    team_trainer_feishu_user_id: Mapped[str | None] = mapped_column(
        String(128), nullable=True, comment="班组级培训负责人飞书 user_id"
    )
    department_manager_name: Mapped[str | None] = mapped_column(
        String(64), nullable=True, comment="部门经理姓名（取 HR 部门负责人）"
    )
    department_manager_feishu_user_id: Mapped[str | None] = mapped_column(
        String(128), nullable=True, comment="部门经理飞书 user_id"
    )

    current_level: Mapped[str | None] = mapped_column(
        String(16), nullable=True, comment="当前级次（company/department/team）"
    )
    overall_status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="待启动", comment="总状态"
    )
    approved_work_date: Mapped[date | None] = mapped_column(
        Date, nullable=True, comment="批准上岗日期"
    )
    archived_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, comment="归档时间"
    )
    remark: Mapped[str | None] = mapped_column(Text, nullable=True, comment="备注")

    issues: Mapped[list[dict[str, Any]] | None] = mapped_column(
        JSON, nullable=True, comment="建档/更正时的异常标记 [{code, message, field}]"
    )

    transit_progress_record_id: Mapped[str | None] = mapped_column(
        String(64), nullable=True, comment="中转表进度总表 record_id"
    )
    transit_level_record_ids: Mapped[dict[str, Any] | None] = mapped_column(
        JSON, nullable=True, comment="中转表进度级次表 record_id {级次: record_id}"
    )
    transit_synced_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, comment="中转表同步完成时间"
    )
    transit_sync_error: Mapped[str | None] = mapped_column(
        Text, nullable=True, comment="中转表同步出错信息"
    )
    transit_dirty_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        comment="中转表待更新时间：晚于 transit_synced_at 就需要再同步一次",
    )

    access_granted_to: Mapped[str | None] = mapped_column(
        String(128),
        nullable=True,
        comment="已加入中转表「员工」角色的员工飞书 user_id（空＝未授权）",
    )
    access_attempts: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0", comment="授权已尝试次数"
    )
    access_error: Mapped[str | None] = mapped_column(
        Text, nullable=True, comment="最近一次授权出错信息"
    )


class TrainingLevelProgress(BaseModel):
    """级次进度：一人三行（公司级/部门级/班组级），每级一条培训记录。"""

    __tablename__ = "training_level_progress"
    __table_args__ = (
        Index(
            "uq_safety_training_level_progress_archive_level",
            "archive_id",
            "level_code",
            unique=True,
            postgresql_where=NOT_DELETED,
        ),
        Index(
            "uq_safety_training_level_progress_exam_token",
            "exam_token",
            unique=True,
            postgresql_where=text("exam_token IS NOT NULL AND is_deleted = false"),
        ),
        {"schema": "safety"},
    )

    archive_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        nullable=False,
        comment="档案 id（training_archives.id，不建外键）",
    )
    level_code: Mapped[str] = mapped_column(
        String(16), nullable=False, comment="级次（company/department/team）"
    )
    level_status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="待启动", comment="级次状态"
    )
    required_hours: Mapped[int] = mapped_column(Integer, nullable=False, comment="应修学时")
    actual_hours: Mapped[Decimal | None] = mapped_column(
        Numeric(5, 1), nullable=True, comment="实际学时（培训师确认后写入）"
    )
    training_start_date: Mapped[date | None] = mapped_column(
        Date, nullable=True, comment="培训开始日期"
    )
    training_end_date: Mapped[date | None] = mapped_column(
        Date, nullable=True, comment="培训结束日期（单日为空）"
    )
    level_started_date: Mapped[date | None] = mapped_column(
        Date, nullable=True, comment="本级开始日"
    )
    level_completed_date: Mapped[date | None] = mapped_column(
        Date, nullable=True, comment="本级完成日"
    )

    training_content_version: Mapped[str | None] = mapped_column(
        String(32), nullable=True, comment="培训内容清单版本"
    )
    training_content_snapshot: Mapped[list[dict[str, Any]] | None] = mapped_column(
        JSON, nullable=True, comment="培训内容快照 [{item_no, text}]（建档时预置）"
    )

    trainer_confirmed_name: Mapped[str | None] = mapped_column(
        String(64), nullable=True, comment="确认培训完成的培训师姓名"
    )
    trainer_confirmed_feishu_user_id: Mapped[str | None] = mapped_column(
        String(128), nullable=True, comment="确认培训完成的培训师飞书 user_id"
    )
    trainer_confirmed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, comment="培训师确认时间"
    )

    exam_session_no: Mapped[str | None] = mapped_column(
        String(32), nullable=True, comment="考试场次号"
    )
    exam_token: Mapped[str | None] = mapped_column(
        String(128), nullable=True, comment="一次性考试 token（绑定员工与场次）"
    )
    exam_bound_feishu_user_id: Mapped[str | None] = mapped_column(
        String(128), nullable=True, comment="考试 token 绑定的员工飞书 user_id"
    )
    exam_score: Mapped[Decimal | None] = mapped_column(
        Numeric(5, 1), nullable=True, comment="卷面得分"
    )
    exam_result: Mapped[str | None] = mapped_column(
        String(16), nullable=True, comment="考核结果（合格/不合格）"
    )
    pass_score_version: Mapped[str | None] = mapped_column(
        String(32), nullable=True, comment="合格线版本"
    )

    trainer_candidates: Mapped[list[dict[str, Any]] | None] = mapped_column(
        JSON,
        nullable=True,
        comment="班组级培训师候选 [{employee_number, name, position, source_rule}]",
    )
