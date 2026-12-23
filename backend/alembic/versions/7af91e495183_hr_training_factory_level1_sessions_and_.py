"""hr training: factory level1/sessions and sop entry time slots, self study dates

Revision ID: 7af91e495183
Revises: r6f2a9c4d8e1
Create Date: 2026-12-23 15:14:02.751505

培训时间规则（2026-12-23 用户拍板，SOP 培训 + 厂级培训）：
- 面授可选具体钟点（开始时间自选、结束按课时自动算），一级批次/厂级二级场次/SOP T 场次各加起止两列；
- 「面授+自学」双模式另选自学时间：一级存批次（level1_self_study_dates）、二级按部门存场次行
  （self_study_dates，同步写操作人可见的场次）；
- 「自学」材料合并/时间区间不用新列（时间取场次日期），本迁移只补承载列。

全部为可空列，纯 DDL，不写数据。
"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = '7af91e495183'
down_revision: str | None = 'r6f2a9c4d8e1'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # 厂级一级批次：面授钟点 + 双模式一级自学时间
    op.add_column(
        "factory_training_batches",
        sa.Column(
            "level1_time_start",
            sa.String(length=16),
            nullable=True,
            comment="一级面授开始时间 HH:mm（2026-12-23：面授可自选钟点；空=按默认 08:00 推算，见 face_to_face_range）",
        ),
        schema="hr",
    )
    op.add_column(
        "factory_training_batches",
        sa.Column(
            "level1_time_end",
            sa.String(length=16),
            nullable=True,
            comment="一级面授结束时间 HH:mm（选开始时间时按计划课时自动算出，可手动微调；空=生成时按课时推）",
        ),
        schema="hr",
    )
    op.add_column(
        "factory_training_batches",
        sa.Column(
            "level1_self_study_dates",
            sa.JSON(),
            nullable=True,
            comment="双模式（面授+自学）的一级自学时间 [开始ISO日期, 结束ISO日期]（2026-12-23）："
                    "不触发任何场次功能，只写进材料；纯自学/面授不用",
        ),
        schema="hr",
    )
    # 厂级二级场次：面授钟点 + 双模式部门级自学时间
    op.add_column(
        "factory_training_dept_records",
        sa.Column(
            "time_start",
            sa.String(length=16),
            nullable=True,
            comment="该场面授开始时间 HH:mm（2026-12-23：面授/双模式可选钟点；纯自学不用，空=材料只写日期）",
        ),
        schema="hr",
    )
    op.add_column(
        "factory_training_dept_records",
        sa.Column(
            "time_end",
            sa.String(length=16),
            nullable=True,
            comment="该场面授结束时间 HH:mm（选开始时间时按计划课时自动算出，可手动微调）",
        ),
        schema="hr",
    )
    op.add_column(
        "factory_training_dept_records",
        sa.Column(
            "self_study_dates",
            sa.JSON(),
            nullable=True,
            comment="双模式部门级自学时间 [开始ISO日期, 结束ISO日期]（2026-12-23）：登记弹窗按部门选、"
                    "同步写到操作人可见的全部场次行（品种分组间互不覆盖）；只写进材料，不触发任何功能",
        ),
        schema="hr",
    )
    # SOP 二级表场次：T（面授）钟点
    op.add_column(
        "sop_training_entries",
        sa.Column(
            "time_start",
            sa.String(length=16),
            nullable=True,
            comment="该场面授开始时间 HH:mm（2026-12-23：T（面授）场次可选钟点，结束按登记的课时时长自动算；R（自学）不用）",
        ),
        schema="hr",
    )
    op.add_column(
        "sop_training_entries",
        sa.Column(
            "time_end",
            sa.String(length=16),
            nullable=True,
            comment="该场面授结束时间 HH:mm（自动算出，可手动微调）",
        ),
        schema="hr",
    )


def downgrade() -> None:
    op.drop_column("sop_training_entries", "time_end", schema="hr")
    op.drop_column("sop_training_entries", "time_start", schema="hr")
    op.drop_column("factory_training_dept_records", "self_study_dates", schema="hr")
    op.drop_column("factory_training_dept_records", "time_end", schema="hr")
    op.drop_column("factory_training_dept_records", "time_start", schema="hr")
    op.drop_column("factory_training_batches", "level1_self_study_dates", schema="hr")
    op.drop_column("factory_training_batches", "level1_time_end", schema="hr")
    op.drop_column("factory_training_batches", "level1_time_start", schema="hr")
