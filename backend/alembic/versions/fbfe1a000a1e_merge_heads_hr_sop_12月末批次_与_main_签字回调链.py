"""merge heads: hr sop 12月末批次 与 main 签字回调链

Revision ID: fbfe1a000a1e
Revises: 106fc0b0e79b, 5f0bb3ef93e8
Create Date: 2026-12-30 16:47:36.885953
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'fbfe1a000a1e'
down_revision: Union[str, None] = ('106fc0b0e79b', '5f0bb3ef93e8')
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
