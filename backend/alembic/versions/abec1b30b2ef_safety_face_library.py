"""safety face library

员工人脸照片库（照片存数据库）＋底照来源标记：
- 新表 safety.learn_face_library：工号一人一条活行（部分唯一索引），照片字节
  直接存库（BYTEA），带版本号与上传时间；外部系统经开放上传接口维护，
  上传即接管这个人的核验底照（photo_source=library）。
- learn_face_profiles 加 photo_source / source_ref 两列：底照来源（selfie 自主
  注册 / library 照片库照片）与来源照片库行 id，存量行回填 selfie。

Revision ID: abec1b30b2ef
Revises: f2a04c8b91e7
Create Date: 2026-12-21
"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'abec1b30b2ef'
down_revision: str | None = 'f2a04c8b91e7'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        'learn_face_library',
        sa.Column('employee_no', sa.String(length=32), nullable=False, comment='工号（HR 口径）'),
        sa.Column('employee_name', sa.String(length=64), nullable=False, comment='姓名（上传时快照）'),
        sa.Column('version', sa.Integer(), server_default='1', nullable=False, comment='版本号：同一工号每次上传自增（旧行软删留档）'),
        sa.Column('content_type', sa.String(length=32), nullable=False, comment='照片类型（image/jpeg / image/png）'),
        sa.Column('photo_data', sa.LargeBinary(), nullable=False, comment='照片原始字节（存数据库）'),
        sa.Column('photo_sha256', sa.String(length=64), nullable=False, comment='照片字节的 SHA-256 校验值'),
        sa.Column('size_bytes', sa.Integer(), nullable=False, comment='照片字节数'),
        sa.Column('source', sa.String(length=64), nullable=True, comment='来源标识（上传方自报，如 hr_sync / 人事系统）'),
        sa.Column('note', sa.String(length=255), nullable=True, comment='备注'),
        sa.Column('uploaded_at', sa.DateTime(timezone=True), nullable=False, comment='最近一次上传（生效）时间'),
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
        'uq_safety_learn_face_library_employee',
        'learn_face_library',
        ['employee_no'],
        unique=True,
        schema='safety',
        postgresql_where=sa.text('is_deleted = false'),
    )
    op.create_index(
        'ix_safety_learn_face_library_employee_no',
        'learn_face_library',
        ['employee_no'],
        unique=False,
        schema='safety',
    )
    op.add_column(
        'learn_face_profiles',
        sa.Column('photo_source', sa.String(length=16), server_default='selfie', nullable=False, comment='底照来源（selfie 自主注册 / library 员工照片库）'),
        schema='safety',
    )
    op.add_column(
        'learn_face_profiles',
        sa.Column('source_ref', sa.String(length=64), nullable=True, comment='来源标识（照片库来源时为照片库行 id；本人注册为空）'),
        schema='safety',
    )


def downgrade() -> None:
    op.drop_column('learn_face_profiles', 'source_ref', schema='safety')
    op.drop_column('learn_face_profiles', 'photo_source', schema='safety')
    op.drop_index('ix_safety_learn_face_library_employee_no', table_name='learn_face_library', schema='safety')
    op.drop_index('uq_safety_learn_face_library_employee', table_name='learn_face_library', schema='safety')
    op.drop_table('learn_face_library', schema='safety')
