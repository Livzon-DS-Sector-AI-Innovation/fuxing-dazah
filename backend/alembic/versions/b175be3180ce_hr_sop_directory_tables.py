"""hr SOP 目录重制：SOP 主数据、岗位、岗位-文件关联、过时文件库

SOP 目录由三个基底组成，这里新建它们的四张表（与旧的 hr.sop_catalog / hr.position_trainings
是两组表：旧表还在给入职培训供数，本次不动）：
1. hr.sop_documents：【SOP目录】主数据，一个编号一行，只由上传目录文件写入
2. hr.sop_positions：【岗位管理目录】的岗位（部门 + 名称）
3. hr.sop_position_items：岗位要培训的文件（岗位 ↔ SOP 主数据的关联）
4. hr.sop_obsolete_documents：【SOP过时文件库】，命中的编号上传时跳过、存量目录里剔除

只含这四张表的 DDL：autogenerate 带出的其它模块变更与本需求无关，已剔除。
本迁移不带外键约束（仓库惯例，BaseModel 的 created_by/updated_by FK 不落库），也不写数据。

Revision ID: b175be3180ce
Revises: 29289506e539
Create Date: 2026-12-11 10:32:22.827497
"""

from typing import Any

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "b175be3180ce"
down_revision: str | None = "29289506e539"
branch_labels: str | None = None
depends_on: str | None = None

