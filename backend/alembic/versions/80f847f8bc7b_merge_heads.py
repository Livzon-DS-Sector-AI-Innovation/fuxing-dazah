"""merge heads

Revision ID: 80f847f8bc7b
Revises: 26786accaf40, 9c805f963a0d
Create Date: 2026-12-01 17:48:10.600547
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '80f847f8bc7b'
down_revision: Union[str, None] = ('26786accaf40', '9c805f963a0d')
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
