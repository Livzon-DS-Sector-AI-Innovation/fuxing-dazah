"""qa coa standard execution standard and successor

客户标准加两列：执行标准（SOP 写法，docx 导入时按模板编号给默认值）和「被哪个
新版本接替」（更新版本后旧标准停用，未出报的登记迁到接替它的那一版）。

Revision ID: b6447dca6618
Revises: 7fb93a7e6b80
Create Date: 2026-12-25 16:21:23.628516
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "b6447dca6618"
down_revision: str | None = "7fb93a7e6b80"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "coa_standards",
        sa.Column(
            "execution_standard",
            sa.String(length=100),
            nullable=True,
            comment="执行标准（如 SOP.02.3205.006）；docx 导入时按模板编号给默认值，可改",
        ),
        schema="qa",
    )
    op.add_column(
        "coa_standards",
        sa.Column(
            "superseded_by_id",
            sa.Uuid(),
            nullable=True,
            comment="被哪个标准接替（逻辑引用 qa.coa_standards.id）；「更新版本」后旧标准停用并指向新版本",
        ),
        schema="qa",
    )


def downgrade() -> None:
    op.drop_column("coa_standards", "superseded_by_id", schema="qa")
    op.drop_column("coa_standards", "execution_standard", schema="qa")
