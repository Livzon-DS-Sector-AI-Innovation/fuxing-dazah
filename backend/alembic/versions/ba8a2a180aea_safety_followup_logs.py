"""safety: 催办留痕表（followup_logs）

M5 跟进引擎的唯一新增表：每次实际发出的催办一条（档案、情形、第几次、收件人、
等待时长、动作、入队时间）。运行流水，不进变更记录；(档案, 情形, 第几次) 活行唯一，
催办的去重键 occurrence 从这里的条数推出来。设置键全是键值表条目，无 DDL。

Revision ID: ba8a2a180aea
Revises: b0ea6ce98811
Create Date: 2026-12-09
"""

from collections.abc import Sequence
from typing import Any

import sqlalchemy as sa

from alembic import op

revision: str = "ba8a2a180aea"
down_revision: str | None = "b0ea6ce98811"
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
        "followup_logs",
        *_base_columns(),
        *_base_constraints(),
        sa.Column(
            "archive_id",
            sa.Uuid(),
            nullable=True,
            comment="档案 id（training_archives.id，不建外键）；全局情形（取分链路异常）为空",
        ),
        sa.Column(
            "situation",
            sa.String(length=32),
            nullable=False,
            comment="情形码（unreached/team_confirm/task_not_scheduled/…）",
        ),
        sa.Column(
            "occurrence",
            sa.Integer(),
            nullable=False,
            comment="第几次催办（该档案该情形从 1 递增；去重键的最后一截）",
        ),
        sa.Column(
            "recipient_name",
            sa.String(length=64),
            nullable=True,
            comment="收件人姓名（解析不到时为空）",
        ),
        sa.Column(
            "recipient_user_id",
            sa.String(length=128),
            nullable=True,
            comment="收件人飞书 user_id",
        ),
        sa.Column(
            "wait_text",
            sa.String(length=64),
            nullable=False,
            comment="卡面上的等待时长文案（如「已等待 3 天」）",
        ),
        sa.Column(
            "action",
            sa.String(length=64),
            nullable=False,
            comment="动作摘要（重发任务卡/重发签字卡/通知卡…）",
        ),
        sa.Column(
            "reminded_at",
            sa.DateTime(timezone=True),
            nullable=False,
            comment="催办入队时间（重复催办的间隔从最近一条算起）",
        ),
        sa.PrimaryKeyConstraint("id"),
        schema=SCHEMA,
    )
    op.create_index(
        "ix_safety_followup_logs_archive_id",
        "followup_logs",
        ["archive_id"],
        unique=False,
        schema=SCHEMA,
    )
    op.create_index(
        "uq_safety_followup_logs_archive_situation_occurrence",
        "followup_logs",
        ["archive_id", "situation", "occurrence"],
        unique=True,
        schema=SCHEMA,
        postgresql_where=sa.text("is_deleted = false"),
    )


def downgrade() -> None:
    op.drop_index(
        "uq_safety_followup_logs_archive_situation_occurrence",
        table_name="followup_logs",
        schema=SCHEMA,
    )
    op.drop_index(
        "ix_safety_followup_logs_archive_id",
        table_name="followup_logs",
        schema=SCHEMA,
    )
    op.drop_table("followup_logs", schema=SCHEMA)
