"""merge warehouse runtime config and hr sign link heads

Revision ID: 37272c2d25ae
Revises: b6f88ba0352c, d4e5b6a7c890
Create Date: 2026-11-30 15:43:43.310727
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '37272c2d25ae'
down_revision: Union[str, None] = ('b6f88ba0352c', 'd4e5b6a7c890')
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
