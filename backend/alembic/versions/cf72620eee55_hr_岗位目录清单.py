"""hr SOP 目录：岗位目录清单

岗位目录里岗位勾选板块得到文件并集，那是「板块决定」的只读清单。这次给每个岗位加一份
培训管理员自己维护的「岗位目录清单」，导出「员工培训目录清单」（TEM.01.1106.003）：
1. 新建 hr.sop_position_catalogs：一个岗位一份清单，只存表头（培训类别）；行存在 = 保存过；
2. 新建 hr.sop_position_catalog_items：清单明细，一行一份培训文件，保存后可自由增删改排序。

只含 DDL，新建表不带外键（仓库惯例），不写数据。清单不参与入职培训取数。

Revision ID: cf72620eee55
Revises: 0649ee423da7
Create Date: 2026-12-17 14:37:25.130918
"""

from typing import Any

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "cf72620eee55"
down_revision: str | None = "0649ee423da7"
branch_labels: str | None = None
depends_on: str | None = None

SCHEMA = "hr"
CATALOGS = "sop_position_catalogs"
CATALOG_ITEMS = "sop_position_catalog_items"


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
    # ── 清单：一个岗位一份，只存表头 ──
    op.create_table(
        CATALOGS,
        sa.Column(
            "position_id",
            sa.Uuid(),
            nullable=False,
            comment="岗位 ID（逻辑关联，无外键）",
        ),
        sa.Column(
            "training_category",
            sa.String(length=128),
            nullable=True,
            comment="培训类别（导出表头，培训管理员手填）",
        ),
        *_base_columns(),
        sa.PrimaryKeyConstraint("id"),
        schema=SCHEMA,
    )
    # 一个岗位只有一份有效清单（部分唯一索引，软删的不占位）
    op.create_index(
        "ix_sop_position_catalogs_position_unique",
        CATALOGS,
        ["position_id"],
        unique=True,
        schema=SCHEMA,
        postgresql_where=sa.text("is_deleted = false"),
    )

    # ── 清单明细：一行一份培训文件 ──
    op.create_table(
        CATALOG_ITEMS,
        sa.Column(
            "catalog_id",
            sa.Uuid(),
            nullable=False,
            comment="清单 ID（逻辑关联，无外键）",
        ),
        sa.Column(
            "sop_document_id",
            sa.Uuid(),
            nullable=True,
            comment="SOP 主数据 ID（逻辑关联）；手填的行为空",
        ),
        sa.Column(
            "sop_number",
            sa.String(length=64),
            server_default="",
            nullable=False,
            comment="文件编号（导出「文件编号」列）",
        ),
        sa.Column(
            "file_name",
            sa.String(length=256),
            nullable=False,
            comment="文件名称（导出「培训内容/文件名称」列）",
        ),
        sa.Column(
            "section_name",
            sa.String(length=128),
            nullable=True,
            comment="从板块带出时所在的板块名；目录挑选、手填的为空",
        ),
        sa.Column(
            "source",
            sa.String(length=16),
            server_default="section",
            nullable=False,
            comment="来源：section=从板块带出，catalog=从 SOP 目录挑选，manual=手填",
        ),
        sa.Column(
            "sort_order",
            sa.Integer(),
            server_default="0",
            nullable=False,
            comment="清单内顺序",
        ),
        *_base_columns(),
        sa.PrimaryKeyConstraint("id"),
        schema=SCHEMA,
    )
    op.create_index(
        "ix_sop_position_catalog_items_catalog",
        CATALOG_ITEMS,
        ["catalog_id"],
        unique=False,
        schema=SCHEMA,
    )


def downgrade() -> None:
    op.drop_index(
        "ix_sop_position_catalog_items_catalog", table_name=CATALOG_ITEMS, schema=SCHEMA
    )
    op.drop_table(CATALOG_ITEMS, schema=SCHEMA)
    op.drop_index(
        "ix_sop_position_catalogs_position_unique",
        table_name=CATALOGS,
        schema=SCHEMA,
        postgresql_where=sa.text("is_deleted = false"),
    )
    op.drop_table(CATALOGS, schema=SCHEMA)
