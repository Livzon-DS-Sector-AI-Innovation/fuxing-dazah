"""hr 问答成绩定稿：SOP 登记记录/二级表条目列 + 通知页定稿表

Revision ID: 3dab4207a058
Revises: 838de7b61d41
Create Date: 2026-12-15 18:10:16.679165
"""
from collections.abc import Sequence
from typing import Any

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = '3dab4207a058'
down_revision: str | None = '838de7b61d41'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_SCORE_ROWS_COMMENT = (
    '问答记录表的定稿成绩 {sig:{questions,names}, rows:[{name,total_score,…}]}：'
    '首次生成后存住，重导/写台账同一份'
)


def _base_columns() -> list[sa.Column[Any]]:
    """与 BaseModel 对齐的公共列（created_by/updated_by 逻辑关联 identity.users，不建外键）。"""
    return [
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('created_by', sa.Uuid(), nullable=True),
        sa.Column('updated_by', sa.Uuid(), nullable=True),
        sa.Column('is_deleted', sa.Boolean(), server_default='false', nullable=False),
    ]


def upgrade() -> None:
    # 问答记录表成绩「定稿存住」从厂级培训铺到 SOP 培训与培训通知页（12-15 用户：与厂级同口径）。
    # SOP：总表全套材料按登记记录出一份记录表、二级表按条目出，定稿各存各的 JSON 列；
    # 培训通知页直接导出没有可挂的记录，按内容指纹存 qa_score_blocks 表。
    # 这里只加列、建表，不回填任何数据。
    op.add_column('sop_training_records', sa.Column(
        'score_rows', sa.JSON(), nullable=True, comment=_SCORE_ROWS_COMMENT,
    ), schema='hr')
    op.add_column('sop_training_entries', sa.Column(
        'score_rows', sa.JSON(), nullable=True, comment=_SCORE_ROWS_COMMENT,
    ), schema='hr')
    op.create_table(
        'qa_score_blocks',
        sa.Column(
            'block_key', sa.String(length=64), nullable=False,
            comment='内容指纹：题目内容+分值、去重名单、培训日期的 SHA-256（qa_auto_scores.score_block_key）',
        ),
        sa.Column(
            'score_rows', sa.JSON(), nullable=False,
            comment='定稿成绩 {sig:{questions,names}, rows:[{name,total_score,result_text,assessed_date}]}',
        ),
        sa.Column('training_content', sa.String(length=256), nullable=True, comment='培训内容（留档用，不参与指纹）'),
        sa.Column('training_department', sa.String(length=128), nullable=True, comment='受训部门（留档用，不参与指纹）'),
        *_base_columns(),
        sa.PrimaryKeyConstraint('id'),
        schema='hr',
    )
    # 部分唯一索引（is_deleted=false）：软删行不占位，不会重复添加→删除→再添加误伤
    op.create_index(
        'uq_qa_score_blocks_key', 'qa_score_blocks', ['block_key'],
        unique=True, postgresql_where=sa.text('is_deleted = false'), schema='hr',
    )


def downgrade() -> None:
    op.drop_index('uq_qa_score_blocks_key', table_name='qa_score_blocks', schema='hr')
    op.drop_table('qa_score_blocks', schema='hr')
    op.drop_column('sop_training_entries', 'score_rows', schema='hr')
    op.drop_column('sop_training_records', 'score_rows', schema='hr')
