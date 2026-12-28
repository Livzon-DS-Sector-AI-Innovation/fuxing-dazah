"""hr qa_assessment_scores total_score integer to float

Revision ID: 2adb9f916db0
Revises: 30882a9597f2
Create Date: 2026-12-24 17:33:00.428657
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '2adb9f916db0'
down_revision: Union[str, None] = '30882a9597f2'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # 满分固定 100、每题分值可为 x.5（12-24）：考核矩阵的个人总分也可能带 .5，
    # 整数列会被 PostgreSQL 四舍五入，总分与纸面成绩对不上，改成浮点
    op.alter_column(
        'qa_assessment_scores',
        'total_score',
        existing_type=sa.INTEGER(),
        type_=sa.Float(),
        comment='总分（满分固定 100、每题可 x.5，总分可为小数）',
        existing_nullable=False,
        existing_server_default=sa.text('100'),
        schema='hr',
    )


def downgrade() -> None:
    op.alter_column(
        'qa_assessment_scores',
        'total_score',
        existing_type=sa.Float(),
        type_=sa.INTEGER(),
        comment=None,
        existing_comment='总分（满分固定 100、每题可 x.5，总分可为小数）',
        existing_nullable=False,
        existing_server_default=sa.text('100'),
        schema='hr',
    )
