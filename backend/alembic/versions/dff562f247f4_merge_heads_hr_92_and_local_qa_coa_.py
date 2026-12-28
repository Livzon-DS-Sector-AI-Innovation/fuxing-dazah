"""merge heads: hr #92 and local qa coa successor

Revision ID: dff562f247f4
Revises: b1d54bc44bfb, b6447dca6618
Create Date: 2026-12-28 09:45:56.189988
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'dff562f247f4'
down_revision: Union[str, None] = ('b1d54bc44bfb', 'b6447dca6618')
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
