"""hr 转正评估：部门经理评估意见（飞书审批「部门经理审批」节点的并行补充卡片）

Revision ID: e3f7a1c95b28
Revises: f66b24356bf8
Create Date: 2026-12-03 17:20:00.000000
"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'e3f7a1c95b28'
down_revision: str | None = 'f66b24356bf8'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # 延长建议卡片升级为「评估意见」卡片：结论（同意转正/建议延长）+ 意见正文 + 提交人。
    # 延长相关的 extend_* 列沿用（是否建议延长、建议延长至、提交时间、评估人）。
    op.add_column('probation_reviews', sa.Column(
        'manager_conclusion', sa.String(length=16), nullable=True,
        comment='部门经理评估结论（补充卡片）: agree同意转正/extend建议延长',
    ), schema='hr')
    op.add_column('probation_reviews', sa.Column(
        'manager_opinion', sa.Text(), nullable=True,
        comment='部门经理评估意见（补充卡片，归入员工档案）',
    ), schema='hr')
    op.add_column('probation_reviews', sa.Column(
        'manager_open_id', sa.String(length=64), nullable=True,
        comment='评估意见提交人 open_id（卡片回调携带）',
    ), schema='hr')


def downgrade() -> None:
    for col in ('manager_conclusion', 'manager_opinion', 'manager_open_id'):
        op.drop_column('probation_reviews', col, schema='hr')
