"""qa_apr_列定义增加警戒与行动限

关键工艺参数的数值列可选填警戒/行动上下限：趋势图画线时配置值优先，
没配回退统计警告限/行动限。只对 cpp × number 生效，其余类别服务端落库为空。

Revision ID: 45c20caa9884
Revises: 98c9dba93891
Create Date: 2026-12-02 15:56:21.633923
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '45c20caa9884'
down_revision: Union[str, None] = '98c9dba93891'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        'apr_items',
        sa.Column(
            'warn_min',
            sa.Float(),
            nullable=True,
            comment='警戒下限（仅 cpp 数值列）；空=趋势图回退统计警告限',
        ),
        schema='qa',
    )
    op.add_column(
        'apr_items',
        sa.Column(
            'warn_max',
            sa.Float(),
            nullable=True,
            comment='警戒上限（仅 cpp 数值列）；空=趋势图回退统计警告限',
        ),
        schema='qa',
    )
    op.add_column(
        'apr_items',
        sa.Column(
            'action_min',
            sa.Float(),
            nullable=True,
            comment='行动下限（仅 cpp 数值列）；空=趋势图回退统计行动限',
        ),
        schema='qa',
    )
    op.add_column(
        'apr_items',
        sa.Column(
            'action_max',
            sa.Float(),
            nullable=True,
            comment='行动上限（仅 cpp 数值列）；空=趋势图回退统计行动限',
        ),
        schema='qa',
    )
    # autogenerate 不会检测 CheckConstraint，这里显式补上。
    op.create_check_constraint(
        'ck_qa_apr_items_warn_range',
        'apr_items',
        'warn_min IS NULL OR warn_max IS NULL OR warn_min <= warn_max',
        schema='qa',
    )
    op.create_check_constraint(
        'ck_qa_apr_items_action_range',
        'apr_items',
        'action_min IS NULL OR action_max IS NULL OR action_min <= action_max',
        schema='qa',
    )


def downgrade() -> None:
    op.drop_constraint(
        'ck_qa_apr_items_action_range',
        'apr_items',
        type_='check',
        schema='qa',
    )
    op.drop_constraint(
        'ck_qa_apr_items_warn_range',
        'apr_items',
        type_='check',
        schema='qa',
    )
    op.drop_column('apr_items', 'action_max', schema='qa')
    op.drop_column('apr_items', 'action_min', schema='qa')
    op.drop_column('apr_items', 'warn_max', schema='qa')
    op.drop_column('apr_items', 'warn_min', schema='qa')
