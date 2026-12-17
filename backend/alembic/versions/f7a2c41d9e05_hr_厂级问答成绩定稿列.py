"""hr 厂级问答成绩定稿列

Revision ID: f7a2c41d9e05
Revises: 86e2b1e72059
Create Date: 2026-12-15
"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'f7a2c41d9e05'
down_revision: str | None = '86e2b1e72059'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # 厂级培训问答记录表的成绩改为「定稿存住」（12-15 用户：写台账要带出与纸面一致
    # 的成绩）：一级存批次上、二级存部门场次上，首次生成后沿用同一份。
    # 这里只加列，不回填任何数据。
    op.add_column('factory_training_batches', sa.Column(
        'level1_score_rows', sa.JSON(), nullable=True,
        comment='一级问答记录表的定稿成绩 {sig:{questions,names}, rows:[{name,total_score,…}]}',
    ), schema='hr')
    op.add_column('factory_training_dept_records', sa.Column(
        'score_rows', sa.JSON(), nullable=True,
        comment='该场问答记录表的定稿成绩 {sig:{questions,names}, rows:[{name,total_score,…}]}',
    ), schema='hr')


def downgrade() -> None:
    op.drop_column('factory_training_dept_records', 'score_rows', schema='hr')
    op.drop_column('factory_training_batches', 'level1_score_rows', schema='hr')
