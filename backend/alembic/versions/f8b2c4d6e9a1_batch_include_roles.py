"""厂级培训批次：一级名单带出的角色分类可勾选（level1_include_roles）

null = 默认全部三类（部门负责人/安全员/一级培训师），存量批次行为不变。

Revision ID: f8b2c4d6e9a1
Revises: e6a1b3c8d2f4
Create Date: 2026-12-02 16:30:00.000000
"""
import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'f8b2c4d6e9a1'
down_revision: str | None = 'e6a1b3c8d2f4'
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.add_column(
        'factory_training_batches',
        sa.Column('level1_include_roles', sa.JSON(), nullable=True,
                  comment='一级名单带出的角色分类（部门负责人/安全员/一级培训师；null=默认全部三类）'),
        schema='hr',
    )


def downgrade() -> None:
    op.drop_column('factory_training_batches', 'level1_include_roles', schema='hr')
