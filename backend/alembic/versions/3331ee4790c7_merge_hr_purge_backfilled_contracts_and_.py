"""merge hr purge backfilled contracts and training roster work_status heads

Revision ID: 3331ee4790c7
Revises: a2d53d8a773e, d0a48b1590cc
Create Date: 2026-12-09 12:26:13.284139
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '3331ee4790c7'
down_revision: Union[str, None] = ('a2d53d8a773e', 'd0a48b1590cc')
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
