"""safety learn media cleanup mark

Revision ID: b765093657e6
Revises: ae4e1dd100ed
Create Date: 2026-12-14 15:09:22.183689

L1 整改（验收 P1-2）：软删媒体的残留对象清理加进度标记——只扫
``objects_cleaned_at`` 为空的记录，全部存储键删除成功就打标记，
不再被「每轮最旧的 20 条」永久占住名额。单独一个迁移，与 L2 的
迁移分开，方便整改单独提交。
"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'b765093657e6'
down_revision: str | None = 'ae4e1dd100ed'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        'learn_media',
        sa.Column(
            'objects_cleaned_at',
            sa.DateTime(timezone=True),
            nullable=True,
            comment='软删后存储对象已清理的时间（清理轮的进度标记；为空=待清理）',
        ),
        schema='safety',
    )


def downgrade() -> None:
    op.drop_column('learn_media', 'objects_cleaned_at', schema='safety')
