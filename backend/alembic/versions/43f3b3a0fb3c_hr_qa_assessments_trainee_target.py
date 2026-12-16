"""hr 厂级培训：考核场次记下培训对象全文

Revision ID: 43f3b3a0fb3c
Revises: 8506df74c163
Create Date: 2026-12-08 11:47:23.641304
"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = '43f3b3a0fb3c'
down_revision: str | None = '8506df74c163'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # 厂级一级培训在通知页建考核场次时，把「发起部门、勾选部门全体员工，及其余部门带出的角色」
    # 这句培训对象记在场次上：之后导出问答记录表 / 效果评估表（通知页考核矩阵、考核历史）照这句写，
    # 与培训通知、签到表一致。没存过的场次照旧按部门口径写。
    op.add_column('qa_assessments', sa.Column(
        'trainee_target', sa.String(length=512), nullable=True,
        comment='培训对象全文（空则按部门口径写）',
    ), schema='hr')


def downgrade() -> None:
    op.drop_column('qa_assessments', 'trainee_target', schema='hr')
