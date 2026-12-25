"""qa document structured data and coa spec link

标准文件台账「AI 导入」：文件版本挂一份按文件类型提取的结构化数据（JSONB，
带类型标识与结构版本号，全部字段可空）；客户标准可指定依据的质量标准台账
文件（逻辑引用，空=按编号段自动匹配）。

Revision ID: f22d75b4dfe5
Revises: 96e090e2b722
Create Date: 2026-12-23 18:39:18.811015
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = 'f22d75b4dfe5'
down_revision: Union[str, None] = '96e090e2b722'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('document_versions', sa.Column('structured_data', postgresql.JSONB(astext_type=sa.Text()), nullable=True, comment='AI 导入并经人工确认的结构化数据（按文件类型分派：kind/schema_version/数据/提取元信息）；未导入为空'), schema='qa')
    op.add_column('coa_standards', sa.Column('spec_document_id', sa.Uuid(), nullable=True, comment='依据的质量标准文件（逻辑引用 qa.documents.id）；空=按编号段自动匹配'), schema='qa')


def downgrade() -> None:
    op.drop_column('coa_standards', 'spec_document_id', schema='qa')
    op.drop_column('document_versions', 'structured_data', schema='qa')
