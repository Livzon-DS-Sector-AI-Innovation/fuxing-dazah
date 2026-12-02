"""warehouse finished_receipt recognition scenario seed

成品入库识别熔断场景行（V3.0 §4.6）：scenario_registry 新增
finished_receipt_recognition——不播种则 live「播种行数=注册表数」断言
不一致（test_live_system_config），沿 A 期 runtime 补种先例。

Revision ID: a9d4e7f2c6b8
Revises: f8a3c1d5b7e9
Create Date: 2026-09-21
"""
from collections.abc import Sequence
from datetime import UTC, datetime
from uuid import uuid4

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

# 注意：不要在模块顶层 import 业务包——这些注册表模块的导入链会触发
# get_settings().check()，而 Alembic 在 CI/空库环境加载迁移图时没有 .env，
# 直接 RuntimeError 会导致整张迁移图加载失败（表现为 Multiple head revisions）。
# 业务包一律在 upgrade()/downgrade() 内部按需导入。

# revision identifiers, used by Alembic.
revision: str = 'a9d4e7f2c6b8'
down_revision: str | None = 'f8a3c1d5b7e9'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

PHASE_SCENARIO = "finished_receipt_recognition"


def upgrade() -> None:
    from app.modules.warehouse.ai_config import scenario_registry
    now = datetime.now(UTC)
    scenario_rows = sa.table(
        'ai_scenario_configs',
        sa.column('id', sa.Uuid()), sa.column('scenario', sa.String(64)),
        sa.column('enabled', sa.Boolean()), sa.column('model_profile', sa.String(32)),
        sa.column('is_deleted', sa.Boolean()),
        sa.column('created_at', sa.DateTime(timezone=True)),
        sa.column('updated_at', sa.DateTime(timezone=True)),
        schema='warehouse',
    )
    # e5c4d8a91b72 全量播种已提前带入该场景，DO NOTHING 幂等跳过（全新库终态一致）
    op.execute(postgresql.insert(scenario_rows).values([
        {"id": uuid4(), "scenario": info.scenario, "enabled": True,
         "model_profile": None, "is_deleted": False, "created_at": now, "updated_at": now}
        for info in scenario_registry.iter_scenarios()
        if info.scenario == PHASE_SCENARIO
    ]).on_conflict_do_nothing())


def downgrade() -> None:
    op.execute(
        "DELETE FROM warehouse.ai_scenario_configs WHERE scenario = 'finished_receipt_recognition'"
    )
