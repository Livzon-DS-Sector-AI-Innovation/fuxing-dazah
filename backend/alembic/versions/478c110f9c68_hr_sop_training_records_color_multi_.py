"""hr sop_training_records color multi-select widen

Revision ID: 478c110f9c68
Revises: b1d54bc44bfb
Create Date: 2026-12-29 15:11:50.754094
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '478c110f9c68'
down_revision: Union[str, None] = 'b1d54bc44bfb'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # 变更类型支持多选（2026-12-29）：「；」连接存储，最长「新增；撤销；修改」恰好 8 字，
    # 原 varchar(8) 顶满没有余量，放宽到 32
    op.alter_column(
        'sop_training_records',
        'color',
        existing_type=sa.String(length=8),
        type_=sa.String(length=32),
        comment='变更类型：新增/撤销/修改，多选按「；」连接（2026-12-29）',
        existing_nullable=False,
        schema='hr',
    )


def downgrade() -> None:
    op.alter_column(
        'sop_training_records',
        'color',
        existing_type=sa.String(length=32),
        type_=sa.String(length=8),
        comment=None,
        existing_comment='变更类型：新增/撤销/修改，多选按「；」连接（2026-12-29）',
        existing_nullable=False,
        schema='hr',
    )
