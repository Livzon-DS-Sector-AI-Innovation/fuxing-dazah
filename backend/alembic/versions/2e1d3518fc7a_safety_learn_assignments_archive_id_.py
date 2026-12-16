"""safety learn assignments archive id index

L3 审查修复：learn_assignments.archive_id 是档案汇总/门槛/催办/进度/列表筛选
的全部取数列，补普通索引（原表只有 employee_no/course_id/status 三条）。

Revision ID: 2e1d3518fc7a
Revises: c58880a39436
Create Date: 2026-12-15 14:00:55.246237
"""
from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = '2e1d3518fc7a'
down_revision: str | None = 'c58880a39436'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_index(
        'ix_safety_learn_assignments_archive_id',
        'learn_assignments',
        ['archive_id'],
        schema='safety',
    )


def downgrade() -> None:
    op.drop_index(
        'ix_safety_learn_assignments_archive_id',
        table_name='learn_assignments',
        schema='safety',
    )
