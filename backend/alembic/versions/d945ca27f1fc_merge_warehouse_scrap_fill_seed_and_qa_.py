"""merge warehouse scrap-fill seed and qa apr template snapshot

Revision ID: d945ca27f1fc
Revises: a3c7e91f2b04, 9c805f963a0d
Create Date: 2026-12-01 17:22:55.239216
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'd945ca27f1fc'
down_revision: Union[str, None] = ('a3c7e91f2b04', '9c805f963a0d')
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
