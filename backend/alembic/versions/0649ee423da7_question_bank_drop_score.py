"""question_bank drop score

分值不再属于题库：改在生成材料选题时给每道题赋分（12-17 用户口径），
题库只存题面与答案。库列是 NOT NULL default 10，这里直接删列（存量 10 分数据随列删除）。

Revision ID: 0649ee423da7
Revises: 76d2583d6f3d
Create Date: 2026-12-17
"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = '0649ee423da7'
down_revision: str | None = '76d2583d6f3d'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_column("question_bank", "score", schema="hr")


def downgrade() -> None:
    op.add_column(
        "question_bank",
        sa.Column("score", sa.Integer(), nullable=False, server_default="10"),
        schema="hr",
    )
