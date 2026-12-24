"""qa coa item method codes

COA 客户标准的每个检测项目记一个检验方法 SOP 号：按质量标准对齐一次后落库
（空=还没填；空数组=对过、质量标准里没有），之后读取不再调模型。客户标准上
记下对齐时依据的质量标准版本，现行版本换掉后页面能提示重新对齐。

Revision ID: 1ef94ff75838
Revises: 04e85c09a49f
Create Date: 2026-12-24 11:25:13.330340
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "1ef94ff75838"
down_revision: str | None = "04e85c09a49f"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "coa_standard_items",
        sa.Column(
            "method_codes",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=True,
            comment="检验方法 SOP 号（取自质量标准，AI 对齐后人工确认，可手改）；空=还没对齐，[]=质量标准里没有",
        ),
        schema="qa",
    )
    op.add_column(
        "coa_standards",
        sa.Column(
            "method_spec_version_id",
            sa.Uuid(),
            nullable=True,
            comment="检验方法对齐时依据的质量标准版本（逻辑引用 qa.document_versions.id）",
        ),
        schema="qa",
    )


def downgrade() -> None:
    op.drop_column("coa_standards", "method_spec_version_id", schema="qa")
    op.drop_column("coa_standard_items", "method_codes", schema="qa")
