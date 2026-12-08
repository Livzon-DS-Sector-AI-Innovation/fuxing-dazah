"""safety: 考试场次表；删级次进度考试预留列

本迁移做两件事：
1. 在 safety schema 下新建 exam_sessions（考试场次：每次尝试一行，token 绑定员工
   与场次，取分按 token 对号；(档案,级次,场次号) 与 token 部分唯一）；
2. 删掉 training_level_progress 上 M1 预留的 6 个考试列与 exam_token 唯一索引——
   预留列放不下多次补考，考试记录全部收进场次表，不两处都存。

Revision ID: e5bfc33c5520
Revises: 91b4be3ebd00
Create Date: 2026-12-08 09:20:27.414883
"""

from collections.abc import Sequence
from typing import Any

import sqlalchemy as sa

from alembic import op

revision: str = "e5bfc33c5520"
down_revision: str | None = "91b4be3ebd00"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SCHEMA = "safety"


def _base_columns() -> list[sa.Column[Any]]:
    """BaseModel 自带的列：主键、时间戳、软删除、创建人与更新人。"""
    return [
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("created_by", sa.Uuid(), nullable=True),
        sa.Column("updated_by", sa.Uuid(), nullable=True),
        sa.Column("is_deleted", sa.Boolean(), server_default="false", nullable=False),
    ]


def _base_constraints() -> list[sa.Constraint]:
    return [
        sa.ForeignKeyConstraint(["created_by"], ["identity.users.id"]),
        sa.ForeignKeyConstraint(["updated_by"], ["identity.users.id"]),
    ]


def upgrade() -> None:
    op.create_table(
        "exam_sessions",
        *_base_columns(),
        *_base_constraints(),
        sa.Column(
            "archive_id",
            sa.Uuid(),
            nullable=False,
            comment="档案 id（training_archives.id，不建外键）",
        ),
        sa.Column(
            "level_code",
            sa.String(length=16),
            nullable=False,
            comment="级次（company/department/team）",
        ),
        sa.Column(
            "session_no",
            sa.Integer(),
            nullable=False,
            comment="场次号：档案＋级次内从 1 递增，重置补考后继续累加不回退",
        ),
        sa.Column(
            "token",
            sa.String(length=128),
            nullable=False,
            comment="一次性考试 token（≥128 位随机，不含任何个人信息；链接 ?sojumpparm= 带回）",
        ),
        sa.Column(
            "bound_feishu_user_id",
            sa.String(length=128),
            nullable=True,
            comment="建场次时员工飞书 user_id 快照（当时未解析为空，事后不追改）",
        ),
        sa.Column(
            "pass_score",
            sa.Integer(),
            nullable=False,
            comment="本次判分用的合格线快照（问卷星读不回及格分）",
        ),
        sa.Column(
            "pass_score_version",
            sa.String(length=32),
            nullable=False,
            comment="合格线版本快照",
        ),
        sa.Column(
            "invited_at",
            sa.DateTime(timezone=True),
            nullable=True,
            comment="考试邀请发出时间（建场次时刻）",
        ),
        sa.Column(
            "status",
            sa.String(length=16),
            nullable=False,
            server_default="待作答",
            comment="场次状态",
        ),
        sa.Column(
            "score",
            sa.Numeric(5, 1),
            nullable=True,
            comment="卷面得分（取到分后写入）",
        ),
        sa.Column(
            "result",
            sa.String(length=16),
            nullable=True,
            comment="考核结果（合格/不合格）",
        ),
        sa.Column(
            "wjx_jid",
            sa.BigInteger(),
            nullable=True,
            comment="问卷星答卷 id（取到分后写入；幂等键）",
        ),
        sa.Column(
            "wjx_index",
            sa.Integer(),
            nullable=True,
            comment="问卷星答卷序号",
        ),
        sa.Column(
            "submitted_at",
            sa.DateTime(timezone=True),
            nullable=True,
            comment="问卷星答卷提交时间",
        ),
        sa.Column(
            "fetched_at",
            sa.DateTime(timezone=True),
            nullable=True,
            comment="平台取回成绩的时间",
        ),
        sa.PrimaryKeyConstraint("id"),
        schema=SCHEMA,
    )
    op.create_index(
        "ix_safety_exam_sessions_archive_id",
        "exam_sessions",
        ["archive_id"],
        unique=False,
        schema=SCHEMA,
    )
    op.create_index(
        "uq_safety_exam_sessions_archive_level_no",
        "exam_sessions",
        ["archive_id", "level_code", "session_no"],
        unique=True,
        schema=SCHEMA,
        postgresql_where=sa.text("is_deleted = false"),
    )
    op.create_index(
        "uq_safety_exam_sessions_token",
        "exam_sessions",
        ["token"],
        unique=True,
        schema=SCHEMA,
        postgresql_where=sa.text("token IS NOT NULL AND is_deleted = false"),
    )

    # 级次进度上的考试预留列退场（考试记录收进场次表）
    op.drop_index(
        "uq_safety_training_level_progress_exam_token",
        table_name="training_level_progress",
        schema=SCHEMA,
    )
    for column in (
        "exam_session_no",
        "exam_token",
        "exam_bound_feishu_user_id",
        "exam_score",
        "exam_result",
        "pass_score_version",
    ):
        op.drop_column("training_level_progress", column, schema=SCHEMA)


def downgrade() -> None:
    op.add_column(
        "training_level_progress",
        sa.Column(
            "exam_session_no",
            sa.String(length=32),
            nullable=True,
            comment="考试场次号",
        ),
        schema=SCHEMA,
    )
    op.add_column(
        "training_level_progress",
        sa.Column(
            "exam_token",
            sa.String(length=128),
            nullable=True,
            comment="一次性考试 token（绑定员工与场次）",
        ),
        schema=SCHEMA,
    )
    op.add_column(
        "training_level_progress",
        sa.Column(
            "exam_bound_feishu_user_id",
            sa.String(length=128),
            nullable=True,
            comment="考试 token 绑定的员工飞书 user_id",
        ),
        schema=SCHEMA,
    )
    op.add_column(
        "training_level_progress",
        sa.Column(
            "exam_score",
            sa.Numeric(5, 1),
            nullable=True,
            comment="卷面得分",
        ),
        schema=SCHEMA,
    )
    op.add_column(
        "training_level_progress",
        sa.Column(
            "exam_result",
            sa.String(length=16),
            nullable=True,
            comment="考核结果（合格/不合格）",
        ),
        schema=SCHEMA,
    )
    op.add_column(
        "training_level_progress",
        sa.Column(
            "pass_score_version",
            sa.String(length=32),
            nullable=True,
            comment="合格线版本",
        ),
        schema=SCHEMA,
    )
    op.create_index(
        "uq_safety_training_level_progress_exam_token",
        "training_level_progress",
        ["exam_token"],
        unique=True,
        postgresql_where=sa.text("exam_token IS NOT NULL AND is_deleted = false"),
        schema=SCHEMA,
    )
    op.drop_index(
        "uq_safety_exam_sessions_token",
        table_name="exam_sessions",
        schema=SCHEMA,
    )
    op.drop_index(
        "uq_safety_exam_sessions_archive_level_no",
        table_name="exam_sessions",
        schema=SCHEMA,
    )
    op.drop_index(
        "ix_safety_exam_sessions_archive_id",
        table_name="exam_sessions",
        schema=SCHEMA,
    )
    op.drop_table("exam_sessions", schema=SCHEMA)
