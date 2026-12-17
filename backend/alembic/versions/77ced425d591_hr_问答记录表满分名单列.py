"""hr 问答记录表满分名单列

Revision ID: 77ced425d591
Revises: 3dab4207a058
Create Date: 2026-12-16 09:42:34.133632
"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = '77ced425d591'
down_revision: str | None = '3dab4207a058'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_COMMENT = (
    '满分设置选中的人员姓名 []（12-16 用户）：问答记录表上恒为满分、算进优秀人数、不参与随机；'
    '改动后下一次出记录表/写台账重新定稿'
)


def upgrade() -> None:
    # 「满分设置」（12-16 用户）：生成材料的弹窗里选中的人问答记录表恒满分。名单存在各自
    # 出记录表的载体上——厂级一级存批次、二级存部门场次，SOP 总表存登记记录、二级表存条目；
    # 导出记录表与写台账读同一份设置。这里只加列，不回填任何数据。
    op.add_column('factory_training_batches', sa.Column(
        'level1_full_score_names', sa.JSON(), nullable=True, comment=_COMMENT,
    ), schema='hr')
    op.add_column('factory_training_dept_records', sa.Column(
        'full_score_names', sa.JSON(), nullable=True, comment=_COMMENT,
    ), schema='hr')
    op.add_column('sop_training_records', sa.Column(
        'full_score_names', sa.JSON(), nullable=True, comment=_COMMENT,
    ), schema='hr')
    op.add_column('sop_training_entries', sa.Column(
        'full_score_names', sa.JSON(), nullable=True, comment=_COMMENT,
    ), schema='hr')


def downgrade() -> None:
    op.drop_column('sop_training_entries', 'full_score_names', schema='hr')
    op.drop_column('sop_training_records', 'full_score_names', schema='hr')
    op.drop_column('factory_training_dept_records', 'full_score_names', schema='hr')
    op.drop_column('factory_training_batches', 'level1_full_score_names', schema='hr')
