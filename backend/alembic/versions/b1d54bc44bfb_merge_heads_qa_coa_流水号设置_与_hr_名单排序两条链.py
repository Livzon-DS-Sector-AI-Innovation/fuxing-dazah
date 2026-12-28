"""merge heads: qa COA 流水号设置 与 hr 名单排序两条链

Revision ID: b1d54bc44bfb
Revises: 7fb93a7e6b80, e71d8debf3c3
Create Date: 2026-12-25 15:36:30.982017
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'b1d54bc44bfb'
down_revision: Union[str, None] = ('7fb93a7e6b80', 'e71d8debf3c3')
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
