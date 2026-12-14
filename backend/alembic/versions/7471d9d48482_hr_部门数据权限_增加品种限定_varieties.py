"""hr 部门数据权限：增加品种限定 varieties

Revision ID: 7471d9d48482
Revises: b175be3180ce
Create Date: 2026-12-11
"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = '7471d9d48482'
down_revision: str | None = 'b175be3180ce'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # 一条授权 = 某人 + 某部门；varieties 再限定这个部门里能看到哪些品种关联的人员，空 = 不限定。
    # 存量授权一律是空，行为不变；这里不回填任何数据
    op.add_column('user_department_access', sa.Column(
        'varieties', sa.JSON(), nullable=True,
        comment='品种限定（空=不限定）；匹配=名单品种∪兼任品种，没填品种的人恒可见',
    ), schema='hr')


def downgrade() -> None:
    op.drop_column('user_department_access', 'varieties', schema='hr')
