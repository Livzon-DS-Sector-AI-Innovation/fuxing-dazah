"""hr 二级场次（SOP 条目 + 厂级部门记录）：记录标签解析账号

分类标签按创建人隔离，场次里只存了标签名。别的账号打开同一场次时：
- 解析不到原标签的人（0 人）——把标签叉掉保存会悄悄把该场落成「全量人员」；
- 恰好有同名标签时，保存会把原标签的名单悄悄替换成自己标签的人。

2026-12-22 用户口径：不能管理别人标签选中的人。场次保存时记下解析标签用的账号
（classification_creator），跨账号改标签时 422；标签未改动时保留原人员快照不重新解析。

只含 DDL，不写数据（存量行 classification_creator 为空，后端按「原标签拉不到人」兜底判跨账号）。

Revision ID: q1b3e8d5c7a9
Revises: p8d4e6f9a1c3
Create Date: 2026-12-22 16:10:00.000000
"""

from typing import Any

import sqlalchemy as sa

from alembic import op

revision: str = "q1b3e8d5c7a9"
down_revision: str | None = "p8d4e6f9a1c3"
branch_labels: Any = None
depends_on: Any = None


def upgrade() -> None:
    op.add_column(
        "sop_training_entries",
        sa.Column(
            "classification_creator",
            sa.String(length=64),
            nullable=True,
            comment="保存该场时解析分类标签的账号（分类按创建人隔离）；空=该场没按标签选人/存量行",
        ),
        schema="hr",
    )
    op.add_column(
        "factory_training_dept_records",
        sa.Column(
            "classification_creator",
            sa.String(length=64),
            nullable=True,
            comment="保存该场时解析分类标签的账号（分类按创建人隔离）；空=该场没按标签选人/存量行",
        ),
        schema="hr",
    )


def downgrade() -> None:
    op.drop_column("factory_training_dept_records", "classification_creator", schema="hr")
    op.drop_column("sop_training_entries", "classification_creator", schema="hr")
