"""考试场次模型：每次尝试一行，token 绑定员工与场次，取分按 token 对号。"""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    BigInteger,
    DateTime,
    Index,
    Integer,
    Numeric,
    String,
    Uuid,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.modules.safety.constants import EXAM_PENDING_ANSWER
from app.modules.safety.models._shared import NOT_DELETED
from app.shared.base_model import BaseModel


class ExamSession(BaseModel):
    """一场考试尝试：邀请发出即建行；取到分落分数与结果；补考另起一行。"""

    __tablename__ = "exam_sessions"
    __table_args__ = (
        Index(
            "uq_safety_exam_sessions_archive_level_no",
            "archive_id",
            "level_code",
            "session_no",
            unique=True,
            postgresql_where=NOT_DELETED,
        ),
        Index(
            "uq_safety_exam_sessions_token",
            "token",
            unique=True,
            postgresql_where=text("token IS NOT NULL AND is_deleted = false"),
        ),
        Index("ix_safety_exam_sessions_archive_id", "archive_id"),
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
    session_no: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        comment="场次号：档案＋级次内从 1 递增，重置补考后继续累加不回退",
    )
    token: Mapped[str] = mapped_column(
        String(128),
        nullable=False,
        comment="一次性考试 token（≥128 位随机，不含任何个人信息；链接 ?sojumpparm= 带回）",
    )
    bound_feishu_user_id: Mapped[str | None] = mapped_column(
        String(128),
        nullable=True,
        comment="建场次时员工飞书 user_id 快照（当时未解析为空，事后不追改）",
    )
    pass_score: Mapped[int] = mapped_column(
        Integer, nullable=False, comment="本次判分用的合格线快照（问卷星读不回及格分）"
    )
    pass_score_version: Mapped[str] = mapped_column(
        String(32), nullable=False, comment="合格线版本快照"
    )
    invited_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, comment="考试邀请发出时间（建场次时刻）"
    )
    status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default=EXAM_PENDING_ANSWER,
        server_default=EXAM_PENDING_ANSWER,
        comment="场次状态",
    )
    score: Mapped[Decimal | None] = mapped_column(
        Numeric(5, 1), nullable=True, comment="卷面得分（取到分后写入）"
    )
    result: Mapped[str | None] = mapped_column(
        String(16), nullable=True, comment="考核结果（合格/不合格）"
    )
    wjx_jid: Mapped[int | None] = mapped_column(
        BigInteger, nullable=True, comment="问卷星答卷 id（取到分后写入；幂等键）"
    )
    wjx_index: Mapped[int | None] = mapped_column(
        Integer, nullable=True, comment="问卷星答卷序号"
    )
    submitted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, comment="问卷星答卷提交时间"
    )
    fetched_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, comment="平台取回成绩的时间"
    )
