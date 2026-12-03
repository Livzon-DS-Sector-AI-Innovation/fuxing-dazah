"""merge warehouse scrap-fill seed and qa apr multi-value field group

Revision ID: 98c9dba93891
Revises: 56291552f64b, d945ca27f1fc
Create Date: 2026-12-02 08:50:04.782979
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '98c9dba93891'
down_revision: Union[str, None] = ('56291552f64b', 'd945ca27f1fc')
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
