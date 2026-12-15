"""sop_directory_unique_indexes

review 11：SOP 目录「先查后写」的唯一性加库级兜底——三个带 is_deleted=false 的
部分唯一索引（软删行不占坑，同 hr.employees 的部分唯一索引口径）：

- sop_positions(department, name)：部门内岗位名唯一
- sop_sections(department, name)：部门内板块名唯一（上传自动建板块/手动新建/改名同口径）
- sop_documents(sop_number)：文件编号全局唯一
- factory_training_dept_records(batch_id, department, COALESCE(session_name,''))：
  同批次同部门的场次名唯一（空名=默认场次，COALESCE 后同组）

注意：若存量库已有重复行，CREATE UNIQUE INDEX 会失败——部署前先按
「保留最新一条、软删其余」清理重复，再跑 upgrade。

Revision ID: bbb26a6e300d
Revises: c3d8a52f61b4
Create Date: 2026-12-14 18:24:04.244191
"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'bbb26a6e300d'
down_revision: str | None = 'c3d8a52f61b4'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_index(
        "ix_sop_positions_dept_name_unique",
        "sop_positions",
        ["department", "name"],
        unique=True,
        schema="hr",
        postgresql_where=sa.text("is_deleted = false"),
    )
    op.create_index(
        "ix_sop_sections_dept_name_unique",
        "sop_sections",
        ["department", "name"],
        unique=True,
        schema="hr",
        postgresql_where=sa.text("is_deleted = false"),
    )
    op.create_index(
        "ix_sop_documents_number_unique",
        "sop_documents",
        ["sop_number"],
        unique=True,
        schema="hr",
        postgresql_where=sa.text("is_deleted = false"),
    )
    op.create_index(
        "ix_factory_dept_records_session_unique",
        "factory_training_dept_records",
        ["batch_id", "department", sa.text("COALESCE(session_name, '')")],
        unique=True,
        schema="hr",
        postgresql_where=sa.text("is_deleted = false"),
    )


def downgrade() -> None:
    op.drop_index(
        "ix_factory_dept_records_session_unique", table_name="factory_training_dept_records", schema="hr"
    )
    op.drop_index("ix_sop_documents_number_unique", table_name="sop_documents", schema="hr")
    op.drop_index("ix_sop_sections_dept_name_unique", table_name="sop_sections", schema="hr")
    op.drop_index("ix_sop_positions_dept_name_unique", table_name="sop_positions", schema="hr")
