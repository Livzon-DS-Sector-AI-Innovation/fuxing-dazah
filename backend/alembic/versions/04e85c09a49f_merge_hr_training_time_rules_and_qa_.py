"""merge hr training time rules and qa structured data heads

Revision ID: 04e85c09a49f
Revises: d5c7317c16be, f22d75b4dfe5
Create Date: 2026-12-24 08:23:25.444065
"""
from collections.abc import Sequence

# revision identifiers, used by Alembic.
revision: str = '04e85c09a49f'
down_revision: str | Sequence[str] | None = ('d5c7317c16be', 'f22d75b4dfe5')
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
