"""safety resp tables

责任书在线签发（R1）：新表 safety.resp_templates / resp_tasks /
resp_signatures / resp_returns。采集端在独立飞书 Base 上（平台只建行
不回写），取证与固化的结果落在平台端这四张表。人员信息是发起时的
快照；签署记录 (任务, 工号) 活行唯一（排除软删与已作废），责任书编号
全局唯一。哈希链复用现有 signature_events（本迁移不加新表不加触发器）。

Revision ID: f2a04c8b91e7
Revises: c8d4a91e3f72
Create Date: 2026-12-21
"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'f2a04c8b91e7'
down_revision: str | None = 'c8d4a91e3f72'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

#: 活行唯一（排除软删与已作废：作废记录留档可见，重建的新行不撞键）
_NOT_DELETED_AND_NOT_VOIDED = sa.text("is_deleted = false AND status != '已作废'")


def upgrade() -> None:
    op.create_table(
        'resp_templates',
        sa.Column('name', sa.String(length=128), nullable=False, comment='模板名（如「安全生产责任书·一线操作岗」）'),
        sa.Column('audience', sa.String(length=32), nullable=False, server_default='worker', comment='适用对象（R1 只用 worker；预留 team_leader/manager）'),
        sa.Column('version', sa.Integer(), nullable=False, comment='版本号，同名每次上传自增（从 1 起）'),
        sa.Column('storage_key', sa.String(length=255), nullable=False, comment='模板 PDF 在平台文件存储里的键'),
        sa.Column('sha256', sa.String(length=64), nullable=False, comment='模板文件字节的 SHA-256 校验值'),
        sa.Column('status', sa.String(length=16), nullable=False, server_default='active', comment='active 启用中（可发起任务）/ retired 停用（历史引用保留）'),
        sa.Column('remark', sa.String(length=255), nullable=True, comment='备注'),
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('created_by', sa.Uuid(), nullable=True),
        sa.Column('updated_by', sa.Uuid(), nullable=True),
        sa.Column('is_deleted', sa.Boolean(), server_default='false', nullable=False),
        sa.ForeignKeyConstraint(['created_by'], ['identity.users.id']),
        sa.ForeignKeyConstraint(['updated_by'], ['identity.users.id']),
        sa.PrimaryKeyConstraint('id'),
        schema='safety',
    )
    op.create_index(
        'uq_safety_resp_templates_name_version',
        'resp_templates',
        ['name', 'version'],
        unique=True,
        schema='safety',
    )

    op.create_table(
        'resp_tasks',
        sa.Column('title', sa.String(length=128), nullable=False, comment='任务名（如「2027 年度安全生产责任书签订」）'),
        sa.Column('year', sa.Integer(), nullable=False, comment='年度（编号前缀与年度任务去重用）'),
        sa.Column('template_id', sa.Uuid(), nullable=False, comment='模板 id（resp_templates.id，不建外键）'),
        sa.Column('template_version', sa.Integer(), nullable=False, comment='发起时快照的模板版本（模板后续换版不影响本任务）'),
        sa.Column('template_sha256', sa.String(length=64), nullable=False, comment='发起时快照的模板哈希'),
        sa.Column('scope_kind', sa.String(length=16), nullable=False, comment='范围类型（all 全员 / departments 按部门）'),
        sa.Column('scope_payload', sa.JSON(), nullable=True, comment='范围参数（departments 时为部门名列表）'),
        sa.Column('kind', sa.String(length=16), nullable=False, server_default='annual', comment='annual 年度批量 / onboarding 入职补签（按年一条长期滚动）'),
        sa.Column('status', sa.String(length=16), nullable=False, server_default='in_progress', comment='in_progress 进行中 / completed 已完成 / closed 已关闭'),
        sa.Column('total_count', sa.Integer(), nullable=False, server_default='0', comment='应签人数'),
        sa.Column('signed_count', sa.Integer(), nullable=False, server_default='0', comment='已取证人数'),
        sa.Column('frozen_count', sa.Integer(), nullable=False, server_default='0', comment='已固化人数'),
        sa.Column('closed_at', sa.DateTime(timezone=True), nullable=True, comment='任务关闭时间'),
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('created_by', sa.Uuid(), nullable=True),
        sa.Column('updated_by', sa.Uuid(), nullable=True),
        sa.Column('is_deleted', sa.Boolean(), server_default='false', nullable=False),
        sa.ForeignKeyConstraint(['created_by'], ['identity.users.id']),
        sa.ForeignKeyConstraint(['updated_by'], ['identity.users.id']),
        sa.PrimaryKeyConstraint('id'),
        schema='safety',
    )
    op.create_index('ix_safety_resp_tasks_year_kind', 'resp_tasks', ['year', 'kind'], unique=False, schema='safety')
    op.create_index('ix_safety_resp_tasks_status', 'resp_tasks', ['status'], unique=False, schema='safety')

    op.create_table(
        'resp_signatures',
        sa.Column('task_id', sa.Uuid(), nullable=False, comment='任务 id（resp_tasks.id，不建外键）'),
        sa.Column('employee_no', sa.String(length=32), nullable=False, comment='工号（发起时快照）'),
        sa.Column('employee_name', sa.String(length=64), nullable=False, comment='姓名（发起时快照）'),
        sa.Column('department', sa.String(length=64), nullable=False, comment='部门（发起时快照，调岗不追改）'),
        sa.Column('feishu_user_id', sa.String(length=128), nullable=False, comment='应签人飞书 user_id（发起时快照）'),
        sa.Column('resp_no', sa.String(length=32), nullable=False, comment='责任书编号 RZS-{年}-{6位序号}，全局唯一'),
        sa.Column('bitable_record_id', sa.String(length=64), nullable=True, comment='签字表行的 record_id（建行成功后写回）'),
        sa.Column('attachment_file_token', sa.String(length=128), nullable=True, comment='行内责任书 PDF 附件的 file_token（建行后写回）'),
        sa.Column('attachment_sha256', sa.String(length=64), nullable=True, comment='平台上传的责任书 PDF 哈希（＝模板哈希，取证时比对行内现值）'),
        sa.Column('status', sa.String(length=16), nullable=False, server_default='待建行', comment='待建行/待签/已取证/已固化/不一致/已作废'),
        sa.Column('signature_file_token', sa.String(length=128), nullable=True, comment='飞书侧签名附件的 file_token（重签会变，三元组之一）'),
        sa.Column('signature_storage_key', sa.String(length=255), nullable=True, comment='签名图在平台文件存储里的键（原图字节）'),
        sa.Column('signature_sha256', sa.String(length=64), nullable=True, comment='签名图原字节的 SHA-256 校验值'),
        sa.Column('signature_size', sa.Integer(), nullable=True, comment='签名图字节数'),
        sa.Column('signer_user_id', sa.String(length=128), nullable=True, comment='实际签字人飞书 user_id（取「修改人」；≠应签人标不一致）'),
        sa.Column('signer_name', sa.String(length=64), nullable=True, comment='实际签字人姓名（修改人对象带回）'),
        sa.Column('signed_at', sa.DateTime(timezone=True), nullable=True, comment='签字时间（取签字表「最后更新时间」）'),
        sa.Column('captured_at', sa.DateTime(timezone=True), nullable=True, comment='平台取证完成的时间'),
        sa.Column('return_count', sa.Integer(), nullable=False, server_default='0', comment='退回次数（重签通过后不清零，历史见退回记录表）'),
        sa.Column('last_returned_at', sa.DateTime(timezone=True), nullable=True, comment='最近一次退回的时间'),
        sa.Column('frozen_at', sa.DateTime(timezone=True), nullable=True, comment='固化完成的时间'),
        sa.Column('frozen_pdf_key', sa.String(length=255), nullable=True, comment='归档件内容寻址键 resp_archives/{id}/{sha256}.pdf'),
        sa.Column('frozen_sha256', sa.String(length=64), nullable=True, comment='归档件整文件的 SHA-256 校验值'),
        sa.Column('freeze_error', sa.Text(), nullable=True, comment='最近一次固化的出错信息（空＝正常）'),
        sa.Column('card_edition', sa.Integer(), nullable=False, server_default='0', comment='签署卡版次（0＝首张；重发/重建后 +1，去重键带它防重）'),
        sa.Column('attempts', sa.Integer(), nullable=False, server_default='0', comment='建行与授权的重试计数（用尽标异常；传输类失败不计次）'),
        sa.Column('error', sa.Text(), nullable=True, comment='最近一次建行/授权/取证的出错信息'),
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('created_by', sa.Uuid(), nullable=True),
        sa.Column('updated_by', sa.Uuid(), nullable=True),
        sa.Column('is_deleted', sa.Boolean(), server_default='false', nullable=False),
        sa.ForeignKeyConstraint(['created_by'], ['identity.users.id']),
        sa.ForeignKeyConstraint(['updated_by'], ['identity.users.id']),
        sa.PrimaryKeyConstraint('id'),
        schema='safety',
    )
    op.create_index(
        'uq_safety_resp_signatures_task_employee',
        'resp_signatures',
        ['task_id', 'employee_no'],
        unique=True,
        postgresql_where=_NOT_DELETED_AND_NOT_VOIDED,
        schema='safety',
    )
    op.create_index('uq_safety_resp_signatures_resp_no', 'resp_signatures', ['resp_no'], unique=True, schema='safety')
    op.create_index('ix_safety_resp_signatures_task_status', 'resp_signatures', ['task_id', 'status'], unique=False, schema='safety')
    op.create_index('ix_safety_resp_signatures_feishu_user_id', 'resp_signatures', ['feishu_user_id'], unique=False, schema='safety')

    op.create_table(
        'resp_returns',
        sa.Column('signature_id', sa.Uuid(), nullable=False, comment='签署记录 id（resp_signatures.id，不建外键）'),
        sa.Column('returned_at', sa.DateTime(timezone=True), nullable=False, comment='退回发生的时间'),
        sa.Column('reason', sa.String(length=255), nullable=False, comment='退回原因（判定为输入签字等）'),
        sa.Column('removed_storage_key', sa.String(length=255), nullable=True, comment='被清除签名图在平台文件存储里的键'),
        sa.Column('removed_sha256', sa.String(length=64), nullable=True, comment='被清除签名图的 SHA-256 校验值'),
        sa.Column('features', sa.JSON(), nullable=True, comment='这次判定的特征值快照（判定依据）'),
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('created_by', sa.Uuid(), nullable=True),
        sa.Column('updated_by', sa.Uuid(), nullable=True),
        sa.Column('is_deleted', sa.Boolean(), server_default='false', nullable=False),
        sa.ForeignKeyConstraint(['created_by'], ['identity.users.id']),
        sa.ForeignKeyConstraint(['updated_by'], ['identity.users.id']),
        sa.PrimaryKeyConstraint('id'),
        schema='safety',
    )
    op.create_index('ix_safety_resp_returns_signature_id', 'resp_returns', ['signature_id'], unique=False, schema='safety')


def downgrade() -> None:
    op.drop_index('ix_safety_resp_returns_signature_id', table_name='resp_returns', schema='safety')
    op.drop_table('resp_returns', schema='safety')
    op.drop_index('ix_safety_resp_signatures_feishu_user_id', table_name='resp_signatures', schema='safety')
    op.drop_index('ix_safety_resp_signatures_task_status', table_name='resp_signatures', schema='safety')
    op.drop_index('uq_safety_resp_signatures_resp_no', table_name='resp_signatures', schema='safety')
    op.drop_index('uq_safety_resp_signatures_task_employee', table_name='resp_signatures', schema='safety')
    op.drop_table('resp_signatures', schema='safety')
    op.drop_index('ix_safety_resp_tasks_status', table_name='resp_tasks', schema='safety')
    op.drop_index('ix_safety_resp_tasks_year_kind', table_name='resp_tasks', schema='safety')
    op.drop_table('resp_tasks', schema='safety')
    op.drop_index('uq_safety_resp_templates_name_version', table_name='resp_templates', schema='safety')
    op.drop_table('resp_templates', schema='safety')
