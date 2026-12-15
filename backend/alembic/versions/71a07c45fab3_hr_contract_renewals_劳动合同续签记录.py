"""劳动合同续签记录

HR 在劳动合同台账对快到期的员工发起续签 → 飞书卡片请部门负责人确认 → 同意后通知
HR 接收人与员工本人 → 员工线下签纸质合同 → HR 录入新合同，记录自动收尾。

新表 hr.contract_renewals：每人至多一条未结束的记录（待负责人确认 / 已同意 /
负责人不续签 / 人事手动终止），由部分唯一索引保证；已续签、已撤销的不占位。
「合同状态」（正常 / 续签中 / 未续签 / 终止）按到期日和这张表现算，不落库。

注意：
- 本迁移只有 DDL，不写入任何数据；不带外键约束（仓库惯例，BaseModel 的
  created_by/updated_by FK 不落库）
- 不要在模块顶层 import 业务包——空库环境没有 .env，导入链会让迁移图加载失败

Revision ID: 71a07c45fab3
Revises: 86e2b1e72059
Create Date: 2026-12-15 11:16:43.434738
"""
from collections.abc import Sequence
from typing import Any

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = '71a07c45fab3'
down_revision: str | None = '86e2b1e72059'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SCHEMA = 'hr'
TABLE = 'contract_renewals'


def _base_columns() -> list[sa.Column[Any]]:
    return [
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('created_by', sa.Uuid(), nullable=True),
        sa.Column('updated_by', sa.Uuid(), nullable=True),
        sa.Column('is_deleted', sa.Boolean(), server_default='false', nullable=False),
    ]


def upgrade() -> None:
    op.create_table(
        TABLE,
        sa.Column('employee_number', sa.String(length=32), nullable=False, comment='工号'),
        sa.Column('name', sa.String(length=64), nullable=False, comment='姓名'),
        sa.Column('department', sa.String(length=64), nullable=False, comment='部门'),
        sa.Column('position', sa.String(length=64), nullable=True, comment='岗位'),
        sa.Column('contract_id', sa.Uuid(), nullable=True,
                  comment='被续签的劳动合同 ID（逻辑关联，无外键）；按员工档案合同期发起时为空'),
        sa.Column('current_end_date', sa.Date(), nullable=False, comment='被续签合同的到期日'),
        sa.Column('status', sa.String(length=16), nullable=False,
                  comment='状态: pending 待负责人确认 / agreed 已同意待签约 / declined 负责人不续签'
                          ' / terminated 人事手动终止 / completed 已续签 / cancelled 已撤销'),
        sa.Column('leader_name', sa.String(length=64), nullable=True,
                  comment='部门负责人姓名（部门管理里选的那位）'),
        sa.Column('leader_open_id', sa.String(length=128), nullable=True,
                  comment='部门负责人飞书 open_id；回调时校验必须本人点击'),
        sa.Column('leader_decision', sa.String(length=16), nullable=True,
                  comment='负责人的选择: agree 同意续签 / decline 不续签'),
        sa.Column('leader_decided_at', sa.DateTime(timezone=True), nullable=True, comment='负责人点击的时间'),
        sa.Column('decision_source', sa.String(length=16), nullable=True,
                  comment='终止从哪来: leader 部门负责人点不续签 / manual 人事手动标记'),
        sa.Column('employee_open_id', sa.String(length=128), nullable=True,
                  comment='员工本人飞书 open_id（发起时解析）；为空表示没找到账号，需线下通知'),
        sa.Column('employee_notified', sa.Boolean(), server_default='false', nullable=False,
                  comment='员工本人是否已收到签约通知'),
        sa.Column('renewed_contract_id', sa.Uuid(), nullable=True,
                  comment='续签后的新合同 ID（逻辑关联，无外键）；录入新合同时回填'),
        *_base_columns(),
        sa.PrimaryKeyConstraint('id'),
        schema=SCHEMA,
    )
    op.create_index('ix_contract_renewals_employee', TABLE, ['employee_number'], unique=False, schema=SCHEMA)
    # 一人至多一条未结束的记录；谓词带 is_deleted，软删的行不占位
    op.create_index(
        'uq_contract_renewals_open', TABLE, ['employee_number'], unique=True, schema=SCHEMA,
        postgresql_where=sa.text(
            "status IN ('pending', 'agreed', 'declined', 'terminated') AND is_deleted = false"
        ),
    )


def downgrade() -> None:
    op.drop_index('uq_contract_renewals_open', table_name=TABLE, schema=SCHEMA)
    op.drop_index('ix_contract_renewals_employee', table_name=TABLE, schema=SCHEMA)
    op.drop_table(TABLE, schema=SCHEMA)
