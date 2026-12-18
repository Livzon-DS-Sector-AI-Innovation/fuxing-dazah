"""hr SOP 目录：岗位目录清单加乐观版本列

岗位目录清单整体保存是「读-改-写」的全量替换，两个人同时编辑同一份时靠乐观版本拦后提交
的（base_version 对不上 409）。此前拿 updated_at 当版本：它靠 onupdate 前进，只改明细、
表头字段没变时行不发 UPDATE，版本原地不动；库端时钟精度也撑不住同一秒内的连续保存。
加独立 version 整数列，每次保存显式 +1（review 2nd-1）。

只含 DDL，不写数据。

Revision ID: d3a1f8b6c2e9
Revises: fe08d8c46bd9
Create Date: 2026-12-18 16:00:00.000000
"""

from typing import Any

import sqlalchemy as sa

from alembic import op

revision: str = "d3a1f8b6c2e9"
down_revision: str | None = "fe08d8c46bd9"
branch_labels: Any = None
depends_on: Any = None


def upgrade() -> None:
    op.add_column(
        "sop_position_catalogs",
        sa.Column(
            "version",
            sa.Integer(),
            nullable=False,
            server_default="1",
            comment="乐观版本：每次保存 +1",
        ),
        schema="hr",
    )


def downgrade() -> None:
    op.drop_column("sop_position_catalogs", "version", schema="hr")
