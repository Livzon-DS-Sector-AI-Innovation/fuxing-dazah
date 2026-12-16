"""merge hr labor renewal and training features

Revision ID: 8e6f720396c0
Revises: 71a07c45fab3, a64d791e61b0
Create Date: 2026-12-16 15:57:46.034215
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '8e6f720396c0'
down_revision: Union[str, None] = ('71a07c45fab3', 'a64d791e61b0')
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
