"""hr SOP 目录：岗位与板块拆分

原来的「岗位管理目录」里收的其实是 QA 文件目录的板块（管理制度、物料检验、发酵生产（一）…），
不是检验员这类真岗位。这次拆成两层：
1. hr.sop_positions 改名 hr.sop_sections：它装的就是板块（数据随表带走，不写业务数据）；
2. hr.sop_position_items 改名 hr.sop_section_items，position_id → section_id；
3. 新建 hr.sop_positions：真岗位（检验员这类），按部门手工维护；
4. 新建 hr.sop_position_sections：岗位 ↔ 板块关联，岗位的文件清单 = 所挂板块文件的并集。

只含 DDL：改名用 rename（数据、关联原样保留），新建表不带外键（仓库惯例），不写数据。

Revision ID: c3d8a52f61b4
Revises: 9d2e4a7b63f1
Create Date: 2026-12-14 11:20:00.000000
"""

from typing import Any

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "c3d8a52f61b4"
down_revision: str | None = "9d2e4a7b63f1"
branch_labels: str | None = None
depends_on: str | None = None

SCHEMA = "hr"
POSITIONS = "sop_positions"
SECTIONS = "sop_sections"
SECTION_ITEMS = "sop_section_items"
POSITION_SECTIONS = "sop_position_sections"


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
    # ── 板块：原「岗位」两表改名，数据随表带走 ──
    op.rename_table(POSITIONS, SECTIONS, schema=SCHEMA)
    op.rename_table("sop_position_items", SECTION_ITEMS, schema=SCHEMA)

    # 改表名不会跟着改索引名，逐个对齐
    op.execute(f'ALTER INDEX "{SCHEMA}".ix_sop_positions_department RENAME TO ix_sop_sections_department')
    op.execute(f'ALTER INDEX "{SCHEMA}".ix_sop_position_items_position RENAME TO ix_sop_section_items_section')
    op.execute(f'ALTER INDEX "{SCHEMA}".ix_sop_position_items_document RENAME TO ix_sop_section_items_document')

    op.alter_column(
        SECTION_ITEMS,
        "position_id",
        new_column_name="section_id",
        existing_type=sa.Uuid(),
        existing_nullable=False,
        comment="板块 ID（逻辑关联，无外键）",
        schema=SCHEMA,
    )
    op.alter_column(
        SECTIONS,
        "name",
        existing_type=sa.String(length=128),
        existing_nullable=False,
        comment="板块名称（部门内唯一）",
        schema=SCHEMA,
    )
    op.alter_column(
        SECTION_ITEMS,
        "source",
        existing_type=sa.String(length=16),
        existing_nullable=False,
        comment="来源：upload=上传目录带入，manual=在板块下手工添加",
        schema=SCHEMA,
    )
    op.alter_column(
        SECTION_ITEMS,
        "removed_reason",
        existing_type=sa.String(length=16),
        existing_comment="软删原因：obsolete=因过时剔除（移出过时库时原样恢复）；空=手工移除或随岗位删除",
        comment="软删原因：obsolete=因过时剔除（移出过时库时原样恢复）；空=手工移除或随板块删除",
        schema=SCHEMA,
    )

    # ── 真岗位：检验员这类，按部门手工维护 ──
    op.create_table(
        POSITIONS,
        sa.Column("department", sa.String(length=128), nullable=False, comment="所属部门"),
        sa.Column(
            "name",
            sa.String(length=128),
            nullable=False,
            comment="岗位名称（部门内唯一）",
        ),
        sa.Column(
            "sort_order",
            sa.Integer(),
            server_default="0",
            nullable=False,
            comment="排序",
        ),
        *_base_columns(),
        sa.PrimaryKeyConstraint("id"),
        schema=SCHEMA,
    )
    op.create_index(
        "ix_sop_positions_department",
        POSITIONS,
        ["department"],
        unique=False,
        schema=SCHEMA,
    )

    # ── 岗位 ↔ 板块关联：岗位勾选若干板块，文件清单 = 并集 ──
    op.create_table(
        POSITION_SECTIONS,
        sa.Column(
            "position_id",
            sa.Uuid(),
            nullable=False,
            comment="岗位 ID（逻辑关联，无外键）",
        ),
        sa.Column(
            "section_id",
            sa.Uuid(),
            nullable=False,
            comment="板块 ID（逻辑关联，无外键）",
        ),
        sa.Column(
            "sort_order",
            sa.Integer(),
            server_default="0",
            nullable=False,
            comment="板块在岗位内的排序",
        ),
        *_base_columns(),
        sa.PrimaryKeyConstraint("id"),
        schema=SCHEMA,
    )
    op.create_index(
        "ix_sop_position_sections_position",
        POSITION_SECTIONS,
        ["position_id"],
        unique=False,
        schema=SCHEMA,
    )
    op.create_index(
        "ix_sop_position_sections_section",
        POSITION_SECTIONS,
        ["section_id"],
        unique=False,
        schema=SCHEMA,
    )


def downgrade() -> None:
    op.drop_index(
        "ix_sop_position_sections_section", table_name=POSITION_SECTIONS, schema=SCHEMA
    )
    op.drop_index(
        "ix_sop_position_sections_position", table_name=POSITION_SECTIONS, schema=SCHEMA
    )
    op.drop_table(POSITION_SECTIONS, schema=SCHEMA)
    op.drop_index(
        "ix_sop_positions_department", table_name=POSITIONS, schema=SCHEMA
    )
    op.drop_table(POSITIONS, schema=SCHEMA)

    op.alter_column(
        SECTION_ITEMS,
        "section_id",
        new_column_name="position_id",
        existing_type=sa.Uuid(),
        existing_nullable=False,
        comment="岗位 ID（逻辑关联，无外键）",
        schema=SCHEMA,
    )
    op.alter_column(
        SECTIONS,
        "name",
        existing_type=sa.String(length=128),
        existing_nullable=False,
        comment="岗位名称（部门内唯一）",
        schema=SCHEMA,
    )
    op.alter_column(
        SECTION_ITEMS,
        "source",
        existing_type=sa.String(length=16),
        existing_nullable=False,
        comment="来源：upload=上传目录带入，manual=在岗位上手工添加",
        schema=SCHEMA,
    )
    op.alter_column(
        SECTION_ITEMS,
        "removed_reason",
        existing_type=sa.String(length=16),
        comment="软删原因：obsolete=因过时剔除（移出过时库时原样恢复）；空=手工移除或随岗位删除",
        schema=SCHEMA,
    )
    op.execute(f'ALTER INDEX "{SCHEMA}".ix_sop_section_items_document RENAME TO ix_sop_position_items_document')
    op.execute(f'ALTER INDEX "{SCHEMA}".ix_sop_section_items_section RENAME TO ix_sop_position_items_position')
    op.execute(f'ALTER INDEX "{SCHEMA}".ix_sop_sections_department RENAME TO ix_sop_positions_department')
    op.rename_table(SECTION_ITEMS, "sop_position_items", schema=SCHEMA)
    op.rename_table(SECTIONS, POSITIONS, schema=SCHEMA)
