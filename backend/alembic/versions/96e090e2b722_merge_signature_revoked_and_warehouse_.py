"""merge signature revoked and warehouse heads

Revision ID: 96e090e2b722
Revises: ab5494b1c062, d93803fdffa2
Create Date: 2026-12-23 17:03:00.748965
"""
from collections.abc import Sequence

# revision identifiers, used by Alembic.
revision: str = '96e090e2b722'
down_revision: str | Sequence[str] | None = ('ab5494b1c062', 'd93803fdffa2')
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
