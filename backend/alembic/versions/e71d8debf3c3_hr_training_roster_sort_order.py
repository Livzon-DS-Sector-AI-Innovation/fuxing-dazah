"""hr training roster sort_order

培训人员名单加「部门内手动顺序」列（名单页「调整顺序」抽屉整部门快照写入）：
排序键插在部门顺序之后、职位自动序之前，NULL 排部门末尾；没调过的部门整列 NULL、
维持自动序。纯加列、不写数据。

Revision ID: e71d8debf3c3
Revises: 2adb9f916db0
Create Date: 2026-12-25 08:52:34.527595
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision: str = 'e71d8debf3c3'
down_revision: Union[str, None] = '2adb9f916db0'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        'training_roster_profiles',
        sa.Column('sort_order', sa.Integer(), nullable=True, comment='部门内手动顺序'),
        schema='hr',
    )


def downgrade() -> None:
    op.drop_column('training_roster_profiles', 'sort_order', schema='hr')
