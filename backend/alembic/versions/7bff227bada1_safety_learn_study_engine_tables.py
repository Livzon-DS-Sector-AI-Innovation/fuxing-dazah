"""safety learn study engine tables

Revision ID: 7bff227bada1
Revises: b765093657e6
Create Date: 2026-12-14 16:54:50.661001

L2：学习与计时引擎的五张表——学习任务（learn_assignments，带档案两列）、
小节进度（learn_lesson_progress）、学习会话（learn_sessions）、事件
（learn_events，只追加）、学习记录（learn_study_records，按日汇总）；
另把 card_deliveries.archive_id 放宽为可空（学习任务卡没有档案也能发）。
字段与 models/_learn.py 逐列对应（alembic check 比对列注释）。
"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = '7bff227bada1'
down_revision: str | None = 'b765093657e6'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        'learn_assignments',
        sa.Column('employee_no', sa.String(length=32), nullable=False, comment='工号（HR 口径）'),
        sa.Column('employee_name', sa.String(length=64), nullable=False, comment='姓名（指派时快照）'),
        sa.Column('department', sa.String(length=128), nullable=True, comment='部门（指派时快照）'),
        sa.Column('recipient_feishu_user_id', sa.String(length=64), nullable=True, comment='收件人飞书账号（发卡用；没有平台账号为空）'),
        sa.Column('course_id', sa.Uuid(), nullable=False, comment='课程（learn_courses.id，不建外键）'),
        sa.Column('course_title', sa.String(length=128), nullable=False, comment='课程名快照'),
        sa.Column('level_tag', sa.String(length=16), nullable=False, comment='课程级次标签快照（company/department/team/common）'),
        sa.Column('is_required', sa.Boolean(), server_default='false', nullable=False, comment='必修（true）或选修快照'),
        sa.Column('archive_id', sa.Uuid(), nullable=True, comment='档案 id（training_archives.id，L3 汇总用；无档案为空）'),
        sa.Column('archive_level', sa.String(length=16), nullable=True, comment='档案上的级次（课程通用时挂档案当前级）'),
        sa.Column('source', sa.String(length=16), server_default='manual', nullable=False, comment='来源（manual 手工指派 / by_level 按级次自动指派，L3 用）'),
        sa.Column('status', sa.String(length=16), server_default='not_started', nullable=False, comment='任务状态（not_started/in_progress/completed/recalled）'),
        sa.Column('deadline_at', sa.DateTime(timezone=True), nullable=True, comment='截止时间（空＝不设限）'),
        sa.Column('started_at', sa.DateTime(timezone=True), nullable=True, comment='首次开会话时间'),
        sa.Column('completed_at', sa.DateTime(timezone=True), nullable=True, comment='完成时间（晚于 deadline 即逾期完成）'),
        sa.Column('card_dedupe_version', sa.Integer(), server_default='1', nullable=False, comment='发卡去重键版次（重发任务卡时 +1）'),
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
    op.create_index('ix_safety_learn_assignments_employee_no', 'learn_assignments', ['employee_no'], schema='safety')
    op.create_index('ix_safety_learn_assignments_course_id', 'learn_assignments', ['course_id'], schema='safety')
    op.create_index('ix_safety_learn_assignments_status', 'learn_assignments', ['status'], schema='safety')

    op.create_table(
        'learn_lesson_progress',
        sa.Column('assignment_id', sa.Uuid(), nullable=False, comment='任务（learn_assignments.id，不建外键）'),
        sa.Column('lesson_id', sa.Uuid(), nullable=False, comment='小节（learn_lessons.id，不建外键）'),
        sa.Column('lesson_version', sa.Integer(), nullable=False, comment='小节版本（进度按版本判定，版本对不上＝没学过）'),
        sa.Column('studied_seconds', sa.Integer(), server_default='0', nullable=False, comment='已记入秒数（随心跳累加）'),
        sa.Column('video_boundary_seconds', sa.Float(), nullable=True, comment='视频已看分界线（秒；回看不重复计）'),
        sa.Column('doc_last_page', sa.Integer(), nullable=True, comment='教材当前读到页'),
        sa.Column('doc_max_page', sa.Integer(), nullable=True, comment='教材读到过的最远页（学完判定用）'),
        sa.Column('completed', sa.Boolean(), server_default='false', nullable=False, comment='是否学完'),
        sa.Column('completed_at', sa.DateTime(timezone=True), nullable=True, comment='学完时间'),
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
    op.create_index(
        'uq_safety_learn_lesson_progress_row',
        'learn_lesson_progress',
        ['assignment_id', 'lesson_id', 'lesson_version'],
        unique=True,
        postgresql_where=sa.text('is_deleted = false'),
        schema='safety',
    )

    op.create_table(
        'learn_sessions',
        sa.Column('assignment_id', sa.Uuid(), nullable=False, comment='任务（learn_assignments.id，不建外键）'),
        sa.Column('lesson_id', sa.Uuid(), nullable=False, comment='小节（learn_lessons.id，不建外键）'),
        sa.Column('lesson_version', sa.Integer(), nullable=False, comment='小节版本'),
        sa.Column('employee_no', sa.String(length=32), nullable=False, comment='工号'),
        sa.Column('session_token', sa.String(length=64), nullable=False, comment='对外会话标识（uuid hex；路由按 token＋工号定位）'),
        sa.Column('started_at', sa.DateTime(timezone=True), nullable=False, comment='开始时间'),
        sa.Column('ended_at', sa.DateTime(timezone=True), nullable=True, comment='结束时间'),
        sa.Column('end_reason', sa.String(length=24), nullable=True, comment='结束原因（normal/preempted/challenge_timeout/recalled；空＝未结束）'),
        sa.Column('last_heartbeat_at', sa.DateTime(timezone=True), nullable=True, comment='最近一次心跳（2 分钟无心跳按已结束处理）'),
        sa.Column('recorded_seconds', sa.Integer(), server_default='0', nullable=False, comment='本次会话累计记入秒数'),
        sa.Column('wall_seconds', sa.Float(), server_default='0', nullable=False, comment='活跃墙钟累计（会话累计≤墙钟×1.05）'),
        sa.Column('video_boundary_seconds', sa.Float(), nullable=True, comment='本次会话推进到的已看分界线'),
        sa.Column('doc_page', sa.Integer(), nullable=True, comment='教材当前页'),
        sa.Column('doc_page_seconds', sa.Float(), server_default='0', nullable=False, comment='当前页已累计的记入秒数（翻页清零；每页 180 秒上限用）'),
        sa.Column('status', sa.String(length=24), server_default='active', nullable=False, comment='会话状态（active/awaiting_challenge/paused/ended）'),
        sa.Column('challenge_type', sa.String(length=8), nullable=True, comment='待验证类型（tap；face L4 接）'),
        sa.Column('challenge_id', sa.Uuid(), nullable=True, comment='待验证 id（发出验证时生成）'),
        sa.Column('challenge_issued_at', sa.DateTime(timezone=True), nullable=True, comment='验证发出时间'),
        sa.Column('challenge_deadline_at', sa.DateTime(timezone=True), nullable=True, comment='验证时限（超时转暂停）'),
        sa.Column('challenge_threshold_seconds', sa.Float(), nullable=True, comment='下次验证的有效时长阈值（间隔 ±25% 随机；开会话/验证通过时重掷）'),
        sa.Column('challenge_progress_seconds', sa.Float(), server_default='0', nullable=False, comment='自上次验证（或会话开始）以来累计的有效时长'),
        sa.Column('challenge_issued', sa.Integer(), server_default='0', nullable=False, comment='点按验证发出次数'),
        sa.Column('challenge_passed', sa.Integer(), server_default='0', nullable=False, comment='点按验证通过次数'),
        sa.Column('challenge_timeout', sa.Integer(), server_default='0', nullable=False, comment='点按验证超时次数'),
        sa.Column('face_issued', sa.Integer(), server_default='0', nullable=False, comment='人脸核验发出次数（L4，本期恒 0）'),
        sa.Column('face_passed', sa.Integer(), server_default='0', nullable=False, comment='人脸核验通过次数（L4，本期恒 0）'),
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
    op.create_index(
        'uq_safety_learn_sessions_token',
        'learn_sessions',
        ['session_token'],
        unique=True,
        postgresql_where=sa.text('is_deleted = false'),
        schema='safety',
    )
    op.create_index('ix_safety_learn_sessions_employee_status', 'learn_sessions', ['employee_no', 'status'], schema='safety')

    op.create_table(
        'learn_events',
        sa.Column('employee_no', sa.String(length=32), nullable=False, comment='工号'),
        sa.Column('assignment_id', sa.Uuid(), nullable=True, comment='任务（可空的系统级事件留空）'),
        sa.Column('lesson_id', sa.Uuid(), nullable=True, comment='小节'),
        sa.Column('session_id', sa.Uuid(), nullable=True, comment='会话'),
        sa.Column('event_type', sa.String(length=32), nullable=False, comment='事件类型'),
        sa.Column('detail', sa.Text(), nullable=True, comment='摘要（JSON 文本，简短，不含敏感内容）'),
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
    op.create_index('ix_safety_learn_events_employee_no', 'learn_events', ['employee_no'], schema='safety')
    op.create_index('ix_safety_learn_events_assignment', 'learn_events', ['assignment_id'], schema='safety')

    op.create_table(
        'learn_study_records',
        sa.Column('employee_no', sa.String(length=32), nullable=False, comment='工号'),
        sa.Column('assignment_id', sa.Uuid(), nullable=False, comment='任务（learn_assignments.id，不建外键）'),
        sa.Column('lesson_id', sa.Uuid(), nullable=False, comment='小节（learn_lessons.id，不建外键）'),
        sa.Column('lesson_version', sa.Integer(), nullable=False, comment='小节版本'),
        sa.Column('study_date', sa.Date(), nullable=False, comment='自然日（APP_TZ 口径）'),
        sa.Column('record_type', sa.String(length=8), server_default='video', nullable=False, comment='类型（video/doc）'),
        sa.Column('recorded_seconds', sa.Integer(), server_default='0', nullable=False, comment='当日该小节累计记入秒数'),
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
    op.create_index(
        'uq_safety_learn_study_records_row',
        'learn_study_records',
        ['employee_no', 'assignment_id', 'lesson_id', 'lesson_version', 'study_date', 'record_type'],
        unique=True,
        postgresql_where=sa.text('is_deleted = false'),
        schema='safety',
    )
    op.create_index(
        'ix_safety_learn_study_records_employee_date',
        'learn_study_records',
        ['employee_no', 'study_date'],
        schema='safety',
    )

    # 学习任务卡没有档案也能发：archive_id 放宽为可空（注释同步 models/_cards.py）
    op.alter_column(
        'card_deliveries',
        'archive_id',
        existing_type=sa.Uuid(),
        nullable=True,
        comment='档案 id（training_archives.id，不建外键；与档案无关的卡为空）',
        schema='safety',
    )


def downgrade() -> None:
    # 撤功能：与档案无关的卡（learn_task）在改回非空约束前先删掉，
    # 否则库里有 archive_id 为空的行会让 SET NOT NULL 失败
    op.execute("DELETE FROM safety.card_deliveries WHERE archive_id IS NULL")
    op.alter_column(
        'card_deliveries',
        'archive_id',
        existing_type=sa.Uuid(),
        nullable=False,
        comment='档案 id（training_archives.id，不建外键）',
        schema='safety',
    )
    op.drop_index('ix_safety_learn_study_records_employee_date', table_name='learn_study_records', schema='safety')
    op.drop_index('uq_safety_learn_study_records_row', table_name='learn_study_records', schema='safety')
    op.drop_table('learn_study_records', schema='safety')
    op.drop_index('ix_safety_learn_events_assignment', table_name='learn_events', schema='safety')
    op.drop_index('ix_safety_learn_events_employee_no', table_name='learn_events', schema='safety')
    op.drop_table('learn_events', schema='safety')
    op.drop_index('ix_safety_learn_sessions_employee_status', table_name='learn_sessions', schema='safety')
    # （challenge_threshold_seconds / challenge_progress_seconds 随整表 drop 删除）
    op.drop_index('uq_safety_learn_sessions_token', table_name='learn_sessions', schema='safety')
    op.drop_table('learn_sessions', schema='safety')
    op.drop_index('uq_safety_learn_lesson_progress_row', table_name='learn_lesson_progress', schema='safety')
    op.drop_table('learn_lesson_progress', schema='safety')
    op.drop_index('ix_safety_learn_assignments_status', table_name='learn_assignments', schema='safety')
    op.drop_index('ix_safety_learn_assignments_course_id', table_name='learn_assignments', schema='safety')
    op.drop_index('ix_safety_learn_assignments_employee_no', table_name='learn_assignments', schema='safety')
    op.drop_table('learn_assignments', schema='safety')
