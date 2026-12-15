"""sop entry and factory batch ledger written at

SOP 二级表与厂级一级批次补「最近一次写入培训台账时间」标记列，
配合二级表「写台账」与批次「一级写台账」按钮展示写入状态。

Revision ID: c7a781909a21
Revises: 7471d9d48482
Create Date: 2026-12-14 10:53:38.135595
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision: str = 'c7a781909a21'
down_revision: Union[str, None] = '7471d9d48482'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        'sop_training_entries',
        sa.Column('ledgers_written_at', sa.DateTime(timezone=True), nullable=True,
                  comment='最近一次写入培训台账时间'),
        schema='hr',
    )
    op.add_column(
        'factory_training_batches',
        sa.Column('level1_ledgers_written_at', sa.DateTime(timezone=True), nullable=True,
                  comment='最近一次按一级名单写入培训台账时间'),
        schema='hr',
    )


def downgrade() -> None:
    op.drop_column('factory_training_batches', 'level1_ledgers_written_at', schema='hr')
    op.drop_column('sop_training_entries', 'ledgers_written_at', schema='hr')
