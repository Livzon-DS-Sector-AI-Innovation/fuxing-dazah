"""厂级培训批次关联年度计划明细：plan_item_id（一条明细=一场培训，执行入口从明细发起）

Revision ID: e6a1b3c8d2f4
Revises: c5d8f2a6b9e1
Create Date: 2026-12-02 15:00:00.000000
"""
import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'e6a1b3c8d2f4'
down_revision: str | None = 'c5d8f2a6b9e1'
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.add_column(
        'factory_training_batches',
        sa.Column('plan_item_id', sa.String(length=36), nullable=True,
                  comment='关联的年度计划明细 ID（厂级计划里每条明细=一场培训，执行入口从明细发起）'),
        schema='hr',
    )
    op.create_index('ix_factory_batch_plan_item', 'factory_training_batches', ['plan_item_id'], schema='hr')


def downgrade() -> None:
    op.drop_index('ix_factory_batch_plan_item', table_name='factory_training_batches', schema='hr')
    op.drop_column('factory_training_batches', 'plan_item_id', schema='hr')
