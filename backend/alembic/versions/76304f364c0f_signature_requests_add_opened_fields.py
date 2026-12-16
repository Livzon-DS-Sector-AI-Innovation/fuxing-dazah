"""signature_requests 补链接打开情况两列（opened_count / last_opened_at）

外部签字服务的状态查询返回签署链接被打开的次数与最近打开时间，随 pending
刷新一并落库，业务模块用于展示「员工是否已点开过」。
autogenerate 产物误将既有表整表重建并夹带其他模块历史漂移，已按惯例剔除，
仅保留本表两列 DDL。
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = '76304f364c0f'
down_revision: str | None = 'f384f95e10e0'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        'signature_requests',
        sa.Column('opened_count', sa.Integer(), nullable=True),
        schema='signature',
    )
    op.add_column(
        'signature_requests',
        sa.Column('last_opened_at', sa.DateTime(timezone=True), nullable=True),
        schema='signature',
    )


def downgrade() -> None:
    op.drop_column('signature_requests', 'last_opened_at', schema='signature')
    op.drop_column('signature_requests', 'opened_count', schema='signature')
