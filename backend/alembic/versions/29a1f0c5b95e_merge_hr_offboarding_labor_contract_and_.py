"""merge hr-offboarding-labor-contract and main (qa coa copy links + labor contract 内网约束)

Revision ID: 29a1f0c5b95e
Revises: a498ba51f85a, d4e5b6a7c890
Create Date: 2026-11-30 13:35:54.376977
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '29a1f0c5b95e'
down_revision: Union[str, None] = ('a498ba51f85a', 'd4e5b6a7c890')
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
