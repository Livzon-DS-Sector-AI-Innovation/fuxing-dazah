"""hr sop_training_entries method per-session optional

Revision ID: 1e9e0a17cba7
Revises: 478c110f9c68
Create Date: 2026-12-29 15:11:53.721242
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '1e9e0a17cba7'
down_revision: Union[str, None] = '478c110f9c68'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # 二级培训方式按场次自选（2026-12-29）：空 = 跟随登记记录（一级），
    # 生成材料/写台账/导出取「条目值优先，空回落一级」的生效值
    op.add_column(
        'sop_training_entries',
        sa.Column(
            'method',
            sa.String(length=4),
            nullable=True,
            comment='培训方式：R（按完成时间）/ T（按课时）；空=跟随登记记录（一级）'
                    '（2026-12-29 二级培训管理员可按场次自选）',
        ),
        schema='hr',
    )


def downgrade() -> None:
    op.drop_column('sop_training_entries', 'method', schema='hr')
