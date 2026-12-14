"""hr 二级转训与SOP二级表 增加场次

Revision ID: eb49730c5744
Revises: c7a781909a21
Create Date: 2026-12-14
"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'eb49730c5744'
down_revision: str | None = 'c7a781909a21'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # 厂级二级转训支持同部门多场（分批次转训）：放开「批次+部门」唯一约束，
    # 每场一条记录、session_name 区分。唯一性改由 service 层保证（同部门至多一条
    # 空场次名 + 具名场次不重名）——软删行会占住唯一约束，重复添加→删除→再添加
    # 会被误伤（backend/AGENTS.md 代码设计注意），所以不在库上重建约束。
    # 存量行 session_name 为空 = 默认/唯一场次，行为不变；这里不回填任何数据。
    op.drop_constraint(
        'uq_factory_rec_batch_dept', 'factory_training_dept_records', schema='hr', type_='unique'
    )
    op.add_column('factory_training_dept_records', sa.Column(
        'session_name', sa.String(64), nullable=True,
        comment='场次名称（同部门多场时的标识，如「第一批」；空=默认/唯一场次）',
    ), schema='hr')

    # SOP 二级表同样支持同部门同登记多场：表本来就没有部门唯一约束，只加场次列
    op.add_column('sop_training_entries', sa.Column(
        'session_name', sa.String(64), nullable=True,
        comment='场次名称（同部门多场时的标识，如「第一批」；空=默认/唯一条目）',
    ), schema='hr')


def downgrade() -> None:
    op.drop_column('sop_training_entries', 'session_name', schema='hr')
    op.drop_column('factory_training_dept_records', 'session_name', schema='hr')
    # 回滚要求同批次同部门只有一条记录：多场数据存在时此约束建不回去（先清数据再降级）
    op.create_unique_constraint(
        'uq_factory_rec_batch_dept', 'factory_training_dept_records',
        ['batch_id', 'department'], schema='hr',
    )
