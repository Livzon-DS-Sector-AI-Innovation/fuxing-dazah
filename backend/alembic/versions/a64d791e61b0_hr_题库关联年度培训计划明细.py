"""hr 题库关联年度培训计划明细

Revision ID: a64d791e61b0
Revises: 77ced425d591
Create Date: 2026-12-16 13:58:10.638730
"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'a64d791e61b0'
down_revision: str | None = '77ced425d591'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # 题库上传改成「解析 → 完善基础信息（主题 / SOP号）→ 入库」（12-16 用户）：主题从厂级培训计划
    # 或年度培训计划的培训内容里选，选中的那条计划明细记在这一列；培训时（厂级一级 / 二级选题）
    # 按它带出和这份计划关联的题库。这里只加列，存量题库不回填（仍按主题文字匹配）。
    op.add_column('question_bank', sa.Column(
        'plan_item_id', sa.String(length=36), nullable=True,
        comment='关联的年度计划明细 ID：厂级培训计划（年度计划的厂级那份）或部门年度培训计划的培训内容；'
                '培训时按它带出关联题库，没关联计划的为空',
    ), schema='hr')
    op.create_index('ix_question_bank_plan_item', 'question_bank', ['plan_item_id'], unique=False, schema='hr')


def downgrade() -> None:
    op.drop_index('ix_question_bank_plan_item', table_name='question_bank', schema='hr')
    op.drop_column('question_bank', 'plan_item_id', schema='hr')
