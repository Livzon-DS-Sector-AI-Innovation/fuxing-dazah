"""hr 培训品种字典表

新建 hr.training_varieties：名单「品种 / 兼任品种」下拉与授权「品种限定」的选项来源
（此前只有名单存量值，新品种进不来）。只含 DDL，不写数据；存量品种名继续由名单兜底
（选项池 = 启用字典 ∪ 名单存量值，见 employee_sync/variety_dict），无需回填迁移。

Revision ID: 48c518f200b9
Revises: b7e2a5c9d4f3
Create Date: 2026-12-18 11:35:00.000000
"""

from typing import Any

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "48c518f200b9"
down_revision: str | None = "b7e2a5c9d4f3"
branch_labels: str | None = None
depends_on: str | None = None

SCHEMA = "hr"
TABLE = "training_varieties"


def _base_columns() -> list[sa.Column[Any]]:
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


def upgrade() -> None:
    op.create_table(
        TABLE,
        sa.Column("name", sa.String(length=64), nullable=False, comment="品种名"),
        sa.Column(
            "is_active",
            sa.Boolean(),
            server_default="true",
            nullable=False,
            comment="启用中（false=停用，不出现在编辑下拉与授权选项）",
        ),
        *_base_columns(),
        sa.PrimaryKeyConstraint("id"),
        schema=SCHEMA,
    )
    # 部分唯一索引只约束未删除行：软删后可重加同名（与 user_department_access 同款写法）
    op.create_index(
        "uq_training_varieties_name_active",
        TABLE,
        ["name"],
        unique=True,
        schema=SCHEMA,
        postgresql_where=sa.text("is_deleted = false"),
    )


def downgrade() -> None:
    op.drop_index(
        "uq_training_varieties_name_active",
        table_name=TABLE,
        schema=SCHEMA,
    )
    op.drop_table(TABLE, schema=SCHEMA)
