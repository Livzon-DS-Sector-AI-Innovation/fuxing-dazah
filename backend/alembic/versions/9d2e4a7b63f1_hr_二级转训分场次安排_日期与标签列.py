"""hr 二级转训分场次安排：日期与标签列

Revision ID: 9d2e4a7b63f1
Revises: eb49730c5744
Create Date: 2026-12-14
"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = '9d2e4a7b63f1'
down_revision: str | None = 'eb49730c5744'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # 分场次安排弹窗按「日期 + 分类标签」行式保存各场次：记录上存当时的标签
    # （回显用），人员按保存时快照写进 trainees，名单后续变化不影响已保存场次。
    # 这里只加列，不回填任何数据。
    op.add_column('factory_training_dept_records', sa.Column(
        'classification_tags', sa.JSON(), nullable=True,
        comment='该场按分类拉人时选的标签（保存时快照；空=未按标签/手动名单）',
    ), schema='hr')

    # SOP 二级表条目补独立转训日期（此前只有自由文本 complete_time，材料落日期用当天）
    op.add_column('sop_training_entries', sa.Column(
        'training_date', sa.Date(), nullable=True,
        comment='转训日期（分场次安排里按场填；空=材料按当天落）',
    ), schema='hr')


def downgrade() -> None:
    op.drop_column('sop_training_entries', 'training_date', schema='hr')
    op.drop_column('factory_training_dept_records', 'classification_tags', schema='hr')
