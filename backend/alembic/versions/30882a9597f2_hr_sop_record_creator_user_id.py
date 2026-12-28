"""hr sop record creator user id

Revision ID: 30882a9597f2
Revises: d5c7317c16be
Create Date: 2026-12-24 17:15:50.236646

SOP 培训登记表加创建人账号列：编辑/删除/转培训/转训通知仅创建人 + 全量数据权限可操作
（2026-12-24）。created_by 存的是姓名串、同名多账号区分不了，权限判定改认这一列；
存量行没有值，运行时按姓名兜底比对，不做数据回填。
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision: str = '30882a9597f2'
down_revision: Union[str, None] = 'd5c7317c16be'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        'sop_training_records',
        sa.Column('creator_user_id', sa.Uuid(), nullable=True, comment='创建人账号 ID（identity.users.id）'),
        schema='hr',
    )


def downgrade() -> None:
    op.drop_column('sop_training_records', 'creator_user_id', schema='hr')
