"""hr 厂级二级转训记录：手动单独选人快照列

厂级培训「登记二级转训」的场次人员原来只有两条路：按分类标签拉人，或留空 = 该部门全量人员。
2026-12-22 用户口径：与 SOP 二级表一致，增加「单独点选人员」形式，与标签并列取并集
（标签也空时才是全量）。选人结果与标签一样在保存场次时快照进记录（manual_personnel），
回显与材料生成都读它。

只含 DDL，不写数据。

Revision ID: p8d4e6f9a1c3
Revises: 48c518f200b9
Create Date: 2026-12-22 14:30:00.000000
"""

from typing import Any

import sqlalchemy as sa

from alembic import op

revision: str = "p8d4e6f9a1c3"
down_revision: str | None = "48c518f200b9"
branch_labels: Any = None
depends_on: Any = None


def upgrade() -> None:
    op.add_column(
        "factory_training_dept_records",
        sa.Column(
            "manual_personnel",
            sa.JSON(),
            nullable=True,
            comment="该场单独点选的人员快照 [{employee_number,name}]（与分类标签并列取并集；空=没手动选人）",
        ),
        schema="hr",
    )


def downgrade() -> None:
    op.drop_column("factory_training_dept_records", "manual_personnel", schema="hr")