SCHEMA = "hr"
DOCUMENTS = "sop_documents"
POSITIONS = "sop_positions"
ITEMS = "sop_position_items"
OBSOLETE = "sop_obsolete_documents"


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
        DOCUMENTS,
        sa.Column(
            "sop_number",
            sa.String(length=64),
            nullable=False,
            comment="文件编号（不含版本段）",
        ),
        sa.Column(
            "file_name",
            sa.String(length=256),
            nullable=False,
            comment="文件名称（中文）",
        ),
        sa.Column(
            "file_name_en",
            sa.String(length=512),
            nullable=True,
            comment="文件名称（英文）",
        ),
        sa.Column(
            "file_type", sa.String(length=16), nullable=True, comment="标准文件 / 记录"
        ),
        sa.Column(
            "department",
            sa.String(length=128),
            nullable=True,
            comment="归属部门（上传时所选）",
        ),
        sa.Column(
            "version",
            sa.String(length=16),
            nullable=True,
            comment="最近一次上传到的版本段",
        ),
        sa.Column("effective_date", sa.Date(), nullable=True, comment="生效日期"),
        sa.Column(
            "source_file",
            sa.String(length=256),
            nullable=True,
            comment="最近一次带入它的目录文件名",
        ),
        *_base_columns(),
        sa.PrimaryKeyConstraint("id"),
        schema=SCHEMA,
    )
    op.create_index(
        "ix_sop_documents_number",
        DOCUMENTS,
        ["sop_number"],
        unique=False,
        schema=SCHEMA,
    )
    op.create_index(
        "ix_sop_documents_department",
        DOCUMENTS,
        ["department"],
        unique=False,
        schema=SCHEMA,
    )

    op.create_table(
        POSITIONS,
        sa.Column(
            "department", sa.String(length=128), nullable=False, comment="所属部门"
        ),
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

    op.create_table(
        ITEMS,
        sa.Column(
            "position_id",
            sa.Uuid(),
            nullable=False,
            comment="岗位 ID（逻辑关联，无外键）",
        ),
        sa.Column(
            "sop_document_id",
            sa.Uuid(),
            nullable=False,
            comment="SOP 主数据 ID（逻辑关联，无外键）",
        ),
        sa.Column(
            "subject",
            sa.String(length=128),
            nullable=True,
            comment="适用对象：目录文件名括号里的最后一段（品种 / 车间）；手工添加的可以为空",
        ),
        sa.Column(
            "variant",
            sa.String(length=64),
            nullable=True,
            comment="同一对象多份目录之间的后缀（A线 / REC）；重新上传按「对象 + 后缀」替换",
        ),
        sa.Column(
            "source",
            sa.String(length=16),
            server_default="upload",
            nullable=False,
            comment="来源：upload=上传目录带入，manual=在岗位上手工添加",
        ),
        sa.Column(
            "source_file",
            sa.String(length=256),
            nullable=True,
            comment="最近一次带入它的目录文件名",
        ),
        sa.Column(
            "group_order",
            sa.Integer(),
            server_default="0",
            nullable=False,
            comment="所在分组在岗位内的排序：按分组第一次出现的先后，重新上传不变",
        ),
        sa.Column(
            "sort_order",
            sa.Integer(),
            server_default="0",
            nullable=False,
            comment="组内排序",
        ),
        sa.Column(
            "removed_reason",
            sa.String(length=16),
            nullable=True,
            comment="软删原因：obsolete=因过时剔除（移出过时库时原样恢复）；空=手工移除或随岗位删除",
        ),
        *_base_columns(),
        sa.PrimaryKeyConstraint("id"),
        schema=SCHEMA,
    )
    op.create_index(
        "ix_sop_position_items_position",
        ITEMS,
        ["position_id"],
        unique=False,
        schema=SCHEMA,
    )
    op.create_index(
        "ix_sop_position_items_document",
        ITEMS,
        ["sop_document_id"],
        unique=False,
        schema=SCHEMA,
    )

    op.create_table(
        OBSOLETE,
        sa.Column(
            "sop_number",
            sa.String(length=64),
            nullable=False,
            comment="文件编号（不含版本段）",
        ),
        sa.Column(
            "file_name",
            sa.String(length=256),
            nullable=True,
            comment="剔除时的文件名称",
        ),
        sa.Column("file_name_en", sa.String(length=512), nullable=True),
        sa.Column(
            "department",
            sa.String(length=128),
            nullable=True,
            comment="剔除时的归属部门",
        ),
        sa.Column("version", sa.String(length=16), nullable=True),
        sa.Column("effective_date", sa.Date(), nullable=True),
        sa.Column(
            "reason",
            sa.String(length=256),
            nullable=True,
            comment="过时原因（重新上传后不再出现 / 手工填写的说明）",
        ),
        sa.Column(
            "source",
            sa.String(length=16),
            server_default="manual",
            nullable=False,
            comment="来源：upload=重新上传目录后自动识别，manual=手工登记",
        ),
        *_base_columns(),
        sa.PrimaryKeyConstraint("id"),
        schema=SCHEMA,
    )
    op.create_index(
        "ix_sop_obsolete_documents_number",
        OBSOLETE,
        ["sop_number"],
        unique=False,
        schema=SCHEMA,
    )
    op.create_index(
        "ix_sop_obsolete_documents_department",
        OBSOLETE,
        ["department"],
        unique=False,
        schema=SCHEMA,
    )


def downgrade() -> None:
    op.drop_index(
        "ix_sop_obsolete_documents_department", table_name=OBSOLETE, schema=SCHEMA
    )
    op.drop_index(
        "ix_sop_obsolete_documents_number", table_name=OBSOLETE, schema=SCHEMA
    )
    op.drop_table(OBSOLETE, schema=SCHEMA)
    op.drop_index("ix_sop_position_items_document", table_name=ITEMS, schema=SCHEMA)
    op.drop_index("ix_sop_position_items_position", table_name=ITEMS, schema=SCHEMA)
    op.drop_table(ITEMS, schema=SCHEMA)
    op.drop_index("ix_sop_positions_department", table_name=POSITIONS, schema=SCHEMA)
    op.drop_table(POSITIONS, schema=SCHEMA)
    op.drop_index("ix_sop_documents_department", table_name=DOCUMENTS, schema=SCHEMA)
    op.drop_index("ix_sop_documents_number", table_name=DOCUMENTS, schema=SCHEMA)
    op.drop_table(DOCUMENTS, schema=SCHEMA)
