"""safety learn face

L4：底照注册与抓拍审计两张新表；学习会话加人脸三列（阈值/进度/本次提交
数），学习任务加异常三列（异常时间/原因/处理时间）。face_issued/face_passed
两列自本期起记实，注释同步去掉「本期恒 0」。

Revision ID: e1bf23211f5a
Revises: 2e1d3518fc7a
Create Date: 2026-12-16 08:41:40.559782
"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'e1bf23211f5a'
down_revision: str | None = '2e1d3518fc7a'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        'learn_face_profiles',
        sa.Column('employee_no', sa.String(length=32), nullable=False, comment='工号（HR 口径）'),
        sa.Column('employee_name', sa.String(length=64), nullable=False, comment='姓名（注册时快照）'),
        sa.Column('consent_version', sa.String(length=32), nullable=False, comment='同意的授权文本版本（face-consent/v1）'),
        sa.Column('consent_sha256', sa.String(length=64), nullable=False, comment='同意文本的 SHA-256（版本＋哈希留痕）'),
        sa.Column('photo_object_key', sa.String(length=128), nullable=False, comment='底照对象键（safety/learn/face/{id}.jpg）'),
        sa.Column('photo_sha256', sa.String(length=64), nullable=False, comment='底照文件 SHA-256'),
        sa.Column(
            'id_check_done', sa.Boolean(), server_default='false', nullable=False,
            comment='注册时是否做了身份证二要素核验（结果不留，号码不落库）',
        ),
        sa.Column('enrolled_at', sa.DateTime(timezone=True), nullable=False, comment='注册（生效）时间'),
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
        'uq_safety_learn_face_profiles_employee',
        'learn_face_profiles',
        ['employee_no'],
        unique=True,
        schema='safety',
        postgresql_where=sa.text('is_deleted = false'),
    )
    op.create_table(
        'learn_snapshots',
        sa.Column('employee_no', sa.String(length=32), nullable=False, comment='工号'),
        sa.Column('assignment_id', sa.Uuid(), nullable=True, comment='任务（注册抓拍无任务为空）'),
        sa.Column('lesson_id', sa.Uuid(), nullable=True, comment='小节（注册抓拍无小节为空）'),
        sa.Column('session_id', sa.Uuid(), nullable=True, comment='会话（注册抓拍无会话为空）'),
        sa.Column('challenge_id', sa.Uuid(), nullable=True, comment='本次核验挑战 id（注册为空）'),
        sa.Column('kind', sa.String(length=8), nullable=False, comment='类型（enroll 注册 / verify 核验）'),
        sa.Column('result', sa.String(length=16), nullable=False, comment='结果（passed/failed/liveness_failed）'),
        sa.Column('score', sa.Float(), nullable=True, comment='比对相似度分（0–100；活体不过/注册无分为空）'),
        sa.Column('object_key', sa.String(length=128), nullable=True, comment='抓拍图对象键（safety/learn/face/…；空＝没有留图）'),
        sa.Column('object_deleted_at', sa.DateTime(timezone=True), nullable=True, comment='对象删除时间（到期清理；空＝对象还在）'),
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
    op.create_index('ix_safety_learn_snapshots_created', 'learn_snapshots', ['created_at'], unique=False, schema='safety')
    op.create_index('ix_safety_learn_snapshots_employee', 'learn_snapshots', ['employee_no'], unique=False, schema='safety')
    op.add_column(
        'learn_assignments',
        sa.Column('abnormal_at', sa.DateTime(timezone=True), nullable=True, comment='标记异常的时间（人脸最终失败/超时暂停时；台账「异常待处理」）'),
        schema='safety',
    )
    op.add_column(
        'learn_assignments',
        sa.Column('abnormal_reason', sa.String(length=64), nullable=True, comment='异常原因（face_failed/face_timeout）；管理员「处理」后落 resolved_at'),
        schema='safety',
    )
    op.add_column(
        'learn_assignments',
        sa.Column('resolved_at', sa.DateTime(timezone=True), nullable=True, comment='异常处理时间（管理员点「处理」）；非空＝异常已处理'),
        schema='safety',
    )
    op.add_column(
        'learn_sessions',
        sa.Column('face_threshold_seconds', sa.Float(), nullable=True, comment='下次人脸核验的有效时长阈值（face_interval_minutes ±25% 随机；开会话/通过后重掷）'),
        schema='safety',
    )
    op.add_column(
        'learn_sessions',
        sa.Column('face_progress_seconds', sa.Float(), server_default='0', nullable=False, comment='自上次人脸核验（或会话开始）累计的有效时长'),
        schema='safety',
    )
    op.add_column(
        'learn_sessions',
        sa.Column('face_attempts', sa.Integer(), server_default='0', nullable=False, comment='本次人脸核验已提交次数（最多 3，用尽转暂停）'),
        schema='safety',
    )
    op.alter_column(
        'learn_sessions', 'face_issued',
        existing_type=sa.Integer(), existing_nullable=False, existing_server_default='0',
        comment='人脸核验发出次数（L4）', schema='safety',
    )
    op.alter_column(
        'learn_sessions', 'face_passed',
        existing_type=sa.Integer(), existing_nullable=False, existing_server_default='0',
        comment='人脸核验通过次数（L4）', schema='safety',
    )


def downgrade() -> None:
    op.alter_column(
        'learn_sessions', 'face_passed',
        existing_type=sa.Integer(), existing_nullable=False, existing_server_default='0',
        comment='人脸核验通过次数（L4，本期恒 0）', schema='safety',
    )
    op.alter_column(
        'learn_sessions', 'face_issued',
        existing_type=sa.Integer(), existing_nullable=False, existing_server_default='0',
        comment='人脸核验发出次数（L4，本期恒 0）', schema='safety',
    )
    op.drop_column('learn_sessions', 'face_attempts', schema='safety')
    op.drop_column('learn_sessions', 'face_progress_seconds', schema='safety')
    op.drop_column('learn_sessions', 'face_threshold_seconds', schema='safety')
    op.drop_column('learn_assignments', 'resolved_at', schema='safety')
    op.drop_column('learn_assignments', 'abnormal_reason', schema='safety')
    op.drop_column('learn_assignments', 'abnormal_at', schema='safety')
    op.drop_index('ix_safety_learn_snapshots_employee', table_name='learn_snapshots', schema='safety')
    op.drop_index('ix_safety_learn_snapshots_created', table_name='learn_snapshots', schema='safety')
    op.drop_table('learn_snapshots', schema='safety')
    op.drop_index('uq_safety_learn_face_profiles_employee', table_name='learn_face_profiles', schema='safety')
    op.drop_table('learn_face_profiles', schema='safety')
