"""merge resp stamp layout and face library

Revision ID: 1f8646009c47
Revises: abec1b30b2ef, b7e21d94c05a
Create Date: 2026-12-21 17:29:55.647679
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '1f8646009c47'
down_revision: Union[str, None] = ('abec1b30b2ef', 'b7e21d94c05a')
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
