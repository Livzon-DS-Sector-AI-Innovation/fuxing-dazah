"""merge warehouse and hr heads

Revision ID: f66b24356bf8
Revises: 98c9dba93891, a3d7e1f5c8b2
Create Date: 2026-12-03 08:46:25.189331
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'f66b24356bf8'
down_revision: Union[str, None] = ('98c9dba93891', 'a3d7e1f5c8b2')
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
