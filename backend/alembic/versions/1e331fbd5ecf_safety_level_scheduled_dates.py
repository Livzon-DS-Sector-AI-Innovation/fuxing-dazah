"""safety level scheduled_dates

Revision ID: 1e331fbd5ecf
Revises: ba8a2a180aea
Create Date: 2026-12-10 17:50:06.736580

M6：级次进度表加「选中的培训日集合」（人员档案表方向的第一步）。
其它模块的既有漂移（energy/equipment/hr/…）不属于本迁移，已按仓库规范手工剔除。
"""
from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

# revision identifiers, used by Alembic.
revision: str = '1e331fbd5ecf'
down_revision: str | None = 'ba8a2a180aea'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column('training_level_progress', sa.Column('scheduled_dates', postgresql.JSONB(astext_type=sa.Text()), nullable=True, comment='选中的培训日集合（升序 ISO 日期字符串数组；M6 培训时间预选，培训师可改）'), schema='safety')


def downgrade() -> None:
    op.drop_column('training_level_progress', 'scheduled_dates', schema='safety')
