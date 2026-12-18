"""question_bank add sop_record_id

Revision ID: fe08d8c46bd9
Revises: 11e47ab60d9a
Create Date: 2026-12-18 08:42:58.267355
"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'fe08d8c46bd9'
down_revision: str | None = '11e47ab60d9a'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # 题库题挂到 SOP 培训登记表记录（12-18）：挂了记录的题严格绑定该条登记；
    # autogenerate 混入的其他模块 / 历史漂移变更（列类型、FK、drop 列等）已手工清理，不在本迁移内。
    op.add_column(
        'question_bank',
        sa.Column(
            'sop_record_id',
            sa.String(length=36),
            nullable=True,
            comment='关联的 SOP 培训登记表记录 ID（12-18 题库关联登记记录）：挂了记录的题严格绑定该条登记，'
                    '只归它（含其二级表条目）带出；没挂记录的题仍按 file_no 匹配兜底',
        ),
        schema='hr',
    )
    op.create_index('ix_question_bank_sop_record', 'question_bank', ['sop_record_id'], unique=False, schema='hr')


def downgrade() -> None:
    op.drop_index('ix_question_bank_sop_record', table_name='question_bank', schema='hr')
    op.drop_column('question_bank', 'sop_record_id', schema='hr')
