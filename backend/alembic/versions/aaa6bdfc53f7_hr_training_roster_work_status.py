"""hr 培训人员名单：增加「员工状态」（在岗/产假/病假/事假）

Revision ID: aaa6bdfc53f7
Revises: 43f3b3a0fb3c
Create Date: 2026-12-08 15:26:15.779509
"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'aaa6bdfc53f7'
down_revision: str | None = '43f3b3a0fb3c'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # 员工状态由培训管理在名单上维护，员工档案没有来源；存量名单行一律按「在岗」补齐
    op.add_column('training_roster_profiles', sa.Column(
        'work_status', sa.String(length=16), nullable=False,
        server_default='在岗', comment='员工状态: 在岗, 产假, 病假, 事假',
    ), schema='hr')


def downgrade() -> None:
    op.drop_column('training_roster_profiles', 'work_status', schema='hr')
