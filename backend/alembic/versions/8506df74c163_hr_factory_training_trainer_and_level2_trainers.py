"""hr 厂级培训：批次记授课人、二级转训记录记多位培训师

Revision ID: 8506df74c163
Revises: ad6695052982
Create Date: 2026-12-08 10:53:49.201985
"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = '8506df74c163'
down_revision: str | None = 'ad6695052982'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # 授课人不是学员：批次记下这场培训的培训师，合成名单时从一级、二级名单里剔除。
    op.add_column('factory_training_batches', sa.Column(
        'trainer_text', sa.String(length=256), nullable=True,
        comment='培训师（授课人）：年度计划明细带出，发起执行时可改；不进任何级别名单',
    ), schema='hr')
    # 二级培训师可能多人：该部门参加一级培训的角色人自动带入，登记时可改。
    op.add_column('factory_training_dept_records', sa.Column(
        'trainers', sa.JSON(), nullable=True,
        comment='二级培训师 [{employee_number,name,role}]：该部门参加一级的角色人自动带入，登记时可改',
    ), schema='hr')


def downgrade() -> None:
    op.drop_column('factory_training_dept_records', 'trainers', schema='hr')
    op.drop_column('factory_training_batches', 'trainer_text', schema='hr')
