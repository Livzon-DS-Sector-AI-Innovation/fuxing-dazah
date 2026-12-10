"""hr 部门数据权限：增加可管理内容 scopes

Revision ID: 35bd91760501
Revises: a2d53d8a773e
Create Date: 2026-12-09 18:10:01.558116
"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = '35bd91760501'
down_revision: str | None = 'a2d53d8a773e'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # 一条授权 = 某人 + 某部门；scopes 限定这个部门只在哪些内容里生效，空 = 全部内容。
    # 存量授权一律是空，行为不变；这里不回填任何数据
    op.add_column('user_department_access', sa.Column(
        'scopes', sa.JSON(), nullable=True,
        comment='可管理内容（空=全部）；培训人员名单恒生效，其余取值见 grant_scopes',
    ), schema='hr')


def downgrade() -> None:
    op.drop_column('user_department_access', 'scopes', schema='hr')
