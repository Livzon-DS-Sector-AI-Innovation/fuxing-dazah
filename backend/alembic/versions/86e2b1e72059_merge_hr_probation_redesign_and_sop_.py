"""merge hr probation redesign and sop unique indexes

Revision ID: 86e2b1e72059
Revises: 4c92d9a1b959, bbb26a6e300d
Create Date: 2026-12-15 09:41:15.738223
"""
from collections.abc import Sequence

# revision identifiers, used by Alembic.
revision: str = '86e2b1e72059'
down_revision: str | None = ('4c92d9a1b959', 'bbb26a6e300d')
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
