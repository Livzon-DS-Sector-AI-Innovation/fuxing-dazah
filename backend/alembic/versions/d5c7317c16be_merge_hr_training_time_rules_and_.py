"""merge hr training time rules and offboarding slim heads

Revision ID: d5c7317c16be
Revises: 7af91e495183, 96e090e2b722
Create Date: 2026-12-23 18:04:54.990798
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'd5c7317c16be'
down_revision: Union[str, None] = ('7af91e495183', '96e090e2b722')
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
