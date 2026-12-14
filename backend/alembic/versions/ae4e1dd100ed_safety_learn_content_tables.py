"""safety learn content tables

Revision ID: ae4e1dd100ed
Revises: 1e331fbd5ecf
Create Date: 2026-12-14 11:22:46.426766

L1：在线学习的内容三张表——课程（learn_courses）、小节（learn_lessons）、
媒体资产（learn_media，含处理状态机与认领租约）。字段与 models/_learn.py
逐列对应（alembic check 比对列注释）。
"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'ae4e1dd100ed'
down_revision: str | None = '1e331fbd5ecf'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        'learn_courses',
        sa.Column('title', sa.String(length=128), nullable=False, comment='课程名称'),
        sa.Column('level_tag', sa.String(length=16), nullable=False, comment='级次标签（company/department/team/common）'),
        sa.Column('is_required', sa.Boolean(), server_default='false', nullable=False, comment='必修（true）或选修（false）'),
        sa.Column('description', sa.Text(), nullable=True, comment='简介'),
        sa.Column('status', sa.String(length=16), server_default='draft', nullable=False, comment='课程状态（draft/published/unpublished）'),
        sa.Column('published_at', sa.DateTime(timezone=True), nullable=True, comment='最近一次发布时间'),
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('created_by', sa.Uuid(), nullable=True),
        sa.Column('updated_by', sa.Uuid(), nullable=True),
        sa.Column('is_deleted', sa.Boolean(), server_default='false', nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.ForeignKeyConstraint(['created_by'], ['identity.users.id']),
        sa.ForeignKeyConstraint(['updated_by'], ['identity.users.id']),
        schema='safety',
    )
    op.create_index('ix_safety_learn_courses_status', 'learn_courses', ['status'], schema='safety')
    op.create_index('ix_safety_learn_courses_level_tag', 'learn_courses', ['level_tag'], schema='safety')

    op.create_table(
        'learn_lessons',
        sa.Column('course_id', sa.Uuid(), nullable=False, comment='所属课程（learn_courses.id，不建外键）'),
        sa.Column('title', sa.String(length=128), nullable=False, comment='小节标题'),
        sa.Column('lesson_type', sa.String(length=8), nullable=False, comment='小节类型（video/doc）'),
        sa.Column('media_id', sa.Uuid(), nullable=True, comment='挂的媒体（learn_media.id，不建外键；发布前必须已挂）'),
        sa.Column('version', sa.Integer(), server_default='1', nullable=False, comment='小节版本号：换媒体加一（L2 据此要求重学），改标题不加'),
        sa.Column('position', sa.Integer(), server_default='1', nullable=False, comment='同课程内的顺序（1 递增）'),
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('created_by', sa.Uuid(), nullable=True),
        sa.Column('updated_by', sa.Uuid(), nullable=True),
        sa.Column('is_deleted', sa.Boolean(), server_default='false', nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.ForeignKeyConstraint(['created_by'], ['identity.users.id']),
        sa.ForeignKeyConstraint(['updated_by'], ['identity.users.id']),
        schema='safety',
    )
    op.create_index('ix_safety_learn_lessons_course_id', 'learn_lessons', ['course_id'], schema='safety')

    op.create_table(
        'learn_media',
        sa.Column('media_type', sa.String(length=8), nullable=False, comment='媒体类型（video/doc）'),
        sa.Column('original_filename', sa.String(length=255), nullable=False, comment='原文件名（safe_filename 后）'),
        sa.Column('extension', sa.String(length=8), nullable=False, comment='扩展名（mp4/mov/pdf/jpg/jpeg/png）'),
        sa.Column('content_type', sa.String(length=64), nullable=False, comment='入库 MIME（白名单映射，浏览器值不作依据）'),
        sa.Column('size_bytes', sa.BigInteger(), nullable=False, comment='实际字节数（读到的，非声明值）'),
        sa.Column('sha256', sa.String(length=64), nullable=False, comment='原文件 SHA-256（边读边算）'),
        sa.Column('original_key', sa.String(length=255), nullable=False, comment='原片存储键 learn/{媒体id}/original.{ext}'),
        sa.Column('processed_key', sa.String(length=255), nullable=True, comment='成品存储键 learn/{媒体id}/video.mp4；未转码时指向原片键'),
        sa.Column('processed_sha256', sa.String(length=64), nullable=True, comment='成品 SHA-256（取流 ETag 用）'),
        sa.Column('cover_key', sa.String(length=255), nullable=True, comment='封面存储键 learn/{媒体id}/cover.jpg'),
        sa.Column('cover_sha256', sa.String(length=64), nullable=True, comment='封面 SHA-256（取流 ETag 用）'),
        sa.Column('duration_seconds', sa.Float(), nullable=True, comment='视频时长（秒）'),
        sa.Column('width', sa.Integer(), nullable=True, comment='视频或图片宽（像素）'),
        sa.Column('height', sa.Integer(), nullable=True, comment='视频或图片高（像素）'),
        sa.Column('page_count', sa.Integer(), nullable=True, comment='PDF 页数'),
        sa.Column('status', sa.String(length=16), server_default='uploading', nullable=False, comment='处理状态（uploading/pending/processing/ready/untranscoded/failed）'),
        sa.Column('attempts', sa.Integer(), server_default='0', nullable=False, comment='已尝试次数（上限 3，用尽标失败）'),
        sa.Column('next_attempt_at', sa.DateTime(timezone=True), nullable=True, comment='下次尝试时间（失败退避）'),
        sa.Column('last_error', sa.String(length=512), nullable=True, comment='最近一次错误摘要（不记整段输出）'),
        sa.Column('claim_token', sa.String(length=36), nullable=True, comment='处理认领号（认领时写入）'),
        sa.Column('lease_expires_at', sa.DateTime(timezone=True), nullable=True, comment='认领租约到期时间（超时视为进程被杀）'),
        sa.Column('processed_at', sa.DateTime(timezone=True), nullable=True, comment='处理完成时间'),
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('created_by', sa.Uuid(), nullable=True),
        sa.Column('updated_by', sa.Uuid(), nullable=True),
        sa.Column('is_deleted', sa.Boolean(), server_default='false', nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.ForeignKeyConstraint(['created_by'], ['identity.users.id']),
        sa.ForeignKeyConstraint(['updated_by'], ['identity.users.id']),
        schema='safety',
    )
    op.create_index('ix_safety_learn_media_status', 'learn_media', ['status'], schema='safety')


def downgrade() -> None:
    op.drop_index('ix_safety_learn_media_status', table_name='learn_media', schema='safety')
    op.drop_table('learn_media', schema='safety')
    op.drop_index('ix_safety_learn_lessons_course_id', table_name='learn_lessons', schema='safety')
    op.drop_table('learn_lessons', schema='safety')
    op.drop_index('ix_safety_learn_courses_level_tag', table_name='learn_courses', schema='safety')
    op.drop_index('ix_safety_learn_courses_status', table_name='learn_courses', schema='safety')
    op.drop_table('learn_courses', schema='safety')
