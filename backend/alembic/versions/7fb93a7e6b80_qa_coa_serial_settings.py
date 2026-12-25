"""qa coa serial settings

COA 流水号改全产品共用：人工设置的「当前流水号」落在这张单行表上，只对设置的那一天生效。
流水号本身没有计数表，发号仍按「今天已用到的最大序号 + 1」现算。

Revision ID: 7fb93a7e6b80
Revises: 1ef94ff75838
Create Date: 2026-12-25 13:59:55.112377
"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = '7fb93a7e6b80'
down_revision: str | None = '1ef94ff75838'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table('coa_serial_settings',
    sa.Column('base_day', sa.String(length=6), nullable=False, comment='这次设置针对哪一天（yymmdd）'),
    sa.Column('base_serial', sa.String(length=32), nullable=False, comment='人工设定的「当前已用到的流水号」，下一份出具 +1'),
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('created_by', sa.Uuid(), nullable=True),
    sa.Column('updated_by', sa.Uuid(), nullable=True),
    sa.Column('is_deleted', sa.Boolean(), server_default='false', nullable=False),
    sa.ForeignKeyConstraint(['created_by'], ['identity.users.id'], ),
    sa.ForeignKeyConstraint(['updated_by'], ['identity.users.id'], ),
    sa.PrimaryKeyConstraint('id'),
    schema='qa'
    )


def downgrade() -> None:
    op.drop_table('coa_serial_settings', schema='qa')
