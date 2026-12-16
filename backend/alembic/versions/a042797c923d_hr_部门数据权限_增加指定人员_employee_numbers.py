"""hr 部门数据权限：增加指定人员 employee_numbers

Revision ID: a042797c923d
Revises: f7a2c41d9e05
Create Date: 2026-12-15 17:38:33.667167
"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'a042797c923d'
down_revision: str | None = 'f7a2c41d9e05'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # 一条授权在品种限定之外还可以「指定人员」：这些人在本授权下恒可见，不受品种限定、
    # 也不受部门限制（兼任在别处体现的人）。存工号，空 = 没有指定人员。
    # 存量授权一律是空，行为不变；这里不回填任何数据
    op.add_column('user_department_access', sa.Column(
        'employee_numbers', sa.JSON(), nullable=True,
        comment='指定人员（工号，空=无）；这些人恒可见，不受品种限定与部门限制',
    ), schema='hr')


def downgrade() -> None:
    op.drop_column('user_department_access', 'employee_numbers', schema='hr')
