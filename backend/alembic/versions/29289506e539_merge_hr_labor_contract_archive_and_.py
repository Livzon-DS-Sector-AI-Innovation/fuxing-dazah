"""merge hr labor contract archive and training grant scopes heads

Revision ID: 29289506e539
Revises: 83a00e7e9a3d, e9c4b7a2d6f1
Create Date: 2026-12-10 15:26:59.271300
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '29289506e539'
down_revision: Union[str, None] = ('83a00e7e9a3d', 'e9c4b7a2d6f1')
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
