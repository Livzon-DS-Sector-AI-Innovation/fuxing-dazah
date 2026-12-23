"""hr 离职管理瘦身：删除离职办结单的两张表，离职台账加签收方式列

2026-12-23 拍板：离职管理只保留飞书同步 + 补开证明，办结单流程（发起 → 审批 → 清退会签 →
体检 → 开证 → 送达 → 办结）整体删除。
1. 删 hr.offboarding_clearance_items、hr.offboarding_cases（连同索引）。表里的办理单与
   清退明细随之删除、不可恢复；降级只恢复空表结构。
2. hr.departure_records 加 cert_sign_channel（签收方式：online 线上签字；空 = 存量）。
   补开证明改走外部签字服务，签名图存在平台的签字记录里，这里只记「怎么签的」。
3. departure_records 上离职证明几列、离职流程单号的注释改成现行口径（与 ORM 一致；
   其中几列库里的注释本来就和 ORM 对不上，一并对齐）。

Revision ID: 13c0652c79f2
Revises: r6f2a9c4d8e1
Create Date: 2026-12-23 12:32:17.541246
"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = '13c0652c79f2'
down_revision: str | None = 'r6f2a9c4d8e1'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SCHEMA = 'hr'

_BASE_COLUMNS = (
    sa.Column('id', sa.Uuid(), autoincrement=False, nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('created_by', sa.Uuid(), nullable=True),
    sa.Column('updated_by', sa.Uuid(), nullable=True),
    sa.Column('is_deleted', sa.Boolean(), server_default='false', nullable=False),
)

# departure_records 上注释要改的列：(列名, 类型, 新注释, 库里现有注释)
_COMMENT_CHANGES = (
    ('cert_issued_at', sa.DateTime(timezone=True),
     '解除劳动关系证明开具时间（发起签署时回写）',
     '解除劳动关系证明开具时间（离职办理流程回写）'),
    ('cert_sign_status', sa.String(16),
     '签收状态: pending 待签署 / signed 已签收 / expired 已过期；空 = 没发起过线上签署',
     '签署状态: pending / signed'),
    ('cert_signed_at', sa.DateTime(timezone=True), '签收时间', '签署时间'),
    ('cert_sign_image', sa.Text(),
     '存量：人事办公室电脑上当面手写签名的图片 base64（线上签署的签名图在平台签字记录里）',
     '手写签名图片 base64'),
    ('cert_sign_name', sa.String(64), '签收人姓名', '签署人确认姓名'),
    ('separation_process_no', sa.String(64),
     '离职流程单号（人工补录）',
     '离职流程单号（人工补录；有离职办结单时以办结单编号为准）'),
)

_NEW_COLUMN = 'cert_sign_channel'


def upgrade() -> None:
    op.add_column(
        'departure_records',
        sa.Column(
            _NEW_COLUMN, sa.String(16), nullable=True,
            comment='签收方式: online 线上签字；空 = 存量（有签名图是当面手写，否则纸质登记）',
        ),
        schema=SCHEMA,
    )
    for name, type_, comment, existing in _COMMENT_CHANGES:
        op.alter_column(
            'departure_records', name, existing_type=type_, existing_nullable=True,
            comment=comment, existing_comment=existing, schema=SCHEMA,
        )
    op.drop_table('offboarding_clearance_items', schema=SCHEMA)
    op.drop_table('offboarding_cases', schema=SCHEMA)


def downgrade() -> None:
    # 只恢复结构：升级时删掉的办理单、清退明细数据找不回来
    op.create_table(
        'offboarding_cases',
        sa.Column('case_no', sa.String(32), nullable=False, comment='申请编号（LB-YYYYMMDD-XXXX）'),
        sa.Column('employee_id', sa.Uuid(), nullable=False, comment='员工档案ID（逻辑关联，无外键）'),
        sa.Column('departure_record_id', sa.Uuid(), nullable=True, comment='关联离职台账记录ID（发起时 upsert 建立，逻辑关联）'),
        sa.Column('employee_number', sa.String(32), nullable=False, comment='工号'),
        sa.Column('name', sa.String(64), nullable=False, comment='姓名'),
        sa.Column('department', sa.String(64), nullable=False, comment='部门'),
        sa.Column('position', sa.String(64), nullable=True, comment='岗位'),
        sa.Column('level', sa.String(32), nullable=True, comment='级别（职级路由快照）'),
        sa.Column('initiator_name', sa.String(64), nullable=True, comment='发起人姓名快照（台账「发起人」列）'),
        sa.Column('offboarding_date', sa.Date(), nullable=False, comment='离职日期'),
        sa.Column('offboarding_type', sa.String(16), nullable=False, server_default='辞职', comment='离职类型: 辞职/辞退/合同到期/退休/其他'),
        sa.Column('reason', sa.String(512), nullable=True, comment='离职原因'),
        sa.Column('employee_category', sa.String(64), nullable=True, comment='用工类型（员工性质快照）'),
        sa.Column('application_submitted', sa.Boolean(), nullable=False, server_default='true', comment='是否递交离职申请'),
        sa.Column('status', sa.String(24), nullable=False, server_default='draft', comment='状态: draft/approving/clearing/cert_issuing/delivering/signed/closed/canceled'),
        sa.Column('approval_track', sa.String(16), nullable=True, comment='审批轨: staff/director（按 level 前缀路由）'),
        sa.Column('approval_attempt', sa.Integer(), nullable=False, server_default='0', comment='审批发起次数'),
        sa.Column('resignation_instance_code', sa.String(64), nullable=True, comment='离职审批飞书实例 Code'),
        sa.Column('resignation_finished_at', sa.DateTime(timezone=True), nullable=True, comment='离职审批办结时间'),
        sa.Column('clearance_instance_code', sa.String(64), nullable=True, comment='清退交接飞书实例 Code'),
        sa.Column('clearance_finished_at', sa.DateTime(timezone=True), nullable=True, comment='清退会签办结时间'),
        sa.Column('clearance_pending', sa.Boolean(), server_default='false', nullable=False, comment='清退交接审批挂起待发起'),
        sa.Column('handover_to', sa.String(length=64), nullable=True, comment='交接人（工作交接承接人）'),
        sa.Column('dept_clerk', sa.String(length=64), nullable=True, comment='部门办事员（确认工作交接事项）'),
        sa.Column('health_check_required', sa.Boolean(), nullable=False, server_default='false', comment='是否需离岗体检'),
        sa.Column('health_check_done', sa.Boolean(), nullable=False, server_default='false', comment='离岗体检已完成登记'),
        sa.Column('health_check_date', sa.Date(), nullable=True, comment='离岗体检完成日期'),
        sa.Column('health_check_file_key', sa.String(256), nullable=True, comment='体检报告对象存储 key'),
        sa.Column('health_check_file_name', sa.String(255), nullable=True, comment='体检报告原始文件名'),
        sa.Column('cert_template', sa.String(16), nullable=True, comment='证明模板'),
        sa.Column('cert_issued_at', sa.DateTime(timezone=True), nullable=True, comment='证明开具时间'),
        sa.Column('cert_storage_key', sa.String(256), nullable=True, comment='证明 PDF 对象存储 key'),
        sa.Column('cert_issued_by', sa.String(64), nullable=True, comment='开具人'),
        sa.Column('mail_recipient', sa.String(128), nullable=True, comment='送达邮箱'),
        sa.Column('mail_sent_at', sa.DateTime(timezone=True), nullable=True, comment='邮件发送时间'),
        sa.Column('mail_status', sa.String(16), nullable=True, comment='邮件状态: sent/failed'),
        sa.Column('sms_phone', sa.String(32), nullable=True, comment='短信接收号码（送达留痕）'),
        sa.Column('sms_status', sa.String(16), nullable=True, comment='短信状态: manual 已人工发送并登记 / sent / failed / not_configured（通道预留）'),
        sa.Column('sms_sent_at', sa.DateTime(timezone=True), nullable=True, comment='短信发送时间（人工登记）'),
        sa.Column('delivery_channel', sa.String(16), nullable=True, comment='签收渠道'),
        sa.Column('paper_signed_at', sa.DateTime(timezone=True), nullable=True, comment='纸质证明当面签收时间'),
        sa.Column('paper_signed_by', sa.String(64), nullable=True, comment='纸质证明签收人（员工本人）'),
        sa.Column('account_deactivated', sa.Boolean(), nullable=False, server_default='false', comment='飞书账号已注销'),
        sa.Column('closed_at', sa.DateTime(timezone=True), nullable=True, comment='办结时间'),
        sa.Column('remark', sa.String(512), nullable=True, comment='备注'),
        *_BASE_COLUMNS,
        sa.PrimaryKeyConstraint('id'),
        schema=SCHEMA,
    )
    op.create_index('uq_offboarding_cases_case_no', 'offboarding_cases', ['case_no'], unique=True, schema=SCHEMA)
    op.create_index('ix_offboarding_cases_employee_id', 'offboarding_cases', ['employee_id'], schema=SCHEMA)
    op.create_index('ix_offboarding_cases_status', 'offboarding_cases', ['status'], schema=SCHEMA)
    op.create_index('ix_offboarding_cases_department', 'offboarding_cases', ['department'], schema=SCHEMA)
    op.create_index('ix_offboarding_cases_offboarding_date', 'offboarding_cases', ['offboarding_date'], schema=SCHEMA)

    op.create_table(
        'offboarding_clearance_items',
        sa.Column('case_id', sa.Uuid(), nullable=False, comment='所属离职办结单ID（逻辑关联）'),
        sa.Column('category', sa.String(16), nullable=False, comment='部门维度: admin/finance/hr/work'),
        sa.Column('item_name', sa.String(64), nullable=False, comment='清退事项'),
        sa.Column('status', sa.String(16), nullable=False, server_default='pending', comment='状态: pending/confirmed/deducted'),
        sa.Column('deduction_amount', sa.Numeric(12, 2), nullable=True, comment='扣款金额'),
        sa.Column('supplement_amount', sa.Numeric(12, 2), nullable=True, comment='补发金额'),
        sa.Column('remark', sa.String(255), nullable=True, comment='备注'),
        sa.Column('confirmed_by', sa.String(64), nullable=True, comment='确认人（经办人姓名）'),
        sa.Column('confirmed_at', sa.DateTime(timezone=True), nullable=True, comment='确认时间'),
        sa.Column('source', sa.String(16), nullable=False, server_default='manual', comment='来源: manual / feishu_form / seed'),
        *_BASE_COLUMNS,
        sa.PrimaryKeyConstraint('id'),
        schema=SCHEMA,
    )
    op.create_index('ix_clearance_items_case', 'offboarding_clearance_items', ['case_id'], schema=SCHEMA)
    op.create_index('ix_clearance_items_category', 'offboarding_clearance_items', ['category'], schema=SCHEMA)

    for name, type_, comment, existing in reversed(_COMMENT_CHANGES):
        op.alter_column(
            'departure_records', name, existing_type=type_, existing_nullable=True,
            comment=existing, existing_comment=comment, schema=SCHEMA,
        )
    op.drop_column('departure_records', _NEW_COLUMN, schema=SCHEMA)
