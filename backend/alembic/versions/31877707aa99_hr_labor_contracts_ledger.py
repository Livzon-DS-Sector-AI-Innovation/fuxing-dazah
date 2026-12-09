"""hr 劳动合同台账：labor_contracts 建表

1. 建 hr.labor_contracts（一份合同一行；部分唯一索引 (employee_number, seq_no)
   仅约束非 superseded/terminated 行，规避软删除下重复添加→删除→添加的冲突）

注意：本迁移不带外键约束（仓库惯例，BaseModel 的 created_by/updated_by FK 不落库）。
不迁移宽表存量合同：员工档案/入职台账里的合同起止是过时数据，合同表从空表开始，
只按真实记录走录入 / Excel 导入 / 续签 / 离职台账建档。

Revision ID: 31877707aa99
Revises: dada00079c92
Create Date: 2026-11-24 17:00:46.907647
"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = '31877707aa99'
down_revision: str | None = 'dada00079c92'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SCHEMA = 'hr'
TABLE = 'labor_contracts'


def upgrade() -> None:
    op.create_table(
        TABLE,
        sa.Column('employee_number', sa.String(length=32), nullable=False, comment='工号'),
        sa.Column('name', sa.String(length=64), nullable=False, comment='姓名'),
        sa.Column('department', sa.String(length=64), nullable=False, comment='部门'),
        sa.Column('position', sa.String(length=64), nullable=True, comment='岗位'),
        sa.Column('seq_no', sa.Integer(), nullable=False, comment='签订次数（1 起算）'),
        sa.Column('term_type', sa.String(length=16), nullable=False, comment='期限类型: fixed_3y/fixed_6y/fixed/open'),
        sa.Column('term_years', sa.Integer(), nullable=True, comment='固定期限年数（open 为空；存量非标准期限记实际值）'),
        sa.Column('start_date', sa.Date(), nullable=False, comment='合同起始日'),
        sa.Column('end_date', sa.Date(), nullable=True, comment='合同到期日（无固定期限为空，按期限规则自动计算）'),
        sa.Column('sign_date', sa.Date(), nullable=True, comment='实际签订日'),
        sa.Column('status', sa.String(length=24), server_default='active', nullable=False, comment='状态: active/pending_renewal/renewing/superseded/terminated/expired_unrenewed'),
        sa.Column('remark', sa.String(length=512), nullable=True, comment='备注'),
        sa.Column('dept_decision', sa.String(length=16), nullable=True, comment='审批结论: agree/disagree'),
        sa.Column('dept_decision_by', sa.String(length=64), nullable=True, comment="审批人（站内勾选时为人名，飞书审批固定为'飞书审批'）"),
        sa.Column('dept_decision_at', sa.DateTime(timezone=True), nullable=True, comment='审批时间'),
        sa.Column('approval_mode', sa.String(length=16), nullable=True, comment='本次公告期的审批方式: feishu/manual'),
        sa.Column('approval_instance_code', sa.String(length=64), nullable=True, comment="飞书审批实例 Code（离职台账'审批依据'引用）"),
        sa.Column('approval_attempt', sa.Integer(), server_default='0', nullable=False, comment='审批发起次数（幂等键后缀，撤销后重发递增）'),
        sa.Column('stamped_at', sa.DateTime(timezone=True), nullable=True, comment='公司盖章完成时间（触发领取通知）'),
        sa.Column('delivered_at', sa.DateTime(timezone=True), nullable=True, comment='员工领取时间（触发签字提醒）'),
        sa.Column('sign_confirmed_at', sa.DateTime(timezone=True), nullable=True, comment='员工线上签字确认时间（已领取凭证）'),
        sa.Column('sign_token_hash', sa.String(length=128), nullable=True, comment='签字一次性 token 的 sha256（确认后清空，重发即作废旧链接）'),
        sa.Column('terminated_reason', sa.String(length=128), nullable=True, comment='终止原因（部门不同意续签/到期未续签/离职终止等）'),
        sa.Column('terminated_at', sa.DateTime(timezone=True), nullable=True, comment='终止时间'),
        sa.Column('departure_record_id', sa.Uuid(), nullable=True, comment='关联离职台账记录 ID（逻辑关联，无外键）'),
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('created_by', sa.Uuid(), nullable=True),
        sa.Column('updated_by', sa.Uuid(), nullable=True),
        sa.Column('is_deleted', sa.Boolean(), server_default='false', nullable=False),
        sa.PrimaryKeyConstraint('id'),
        schema=SCHEMA,
    )
    op.create_index('ix_labor_contracts_department', TABLE, ['department'], unique=False, schema=SCHEMA)
    op.create_index('ix_labor_contracts_employee_number', TABLE, ['employee_number'], unique=False, schema=SCHEMA)
    op.create_index('ix_labor_contracts_end_date', TABLE, ['end_date'], unique=False, schema=SCHEMA)
    op.create_index('ix_labor_contracts_sign_token_hash', TABLE, ['sign_token_hash'], unique=False, schema=SCHEMA)
    op.create_index('ix_labor_contracts_status', TABLE, ['status'], unique=False, schema=SCHEMA)
    op.create_index(
        'uq_labor_contracts_employee_seq', TABLE, ['employee_number', 'seq_no'],
        unique=True, schema=SCHEMA,
        postgresql_where=sa.text("is_deleted = false AND status NOT IN ('superseded', 'terminated')"),
    )


def downgrade() -> None:
    op.drop_index('uq_labor_contracts_employee_seq', table_name=TABLE, schema=SCHEMA)
    op.drop_index('ix_labor_contracts_sign_token_hash', table_name=TABLE, schema=SCHEMA)
    op.drop_index('ix_labor_contracts_status', table_name=TABLE, schema=SCHEMA)
    op.drop_index('ix_labor_contracts_end_date', table_name=TABLE, schema=SCHEMA)
    op.drop_index('ix_labor_contracts_employee_number', table_name=TABLE, schema=SCHEMA)
    op.drop_index('ix_labor_contracts_department', table_name=TABLE, schema=SCHEMA)
    op.drop_table(TABLE, schema=SCHEMA)
