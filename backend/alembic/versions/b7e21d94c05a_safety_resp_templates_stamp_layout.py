"""safety resp templates stamp layout

resp_templates 加 stamp_layout JSON（可空）：签署栏盖章坐标（签名图位置、
部门/日期填空位置；缺省按标准签署页版式盖在末页底部）。空＝用默认版式。

Revision ID: b7e21d94c05a
Revises: f2a04c8b91e7
Create Date: 2026-12-21
"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = 'b7e21d94c05a'
down_revision: str | None = 'f2a04c8b91e7'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        'resp_templates',
        sa.Column('stamp_layout', sa.JSON(), nullable=True, comment='签署栏盖章坐标 {page,sig:[x,y,w],dept:[x,y],date:[x,y]}（pt，fpdf2 顶部起算）；空＝默认版式（末页底部）'),
        schema='safety',
    )


def downgrade() -> None:
    op.drop_column('resp_templates', 'stamp_layout', schema='safety')
