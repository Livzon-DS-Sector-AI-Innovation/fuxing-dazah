"""merge heads

Revision ID: 4f52ed01548f
Revises: 56291552f64b, 80f847f8bc7b
Create Date: 2026-12-01 18:56:56.914408
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '4f52ed01548f'
down_revision: Union[str, None] = ('56291552f64b', '80f847f8bc7b')
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
