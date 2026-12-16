"""merge qa and hr heads

Revision ID: ad6695052982
Revises: 45c20caa9884, e3f7a1c95b28
Create Date: 2026-12-04 12:53:15.436048
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'ad6695052982'
down_revision: Union[str, None] = ('45c20caa9884', 'e3f7a1c95b28')
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
