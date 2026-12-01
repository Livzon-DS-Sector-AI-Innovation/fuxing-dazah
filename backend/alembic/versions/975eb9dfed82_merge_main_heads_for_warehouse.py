"""merge main heads before warehouse chain

Revises: b8d2e6a4c1f3, c7d31a90e4f2, d839dfd9e62a
Create Date: 2026-11-27

背景：仓储模块（warehouse）从 feature/warehouse-yhb 分支迁入 yhb_warehouse 时，
有 5 个仓储迁移的 down_revision 指向 safety / superagent 等本仓已不存在的节点。
为使仓储迁移链能接在 main 上，先建本 merge 节点收敛 main 的 3 个 head，仓储
侧最早的那批迁移再改接到本节点。

本迁移无 DDL，仅用于合并分支头。
"""
from typing import Sequence, Union

revision: str = "975eb9dfed82"
down_revision: Union[str, Sequence[str], None] = (
    "b8d2e6a4c1f3",
    "c7d31a90e4f2",
    "d839dfd9e62a",
)
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
