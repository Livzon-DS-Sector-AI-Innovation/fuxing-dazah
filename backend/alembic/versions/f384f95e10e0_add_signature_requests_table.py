"""新增在线签字表 signature.signature_requests

平台级在线签字能力（外部签字服务无业务归属、不保证留存）：本表保存业务
关联（business_type/business_id 由各模块自定义）、token 与签署链接、
拉取刷新得到的签署状态与签名证据（PNG、设备结论）。
autogenerate 产物中夹带的 warehouse/equipment 等模块历史漂移（注释、
索引、类型、drop 表）已按惯例剔除，仅保留本表 DDL。
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'f384f95e10e0'
down_revision: str | None = '71a07c45fab3'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # autogenerate 不生成建 schema 语句，空库部署依赖此处显式创建
    op.execute("CREATE SCHEMA IF NOT EXISTS signature")
    op.create_table('signature_requests',
    sa.Column('business_type', sa.String(length=100), nullable=False),
    sa.Column('business_id', sa.String(length=100), nullable=False),
    sa.Column('title', sa.String(length=200), nullable=False),
    sa.Column('signer_name', sa.String(length=100), nullable=False),
    sa.Column('signer_id', sa.String(length=100), nullable=True),
    sa.Column('token', sa.String(length=100), nullable=False),
    sa.Column('sign_url', sa.Text(), nullable=False),
    sa.Column('status', sa.String(length=20), nullable=False),
    sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('signed_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('device_check', sa.String(length=20), nullable=True),
    sa.Column('device_info', postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    sa.Column('signature_png', sa.Text(), nullable=True),
    sa.Column('signature_width', sa.Integer(), nullable=True),
    sa.Column('signature_height', sa.Integer(), nullable=True),
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('created_by', sa.Uuid(), nullable=True),
    sa.Column('updated_by', sa.Uuid(), nullable=True),
    sa.Column('is_deleted', sa.Boolean(), server_default='false', nullable=False),
    sa.CheckConstraint("status IN ('pending', 'signed', 'expired')", name='ck_signature_signature_requests_status'),
    sa.ForeignKeyConstraint(['created_by'], ['identity.users.id'], ),
    sa.ForeignKeyConstraint(['updated_by'], ['identity.users.id'], ),
    sa.PrimaryKeyConstraint('id'),
    schema='signature'
    )
    op.create_index('ix_signature_signature_requests_business', 'signature_requests', ['business_type', 'business_id', 'created_at'], unique=False, schema='signature')
    op.create_index('uq_signature_signature_requests_token', 'signature_requests', ['token'], unique=True, schema='signature')


def downgrade() -> None:
    op.drop_index('uq_signature_signature_requests_token', table_name='signature_requests', schema='signature')
    op.drop_index('ix_signature_signature_requests_business', table_name='signature_requests', schema='signature')
    op.drop_table('signature_requests', schema='signature')
    op.execute("DROP SCHEMA IF EXISTS signature")
