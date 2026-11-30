"""仓储运营配置迁入运行参数 —— 播种六个非敏感键

2026-11-30：镜像表坐标 / 用量表 / 推送群 / 加急目标从 env 迁入运行参数，
运维可在「仓储 → 系统 → 运行参数」页面改（60s 生效）。密钥类
（WAREHOUSE_FEISHU_APP_SECRET / AGENT_API_KEY 等）不迁，仍留 env。

播种值=**空串**。store._resolve 把 DB 空串视同未设置、继续回落同名 env
（见 runtime_store.py「2026-11-26 审批配置迁入」注释），所以：
- 部署环境已配 env 的 → 行为完全不变（source=env）；
- 管理员在页面写入真值才覆盖 env（source=db，60s 生效）；
- 页面清空 = 回退 env/默认。

Revision ID: b6f88ba0352c
Revises: 7ce20227bcfc
Create Date: 2026-11-30
"""

from __future__ import annotations

import uuid

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "b6f88ba0352c"
down_revision = "7ce20227bcfc"
branch_labels = None
depends_on = None

#: key → 播种值（空串 = 未配置；避免落空行吞掉 env 通道，见文件头说明）
SEED_VALUES = {
    "hardware_mirror_base_token": "",
    "hardware_mirror_table_id": "",
    "hardware_usage_table_id": "",
    "warehouse_alert_chat_id": "",
    "warehouse_test_chat_id": "",
    "hardware_urgent_notify_targets": "",
}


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
                    "key": key,
                    "value": value,
                    "is_deleted": False,
                    "created_at": sa.func.now(),
                    "updated_at": sa.func.now(),
                }
                for key, value in SEED_VALUES.items()
            ]
        )
        .on_conflict_do_nothing()
    )


def downgrade() -> None:
    op.execute(
        sa.text(
            "DELETE FROM warehouse.runtime_configs WHERE key IN "
            "('hardware_mirror_base_token','hardware_mirror_table_id',"
            "'hardware_usage_table_id','warehouse_alert_chat_id',"
            "'warehouse_test_chat_id','hardware_urgent_notify_targets')"
        )
    )
