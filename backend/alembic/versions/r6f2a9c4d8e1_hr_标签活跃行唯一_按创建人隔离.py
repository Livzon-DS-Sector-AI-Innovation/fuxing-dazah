"""hr 员工标签活跃行唯一索引：加创建人维度（分类按创建人隔离）

原 uq_employee_tags_active 是 (employee_number, tag_name) 部分唯一索引——不含创建人。
别的账号给同一个人打过同名标签时，当前账号再打同名标签会被 INSERT ... ON CONFLICT
DO NOTHING 静默吞掉：分类人数统计少 1 人（名单/导出按人显示标签看着是对的）。

2026-12-22 用户口径：标签按创建人隔离，各账号的同名标签互不相干。唯一索引改为
(employee_number, tag_name, created_by)。存量数据在原索引下不可能有跨创建人重复，
重建索引不会失败；降级时若已产生跨创建人重复行会失败，属预期（需先清理再降级）。

Revision ID: r6f2a9c4d8e1
Revises: q1b3e8d5c7a9
Create Date: 2026-12-22 17:00:00.000000
"""

from typing import Any

import sqlalchemy as sa

from alembic import op

revision: str = "r6f2a9c4d8e1"
down_revision: str | None = "q1b3e8d5c7a9"
branch_labels: Any = None
depends_on: Any = None

_INDEX_NAME = "uq_employee_tags_active"
_WHERE = "is_deleted = false"


def upgrade() -> None:
    op.drop_index(
        _INDEX_NAME,
        table_name="employee_tags",
        schema="hr",
        postgresql_where=sa.text(_WHERE),
    )
    op.create_index(
        _INDEX_NAME,
        "employee_tags",
        ["employee_number", "tag_name", "created_by"],
        unique=True,
        schema="hr",
        postgresql_where=sa.text(_WHERE),
    )


def downgrade() -> None:
    op.drop_index(
        _INDEX_NAME,
        table_name="employee_tags",
        schema="hr",
        postgresql_where=sa.text(_WHERE),
    )
    op.create_index(
        _INDEX_NAME,
        "employee_tags",
        ["employee_number", "tag_name"],
        unique=True,
        schema="hr",
        postgresql_where=sa.text(_WHERE),
    )
