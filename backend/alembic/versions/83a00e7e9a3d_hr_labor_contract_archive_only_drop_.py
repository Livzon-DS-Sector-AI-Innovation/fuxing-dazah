"""hr 劳动合同：合同表改为纯档案，删掉流转字段和通知留痕表

合同的续签流转改在飞书审批里完成，系统只当电子劳动合同档案：

1. hr.labor_contracts 删掉流转字段（已录入的合同行保留）：
   状态机 status、部门续签审批 dept_decision / dept_decision_by / dept_decision_at、
   审批发起 approval_mode / approval_instance_code / approval_attempt、
   盖章与领取 stamped_at / delivered_at、
   终止 terminated_reason / terminated_at / departure_record_id。
2. 唯一索引 (employee_number, seq_no) 原先放过「已续签取代 / 已终止」的行
   （同一签订次数允许留一份历史行、再录一份有效行）。状态删除后同一签订次数只留
   一份，索引改为只约束未删除的行。建索引前先查重：旧数据里同一员工同一签订次数
   留着两行时迁移直接报错并列出冲突，由业务方删掉作废的那行后再执行——本迁移
   不改任何数据。
3. 删表 hr.contract_notice_logs（续签 / 领取通知、部门负责人审批提醒的留痕），随
   通知功能整体下线。

注意：不要在模块顶层 import 业务包——空库环境没有 .env，导入链会让迁移图加载失败。

Revision ID: 83a00e7e9a3d
Revises: 3331ee4790c7
Create Date: 2026-12-09 14:51:18.386575
"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = '83a00e7e9a3d'
down_revision: str | None = '3331ee4790c7'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SCHEMA = 'hr'
TABLE = 'labor_contracts'

WORKFLOW_COLUMNS = (
    'status',
    'dept_decision', 'dept_decision_by', 'dept_decision_at',
    'approval_mode', 'approval_instance_code', 'approval_attempt',
    'stamped_at', 'delivered_at',
    'terminated_reason', 'terminated_at', 'departure_record_id',
)


def _assert_no_duplicate_seq() -> None:
    """旧模型允许同一签订次数留一份「已续签取代 / 已终止」的历史行；新模型只留一份。

    只读检查，不动数据：有冲突就带着清单报错，避免直接建唯一索引时只抛一条看不懂的
    数据库唯一性错误。
    """
    duplicates = op.get_bind().execute(sa.text(f"""
        SELECT employee_number, seq_no, count(*) AS n
        FROM {SCHEMA}.{TABLE}
        WHERE is_deleted = false
        GROUP BY employee_number, seq_no
        HAVING count(*) > 1
        ORDER BY employee_number, seq_no
    """)).all()
    if duplicates:
        detail = '、'.join(
            f"工号 {row.employee_number} 第 {row.seq_no} 次（{row.n} 行）" for row in duplicates[:20]
        )
        raise RuntimeError(
            '劳动合同同一员工同一签订次数存在多行，无法建立唯一索引；'
            f'请先删掉作废的那行再执行迁移。冲突：{detail}'
        )


def upgrade() -> None:
    op.drop_index('uq_labor_contracts_employee_seq', table_name=TABLE, schema=SCHEMA)
    op.drop_index('ix_labor_contracts_status', table_name=TABLE, schema=SCHEMA)
    for column in WORKFLOW_COLUMNS:
        op.drop_column(TABLE, column, schema=SCHEMA)

    _assert_no_duplicate_seq()
    op.create_index(
        'uq_labor_contracts_employee_seq', TABLE, ['employee_number', 'seq_no'],
        unique=True, schema=SCHEMA,
        postgresql_where=sa.text('is_deleted = false'),
    )

    op.drop_table('contract_notice_logs', schema=SCHEMA)


def downgrade() -> None:
    """只恢复表结构：删掉的流转字段与通知留痕数据找不回来，字段按可空补回、状态按生效中。"""
    op.create_table(
        'contract_notice_logs',
        sa.Column('contract_id', sa.Uuid(), nullable=False, comment='劳动合同 ID（逻辑关联，无外键）'),
        sa.Column('kind', sa.String(length=16), nullable=False, comment='通知类型'),
        sa.Column('recipient_name', sa.String(length=64), nullable=True, comment='收件人姓名'),
        sa.Column('recipient_open_id', sa.String(length=64), nullable=True, comment='收件人飞书 open_id'),
        sa.Column('status', sa.String(length=16), nullable=False, comment='结果: sent / failed / skipped'),
        sa.Column('error_message', sa.String(length=255), nullable=True, comment='失败或跳过的原因'),
        sa.Column('created_by_name', sa.String(length=64), nullable=True, comment='触发发送的操作人姓名'),
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('created_by', sa.Uuid(), nullable=True),
        sa.Column('updated_by', sa.Uuid(), nullable=True),
        sa.Column('is_deleted', sa.Boolean(), server_default='false', nullable=False),
        sa.PrimaryKeyConstraint('id'),
        schema=SCHEMA,
    )
    op.create_index(
        'ix_contract_notice_contract', 'contract_notice_logs', ['contract_id'],
        unique=False, schema=SCHEMA,
    )
    op.create_index(
        'ix_contract_notice_created', 'contract_notice_logs', ['created_at'],
        unique=False, schema=SCHEMA,
    )

    op.drop_index('uq_labor_contracts_employee_seq', table_name=TABLE, schema=SCHEMA)
    op.add_column(TABLE, sa.Column(
        'status', sa.String(length=24), server_default='active', nullable=False,
        comment='状态: active/pending_renewal/renewing/superseded/terminated/expired_unrenewed',
    ), schema=SCHEMA)
    for column, length in (
        ('dept_decision', 16), ('dept_decision_by', 64),
        ('approval_mode', 16), ('approval_instance_code', 64),
        ('terminated_reason', 128),
    ):
        op.add_column(TABLE, sa.Column(column, sa.String(length=length), nullable=True), schema=SCHEMA)
    op.add_column(TABLE, sa.Column('approval_attempt', sa.Integer(), server_default='0', nullable=False),
                  schema=SCHEMA)
    for column in ('dept_decision_at', 'stamped_at', 'delivered_at', 'terminated_at'):
        op.add_column(TABLE, sa.Column(column, sa.DateTime(timezone=True), nullable=True), schema=SCHEMA)
    op.add_column(TABLE, sa.Column('departure_record_id', sa.Uuid(), nullable=True), schema=SCHEMA)
    op.create_index(
        'uq_labor_contracts_employee_seq', TABLE, ['employee_number', 'seq_no'],
        unique=True, schema=SCHEMA,
        postgresql_where=sa.text(
            "is_deleted = false AND status NOT IN ('superseded', 'terminated')"
        ),
    )
    op.create_index('ix_labor_contracts_status', TABLE, ['status'], unique=False, schema=SCHEMA)
