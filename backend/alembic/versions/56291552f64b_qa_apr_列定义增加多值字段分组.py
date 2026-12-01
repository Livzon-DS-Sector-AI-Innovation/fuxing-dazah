"""qa_apr_列定义增加多值字段分组

Revision ID: 56291552f64b
Revises: 9c805f963a0d
Create Date: 2026-12-01 15:27:36.509295
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision: str = '56291552f64b'
down_revision: Union[str, None] = '9c805f963a0d'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        'apr_items',
        sa.Column(
            'series_group_id',
            sa.Uuid(),
            nullable=True,
            comment='多值字段分组 id（同组各取值共用）；空表示单值列',
        ),
        schema='qa',
    )
    op.add_column(
        'apr_items',
        sa.Column(
            'series_label',
            sa.String(length=32),
            nullable=True,
            comment='多值字段的取值名，如 最低/最高/第1次；空表示单值列',
        ),
        schema='qa',
    )
    # autogenerate 不会检测 CheckConstraint，这里显式补上。
    op.create_check_constraint(
        'ck_qa_apr_items_series_pair',
        'apr_items',
        '(series_group_id IS NULL AND series_label IS NULL) OR '
        '(series_group_id IS NOT NULL AND series_label IS NOT NULL)',
        schema='qa',
    )
    op.create_index(
        'ix_qa_apr_items_series_group',
        'apr_items',
        ['series_group_id', 'sort_order'],
        unique=False,
        schema='qa',
    )
    op.create_index(
        'uq_qa_apr_items_series_label',
        'apr_items',
        ['section_id', 'series_group_id', 'series_label'],
        unique=True,
        schema='qa',
        postgresql_where=sa.text(
            'is_deleted = false AND series_group_id IS NOT NULL'
        ),
    )


def downgrade() -> None:
    op.drop_index(
        'uq_qa_apr_items_series_label',
        table_name='apr_items',
        schema='qa',
    )
    op.drop_index(
        'ix_qa_apr_items_series_group',
        table_name='apr_items',
        schema='qa',
    )
    op.drop_constraint(
        'ck_qa_apr_items_series_pair',
        'apr_items',
        type_='check',
        schema='qa',
    )
    op.drop_column('apr_items', 'series_label', schema='qa')
    op.drop_column('apr_items', 'series_group_id', schema='qa')
