"""merge hr training features and platform signature requests

纯合并修订：没有 DDL、不写数据。main 的在线签字迁移（71a07c45fab3 → f384f95e10e0 →
76304f364c0f）和本分支的培训迁移链（→ a64d791e61b0 → 8e6f720396c0）都从 71a07c45fab3
往下长，不合并的话 alembic 有两个 head，部署时 upgrade head 会报 Multiple head revisions。

Revision ID: 76d2583d6f3d
Revises: 8e6f720396c0, 76304f364c0f
Create Date: 2026-12-16 18:38:31.589652
"""

from collections.abc import Sequence

# revision identifiers, used by Alembic.
revision: str = '76d2583d6f3d'
down_revision: str | Sequence[str] | None = ('8e6f720396c0', '76304f364c0f')
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
