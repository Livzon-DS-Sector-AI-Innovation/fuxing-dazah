"""merge heads：转正评估飞书发起流程字段 与 厂级培训 include_roles

Revision ID: a3d7e1f5c8b2
Revises: d59e6b547b3a, f8b2c4d6e9a1
Create Date: 2026-12-02 16:35:00.000000
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'a3d7e1f5c8b2'
down_revision: Union[str, None] = ('d59e6b547b3a', 'f8b2c4d6e9a1')
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
