"""sop_training_entries questions

Revision ID: 58501a27df10
Revises: cf72620eee55
Create Date: 2026-12-17 15:05:44.018798
"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = '58501a27df10'
down_revision: str | None = 'cf72620eee55'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "sop_training_entries",
        sa.Column("questions", sa.JSON(), nullable=True),
        schema="hr",
    )


def downgrade() -> None:
    op.drop_column("sop_training_entries", "questions", schema="hr")
