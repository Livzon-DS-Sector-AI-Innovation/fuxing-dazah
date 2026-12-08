"""safety: 发卡出口表、回调收件箱表，档案与变更记录加列。

本迁移做两件事：
1. 在 safety schema 下新建 2 张表：card_deliveries（发卡出口：状态机推进时先入库，
   发送器再按表发送，可重试、不重发）、card_callback_events（回调收件箱：长连接收到
   卡片回调先落库并应答，再异步处理，失败可重试、不丢）；
2. 加列：training_archives 加「中转表待更新时间」与员工角色授权状态共 4 列，
   archive_change_logs 加「飞书操作人账号」1 列（在卡片上点按钮的人）。

手工清理说明：autogenerate 混入了其他模块（quality/hr/energy 等）的无关 DDL，
本文件只保留 safety 的部分；表与索引定义取自 autogenerate 结果。

Revision ID: 91b4be3ebd00
Revises: 083a8bdd7859
Create Date: 2026-12-07 09:43:14.874227
"""

from collections.abc import Sequence
from typing import Any

import sqlalchemy as sa

from alembic import op

revision: str = "91b4be3ebd00"
down_revision: str | None = "083a8bdd7859"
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
        "card_deliveries",
        sa.Column("archive_id", sa.Uuid(), nullable=False, comment="档案 id（training_archives.id，不建外键）"),
        sa.Column("card_type", sa.String(length=32), nullable=False, comment="卡片类型"),
        sa.Column("level_code", sa.String(length=16), nullable=True, comment="级次（与级次无关的卡为空）"),
        sa.Column(
            "audience",
            sa.String(length=32),
            nullable=False,
            comment="受众：employee/company_trainer/dept_trainer/team_trainer/safety_office/result",
        ),
        sa.Column(
            "dedupe_key",
            sa.String(length=120),
            nullable=False,
            comment="去重键：同一个键只存在一行，同一张卡不重发",
        ),
        sa.Column("payload", sa.JSON(), nullable=True, comment="卡片参数（如待补正的原因、结果卡的文字）"),
        sa.Column(
            "recipient_feishu_user_id",
            sa.String(length=128),
            nullable=True,
            comment="收件人飞书 user_id（发送时确定）",
        ),
        sa.Column("status", sa.String(length=16), nullable=False, comment="发送状态"),
        sa.Column("attempts", sa.Integer(), server_default="0", nullable=False, comment="已尝试发送次数"),
        sa.Column(
            "next_attempt_at",
            sa.DateTime(timezone=True),
            nullable=True,
            comment="最早可发送时间（退避或静默时段）",
        ),
        sa.Column("claimed_at", sa.DateTime(timezone=True), nullable=True, comment="开始发送的时间（判断丢失用）"),
        sa.Column("message_id", sa.String(length=64), nullable=True, comment="发出后的消息 id"),
        sa.Column("error", sa.Text(), nullable=True, comment="最近一次出错信息"),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True, comment="送达时间"),
        *_base_columns(),
        *_base_constraints(),
        sa.PrimaryKeyConstraint("id"),
        schema=SCHEMA,
    )
    op.create_index(
        "ix_safety_card_deliveries_archive_id", "card_deliveries", ["archive_id"], unique=False, schema=SCHEMA
    )
    op.create_index(
        "ix_safety_card_deliveries_status_next",
        "card_deliveries",
        ["status", "next_attempt_at"],
        unique=False,
        schema=SCHEMA,
    )
    op.create_index(
        "uq_safety_card_deliveries_dedupe_key",
        "card_deliveries",
        ["dedupe_key"],
        unique=True,
        schema=SCHEMA,
        postgresql_where=sa.text("is_deleted = false"),
    )
    op.create_index(
        "uq_safety_card_deliveries_message_id",
        "card_deliveries",
        ["message_id"],
        unique=True,
        schema=SCHEMA,
        postgresql_where=sa.text("message_id IS NOT NULL AND is_deleted = false"),
    )

    op.create_table(
        "card_callback_events",
        sa.Column(
            "event_id",
            sa.String(length=128),
            nullable=True,
            comment="飞书事件 id（事件头里的；旧格式卡片回调没有）",
        ),
        sa.Column("event_type", sa.String(length=64), nullable=False, comment="事件类型（card.action.trigger 或 card）"),
        sa.Column("message_id", sa.String(length=64), nullable=True, comment="被点击的卡片消息 id"),
        sa.Column("delivery_id", sa.Uuid(), nullable=True, comment="对应的发卡出口行 id（处理时回填）"),
        sa.Column("archive_id", sa.Uuid(), nullable=True, comment="档案 id（处理时回填）"),
        sa.Column("action_name", sa.String(length=64), nullable=True, comment="按钮动作名"),
        sa.Column("operator_feishu_user_id", sa.String(length=128), nullable=True, comment="点按钮的人的飞书 user_id"),
        sa.Column("payload", sa.JSON(), nullable=False, comment="原始事件"),
        sa.Column("status", sa.String(length=16), nullable=False, comment="处理状态"),
        sa.Column("attempts", sa.Integer(), server_default="0", nullable=False, comment="已尝试处理次数"),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=True, comment="失败后最早可重试时间"),
        sa.Column("result", sa.String(length=256), nullable=True, comment="处理结果（给人的提示语）"),
        sa.Column("last_error", sa.Text(), nullable=True, comment="最近一次出错信息"),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False, comment="收到时间"),
        sa.Column("processed_at", sa.DateTime(timezone=True), nullable=True, comment="处理完成时间"),
        *_base_columns(),
        *_base_constraints(),
        sa.PrimaryKeyConstraint("id"),
        schema=SCHEMA,
    )
    op.create_index(
        "ix_safety_card_callback_events_message_id",
        "card_callback_events",
        ["message_id"],
        unique=False,
        schema=SCHEMA,
    )
    op.create_index(
        "ix_safety_card_callback_events_status_next",
        "card_callback_events",
        ["status", "next_attempt_at"],
        unique=False,
        schema=SCHEMA,
    )
    op.create_index(
        "uq_safety_card_callback_events_event_id",
        "card_callback_events",
        ["event_id"],
        unique=True,
        schema=SCHEMA,
        postgresql_where=sa.text("event_id IS NOT NULL AND is_deleted = false"),
    )

    op.add_column(
        "training_archives",
        sa.Column(
            "transit_dirty_at",
            sa.DateTime(timezone=True),
            nullable=True,
            comment="中转表待更新时间：晚于 transit_synced_at 就需要再同步一次",
        ),
        schema=SCHEMA,
    )
    op.add_column(
        "training_archives",
        sa.Column(
            "access_granted_to",
            sa.String(length=128),
            nullable=True,
            comment="已加入中转表「员工」角色的员工飞书 user_id（空＝未授权）",
        ),
        schema=SCHEMA,
    )
    op.add_column(
        "training_archives",
        sa.Column("access_attempts", sa.Integer(), server_default="0", nullable=False, comment="授权已尝试次数"),
        schema=SCHEMA,
    )
    op.add_column(
        "training_archives",
        sa.Column("access_error", sa.Text(), nullable=True, comment="最近一次授权出错信息"),
        schema=SCHEMA,
    )
    op.add_column(
        "archive_change_logs",
        sa.Column(
            "operator_feishu_user_id",
            sa.String(length=128),
            nullable=True,
            comment="操作人飞书 user_id（在卡片上点按钮的人）",
        ),
        schema=SCHEMA,
    )


