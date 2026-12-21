"""hr SOP 二级表条目：手动单独选人快照列

二级转训的场次人员原来只有两条路：按分类标签拉人，或留空 = 该部门全量人员。
2026-12-18 用户口径：增加「单独点选人员」形式，与标签并列取并集（标签也空时才是全量）。
选人结果与标签一样在保存场次时快照进条目（manual_personnel），回显与材料生成都读它。

只含 DDL，不写数据。

Revision ID: 95f3c7d4a1b2
Revises: d3a1f8b6c2e9
Create Date: 2026-12-18 18:10:00.000000
"""

from typing import Any

import sqlalchemy as sa

from alembic import op

revision: str = "95f3c7d4a1b2"
down_revision: str | None = "d3a1f8b6c2e9"
branch_labels: Any = None
depends_on: Any = None


def upgrade() -> None:
    op.add_column(
        "sop_training_entries",
        sa.Column(
            "manual_personnel",
            sa.JSON(),
            nullable=True,
            comment="该场单独点选的人员快照 [{employee_number,name}]（与分类标签并列取并集；空=没手动选人）",
        ),
        schema="hr",
    )


def downgrade() -> None:
    op.drop_column("sop_training_entries", "manual_personnel", schema="hr")
