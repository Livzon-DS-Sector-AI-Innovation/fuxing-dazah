"""merge warehouse parallel heads into single head

Revises: 68d1846e8145, b8d2e6a4c1f3, c5a9d3e7f1b2, d1e2f4a6b8c5, d4e7a1c35b82, de658374847a, e5c4d8a91b72
Create Date: 2026-11-27

背景：仓储模块从 feature/warehouse-yhb 迁入 yhb_warehouse 后，其内部存在多条
并行迁移链（agent / 分析报表 / 系统配置 / seeds / runtime keys / 主 main 链），
原分支靠旧 merge 节点收敛。本节点把这些末端统一收敛为单一 head。

本迁移无 DDL，仅用于合并分支头。
"""
from typing import Sequence, Union

revision: str = "7ce20227bcfc"
down_revision: Union[str, Sequence[str], None] = (
    "68d1846e8145",
    "b8d2e6a4c1f3",
    "c5a9d3e7f1b2",
    "d1e2f4a6b8c5",
    "d4e7a1c35b82",
    "de658374847a",
    "e5c4d8a91b72",
    "b7c9d1e3f5a2",
    "f8b0d2e4a6c1",
)
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
