"""hr 二级转训记录：增加考核题目 assessment_questions

Revision ID: e9c4b7a2d6f1
Revises: 35bd91760501
Create Date: 2026-12-10 11:20:00.000000
"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'e9c4b7a2d6f1'
down_revision: str | None = '35bd91760501'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # 二级转训也按考核方式出考核材料（问答→问答实操记录表，笔试→试卷），题目按部门存；
    # 存量记录一律 null = 用批次（一级）那套题，行为不变；这里不回填任何数据
    op.add_column('factory_training_dept_records', sa.Column(
        'assessment_questions', sa.JSON(), nullable=True,
        comment='这个部门自己选的考核题目快照 [{type,question,options,answer,score,source}]；null=用批次（一级）那套',
    ), schema='hr')


def downgrade() -> None:
    op.drop_column('factory_training_dept_records', 'assessment_questions', schema='hr')
