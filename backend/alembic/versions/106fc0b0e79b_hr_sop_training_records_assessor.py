"""hr sop_training_records assessor

Revision ID: 106fc0b0e79b
Revises: 1e9e0a17cba7
Create Date: 2026-12-29 17:55:59.688561

SOP 登记表加「考核人」列（2026-12-29）：考核方式=问答时可设置，
默认发起部门一级培训师、登记人可改；问答考核材料：签到表上以普通签到行
出现（无「考核人」标注）、不出现在问答实操记录表。
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '106fc0b0e79b'
down_revision: Union[str, None] = '1e9e0a17cba7'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        'sop_training_records',
        sa.Column(
            'assessor', sa.String(length=64), nullable=True,
            comment='考核人（考核方式=问答时可设置）：默认发起部门一级培训师、登记人可改；'
                    '问答考核材料：签到表上以普通签到行出现（无「考核人」标注）、'
                    '不出现在问答实操记录表（2026-12-29）',
        ),
        schema='hr',
    )


def downgrade() -> None:
    op.drop_column('sop_training_records', 'assessor', schema='hr')
