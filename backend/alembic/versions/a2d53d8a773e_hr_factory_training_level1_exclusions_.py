"""hr 厂级培训：一级名单手动移出、实际考核方式与考核题目

Revision ID: a2d53d8a773e
Revises: aaa6bdfc53f7
Create Date: 2026-12-08 17:37:52.703124
"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'a2d53d8a773e'
down_revision: str | None = 'aaa6bdfc53f7'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # 一级名单按规则合成后，HR 可以把这场培训不需要的人移出；刷新名单按规则重算，移出要留着
    op.add_column('factory_training_batches', sa.Column(
        'level1_exclusions', sa.JSON(), nullable=True,
        comment='手动移出的一级人员 [{employee_number,name,department,roles,reasons}]；刷新名单时保留',
    ), schema='hr')
    # 年度计划明细的考核方式在页面上改不了：这场培训实际怎么考记在批次上（null=跟随年度计划）
    op.add_column('factory_training_batches', sa.Column(
        'assessment_method', sa.String(length=16), nullable=True,
        comment='实际考核方式：问答/笔试（空串=不出考核材料）；null=跟随年度计划明细的考核方式',
    ), schema='hr')
    # 一级材料的考核材料与考核矩阵共用一份题目：存快照，生成材料不用重选
    op.add_column('factory_training_batches', sa.Column(
        'assessment_questions', sa.JSON(), nullable=True,
        comment='考核题目快照 [{type,question,answer,score,source}]：一级材料与考核矩阵共用',
    ), schema='hr')


def downgrade() -> None:
    op.drop_column('factory_training_batches', 'assessment_questions', schema='hr')
    op.drop_column('factory_training_batches', 'assessment_method', schema='hr')
    op.drop_column('factory_training_batches', 'level1_exclusions', schema='hr')
