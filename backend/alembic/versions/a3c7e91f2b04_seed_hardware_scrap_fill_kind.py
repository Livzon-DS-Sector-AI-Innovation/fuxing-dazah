"""播种「五金库报废出库-填报」分支配置键

2026-12-01：员工在飞书自助填报废（新分支「五金库报废出库-填报」）→ 平台
摄取后建 WJK-BF 报废单。该分支的选项 value 只能由业务部门在飞书审批后台
建好分支后取得，因此作为运行参数配置，管理员在「仓储 → 系统 → 运行参数」
页面填入即启用（60s 生效）。

播种值=**空串**（未配置 = 该分支不启用，飞书自建报废单仍按原逻辑跳过）。
store._resolve 把 DB 空串视同未设置、继续回落 env/默认，因此本迁移对
现有部署零影响。

Revision ID: a3c7e91f2b04
Revises: 37272c2d25ae
Create Date: 2026-12-01
"""

from __future__ import annotations

import uuid

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "a3c7e91f2b04"
down_revision = "37272c2d25ae"
branch_labels = None
depends_on = None

KEY = "hardware_scrap_fill_kind_value"


def upgrade() -> None:
    op.execute(
        postgresql.insert(
            sa.table(
                "runtime_configs",
                sa.column("id", postgresql.UUID()),
                sa.column("key", sa.String(64)),
                sa.column("value", postgresql.JSONB()),
                sa.column("is_deleted", sa.Boolean()),
                sa.column("created_at", sa.DateTime()),
                sa.column("updated_at", sa.DateTime()),
                schema="warehouse",
            )
        )
        .values(
            [
                {
                    "id": str(uuid.uuid4()),
                    "key": KEY,
                    "value": "",
                    "is_deleted": False,
                    "created_at": sa.func.now(),
                    "updated_at": sa.func.now(),
                }
            ]
        )
        .on_conflict_do_nothing()
    )


def downgrade() -> None:
    op.execute(
        sa.text(f"DELETE FROM warehouse.runtime_configs WHERE key = '{KEY}'")
    )
