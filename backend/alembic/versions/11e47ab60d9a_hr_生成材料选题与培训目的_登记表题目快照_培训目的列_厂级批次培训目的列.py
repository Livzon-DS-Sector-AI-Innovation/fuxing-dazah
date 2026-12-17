"""hr 生成材料选题与培训目的：登记表题目快照+培训目的列、厂级批次培训目的列

Revision ID: 11e47ab60d9a
Revises: 58501a27df10
Create Date: 2026-12-17 15:39:28.492288
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '11e47ab60d9a'
down_revision: Union[str, None] = '58501a27df10'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # 登记表：生成材料选题赋分的题目快照（null=按文件编号从题库自动带出）+ 培训目的（二级复用）
    op.add_column(
        "sop_training_records",
        sa.Column("assessment_questions", sa.JSON(), nullable=True, comment="登记自己选的考核题目快照"),
        schema="hr",
    )
    op.add_column(
        "sop_training_records",
        sa.Column("training_purpose", sa.Text(), nullable=True, comment="培训目的（一级输入，二级复用）"),
        schema="hr",
    )
    # 厂级批次：培训目的（一级输入，各部门二级复用）
    op.add_column(
        "factory_training_batches",
        sa.Column("training_purpose", sa.Text(), nullable=True, comment="培训目的（一级输入，二级复用）"),
        schema="hr",
    )


def downgrade() -> None:
    op.drop_column("sop_training_records", "assessment_questions", schema="hr")
    op.drop_column("sop_training_records", "training_purpose", schema="hr")
    op.drop_column("factory_training_batches", "training_purpose", schema="hr")
