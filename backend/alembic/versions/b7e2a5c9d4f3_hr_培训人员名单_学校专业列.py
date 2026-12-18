"""hr 培训人员名单：学校 / 专业两列（脱敏表补教育字段，名单独立维护）

2026-12-18 用户口径：学校、专业做成培训管理页面可编辑的名单字段（原先脱敏，
下载名单时按工号回查员工档案）；专业可留空（高中学历没有专业）。
进名单时从员工档案复制初值，此后由培训管理独立维护（不随档案同步覆盖），
换数据源的组织字段刷新时仅空值补齐。

加列后用员工档案回填一次存量值（档案没有工号/没有值的不动）。

Revision ID: b7e2a5c9d4f3
Revises: 95f3c7d4a1b2
Create Date: 2026-12-18 19:30:00.000000
"""

from typing import Any

import sqlalchemy as sa

from alembic import op

revision: str = "b7e2a5c9d4f3"
down_revision: str | None = "95f3c7d4a1b2"
branch_labels: Any = None
depends_on: Any = None


def upgrade() -> None:
    op.add_column(
        "training_roster_profiles",
        sa.Column("school", sa.String(128), nullable=True, comment="学校（名单独立维护）"),
        schema="hr",
    )
    op.add_column(
        "training_roster_profiles",
        sa.Column("major", sa.String(64), nullable=True, comment="专业（可留空，名单独立维护）"),
        schema="hr",
    )
    # 存量回填：名单行按工号取员工档案的学校/专业（名单上已有的本地值不会被覆盖——
    # 这两列刚加，必然为空；档案里没有该工号/没有值的不动）
    op.execute(
        """
        UPDATE hr.training_roster_profiles AS r
        SET school = e.school, major = e.major
        FROM hr.employees AS e
        WHERE e.employee_number = r.employee_number
          AND e.is_deleted = false
          AND r.is_deleted = false
        """
    )


def downgrade() -> None:
    op.drop_column("training_roster_profiles", "major", schema="hr")
    op.drop_column("training_roster_profiles", "school", schema="hr")
