"""safety learn rectify open unique index and float seconds

L2 整改（进 L3 窗口）：同人同课「未完成唯一」部分唯一索引（并发双击兜底）；
计秒三列改浮点（每拍不取整，看了 600.6 秒记 600.6 秒，展示层再取整）；
小节进度加每页累计秒数（doc_page_seconds_map，每页 180 秒上限的基数
放到进度行——来回翻页、关掉重开都不再多记）。

Revision ID: c58880a39436
Revises: 7bff227bada1
Create Date: 2026-12-15 10:47:58.876280
"""
from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy import text

from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'c58880a39436'
down_revision: str | None = '7bff227bada1'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_OPEN_UNIQUE_WHERE = "is_deleted = false AND status IN ('not_started', 'in_progress')"


def upgrade() -> None:
    op.create_index(
        'uq_safety_learn_assignments_open',
        'learn_assignments',
        ['employee_no', 'course_id'],
        unique=True,
        schema='safety',
        postgresql_where=text(_OPEN_UNIQUE_WHERE),
    )
    op.add_column(
        'learn_lesson_progress',
        sa.Column(
            'doc_page_seconds_map',
            sa.JSON(),
            nullable=True,
            comment='每页已累计秒数 {页码: 秒}（每页 180 秒上限的基数；按小节版本累计，翻页/重开不清零）',
        ),
        schema='safety',
    )
    op.alter_column(
        'learn_lesson_progress',
        'studied_seconds',
        existing_type=sa.Integer(),
        type_=sa.Float(),
        existing_nullable=False,
        existing_server_default='0',
        schema='safety',
    )
    op.alter_column(
        'learn_sessions',
        'recorded_seconds',
        existing_type=sa.Integer(),
        type_=sa.Float(),
        existing_nullable=False,
        existing_server_default='0',
        schema='safety',
    )
    op.alter_column(
        'learn_study_records',
        'recorded_seconds',
        existing_type=sa.Integer(),
        type_=sa.Float(),
        existing_nullable=False,
        existing_server_default='0',
        schema='safety',
    )


def downgrade() -> None:
    op.alter_column(
        'learn_study_records',
        'recorded_seconds',
        existing_type=sa.Float(),
        type_=sa.Integer(),
        existing_nullable=False,
        existing_server_default='0',
        postgresql_using='recorded_seconds::integer',
        schema='safety',
    )
    op.alter_column(
        'learn_sessions',
        'recorded_seconds',
        existing_type=sa.Float(),
        type_=sa.Integer(),
        existing_nullable=False,
        existing_server_default='0',
        postgresql_using='recorded_seconds::integer',
        schema='safety',
    )
    op.alter_column(
        'learn_lesson_progress',
        'studied_seconds',
        existing_type=sa.Float(),
        type_=sa.Integer(),
        existing_nullable=False,
        existing_server_default='0',
        postgresql_using='studied_seconds::integer',
        schema='safety',
    )
    op.drop_column('learn_lesson_progress', 'doc_page_seconds_map', schema='safety')
    op.drop_index(
        'uq_safety_learn_assignments_open',
        table_name='learn_assignments',
        schema='safety',
    )