def downgrade() -> None:
    op.drop_column("archive_change_logs", "operator_feishu_user_id", schema=SCHEMA)
    op.drop_column("training_archives", "access_error", schema=SCHEMA)
    op.drop_column("training_archives", "access_attempts", schema=SCHEMA)
    op.drop_column("training_archives", "access_granted_to", schema=SCHEMA)
    op.drop_column("training_archives", "transit_dirty_at", schema=SCHEMA)

    op.drop_index(
        "uq_safety_card_callback_events_event_id",
        table_name="card_callback_events",
        schema=SCHEMA,
        postgresql_where=sa.text("event_id IS NOT NULL AND is_deleted = false"),
    )
    op.drop_index("ix_safety_card_callback_events_status_next", table_name="card_callback_events", schema=SCHEMA)
    op.drop_index("ix_safety_card_callback_events_message_id", table_name="card_callback_events", schema=SCHEMA)
    op.drop_table("card_callback_events", schema=SCHEMA)

    op.drop_index(
        "uq_safety_card_deliveries_message_id",
        table_name="card_deliveries",
        schema=SCHEMA,
        postgresql_where=sa.text("message_id IS NOT NULL AND is_deleted = false"),
    )
    op.drop_index(
        "uq_safety_card_deliveries_dedupe_key",
        table_name="card_deliveries",
        schema=SCHEMA,
        postgresql_where=sa.text("is_deleted = false"),
    )
    op.drop_index("ix_safety_card_deliveries_status_next", table_name="card_deliveries", schema=SCHEMA)
    op.drop_index("ix_safety_card_deliveries_archive_id", table_name="card_deliveries", schema=SCHEMA)
    op.drop_table("card_deliveries", schema=SCHEMA)
