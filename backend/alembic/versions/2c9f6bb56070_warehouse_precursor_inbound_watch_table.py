"""warehouse precursor inbound watch table

易制毒入库登记提醒：入库表的新记录七项填全、连续 2 分钟没有改动后，由仓储机器人私信通知人。
新增 warehouse.precursor_inbound_watches 记每条入库记录的提醒进度（内容稳定了多久、发没发过提醒）。
权威数据在飞书入库表，这里只是提醒进度。

只含 DDL，不写数据。

Revision ID: 2c9f6bb56070
Revises: 48c518f200b9
Create Date: 2026-12-23 14:09:53.044755
"""

from typing import Any

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "2c9f6bb56070"
down_revision: str | None = "48c518f200b9"
branch_labels: str | None = None
depends_on: str | None = None

SCHEMA = "warehouse"
TABLE = "precursor_inbound_watches"


def _base_columns() -> list[sa.Column[Any]]:
    """BaseModel 公共列（与 app/shared/base_model.py 对齐）。"""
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


def _base_fks() -> list[sa.ForeignKeyConstraint]:
    """BaseModel 公共外键（创建人/修改人 → identity.users）。"""
    return [
        sa.ForeignKeyConstraint(["created_by"], ["identity.users.id"]),
        sa.ForeignKeyConstraint(["updated_by"], ["identity.users.id"]),
    ]


def upgrade() -> None:
    op.create_table(
        TABLE,
        sa.Column(
            "record_id",
            sa.String(length=64),
            nullable=False,
            comment="飞书入库表 record_id（未删除行内唯一）",
        ),
        sa.Column(
            "fingerprint",
            sa.String(length=64),
            nullable=False,
            comment="手工列的内容指纹（变了就当作刚改过，重新计时）",
        ),
        sa.Column(
            "stable_since",
            sa.DateTime(timezone=True),
            nullable=False,
            comment="当前内容第一次被读到的时间（最后一次改动的近似）",
        ),
        sa.Column(
            "status",
            sa.String(length=24),
            server_default="pending",
            nullable=False,
            comment=(
                "pending=等待提醒 sent=已提醒 skipped_history=上线前已有的旧记录 "
                "expired=稳定超过 24 小时不再提醒"
            ),
        ),
        sa.Column(
            "notified_at",
            sa.DateTime(timezone=True),
            nullable=True,
            comment="提醒发出的时间",
        ),
        sa.Column(
            "attempts", sa.Integer(), server_default="0", nullable=False, comment="发送尝试次数"
        ),
        sa.Column(
            "last_error",
            sa.String(length=512),
            nullable=True,
            comment="最近一次没能发出的原因",
        ),
        *_base_columns(),
        sa.PrimaryKeyConstraint("id"),
        *_base_fks(),
        schema=SCHEMA,
    )
    # 部分唯一索引只约束未删除行（与 user_department_access 同款写法）
    op.create_index(
        "uq_warehouse_precursor_inbound_watches_record",
        TABLE,
        ["record_id"],
        unique=True,
        schema=SCHEMA,
        postgresql_where=sa.text("is_deleted = false"),
    )
    # 每轮只看还在等提醒的记录，按稳定时间排序
    op.create_index(
        "ix_warehouse_precursor_inbound_watches_status",
        TABLE,
        ["status", "stable_since"],
        unique=False,
        schema=SCHEMA,
    )


def downgrade() -> None:
    op.drop_table(TABLE, schema=SCHEMA)
