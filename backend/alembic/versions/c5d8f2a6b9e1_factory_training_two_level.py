"""厂级培训两级化：部门培训人员表加安全员 + 厂级培训批次/二级转训记录两张新表

部门培训人员表（dept_training_personnel）：department_head/level1_trainer
放宽到 256（允许多人逗号分隔）、新增 safety_officer（安全员，此前只在
safety 模块硬编码字典里，年度培训域没有）。

厂级培训（factory_training_batches / factory_training_dept_records）：
一级培训批次（含名单快照）+ 各部门二级转训记录（名单附件 + 参训名单）。

Revision ID: c5d8f2a6b9e1
Revises: 4f52ed01548f
Create Date: 2026-12-02 10:00:00.000000
"""
import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'c5d8f2a6b9e1'
down_revision: str | None = '4f52ed01548f'
branch_labels: str | None = None
depends_on: str | None = None


def _base_columns() -> list[sa.Column]:
    """BaseModel 公共列（与 ORM 定义一致）。"""
    return [
        sa.Column('id', sa.Uuid(), primary_key=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column(
            'created_by', sa.Uuid(),
            sa.ForeignKey('identity.users.id', ondelete='SET NULL'),
            nullable=True,
        ),
        sa.Column(
            'updated_by', sa.Uuid(),
            sa.ForeignKey('identity.users.id', ondelete='SET NULL'),
            nullable=True,
        ),
        sa.Column('is_deleted', sa.Boolean(), server_default='false', nullable=False),
    ]


def upgrade() -> None:
    # ── 部门培训人员表：放宽两列 + 新增安全员 ──
    op.alter_column(
        'dept_training_personnel', 'department_head',
        existing_type=sa.String(length=64), type_=sa.String(length=256),
        comment='部门负责人（逗号分隔多人）', schema='hr',
    )
    op.alter_column(
        'dept_training_personnel', 'level1_trainer',
        existing_type=sa.String(length=64), type_=sa.String(length=256),
        comment='一级培训师（逗号分隔多人）', schema='hr',
    )
    op.add_column(
        'dept_training_personnel',
        sa.Column('safety_officer', sa.String(length=256), nullable=True,
                  comment='安全员（逗号分隔多人）'),
        schema='hr',
    )

    # ── 厂级培训批次 ──
    op.create_table(
        'factory_training_batches',
        *_base_columns(),
        sa.Column('year', sa.Integer(), nullable=False, comment='年度'),
        sa.Column('subject', sa.String(length=256), nullable=False, comment='培训主题'),
        sa.Column('initiator_department', sa.String(length=128), nullable=False, comment='发起（主办）部门'),
        sa.Column('level1_date', sa.Date(), nullable=True, comment='一级培训日期'),
        sa.Column('level1_all_departments', sa.JSON(), nullable=True,
                  comment='全员参加一级培训的部门（HR 发起时手动勾选）'),
        sa.Column('level1_roster', sa.JSON(), nullable=True,
                  comment='一级名单快照 [{employee_number,name,department,roles,reasons}]'),
        sa.Column('level1_meta', sa.JSON(), nullable=True,
                  comment='快照元信息 {warnings:[], dept_plan:{}, computed_at}'),
        sa.Column('level1_extras', sa.JSON(), nullable=True,
                  comment='手动补充的一级人员 [{employee_number,name}]'),
        sa.Column('status', sa.String(length=16), server_default='进行中', nullable=False,
                  comment='进行中/已完成'),
        sa.Column('remark', sa.String(length=512), nullable=True, comment='备注'),
        schema='hr',
    )
    op.create_index('ix_factory_batch_year', 'factory_training_batches', ['year'], schema='hr')
    op.create_index('ix_factory_batch_status', 'factory_training_batches', ['status'], schema='hr')

    # ── 厂级二级培训（部门转训）记录 ──
    op.create_table(
        'factory_training_dept_records',
        *_base_columns(),
        sa.Column('batch_id', sa.String(length=36), nullable=False, comment='厂级培训批次 ID'),
        sa.Column('department', sa.String(length=128), nullable=False, comment='转训部门'),
        sa.Column('trainer_employee_number', sa.String(length=32), nullable=True,
                  comment='转训人工号（默认该部门一级培训师）'),
        sa.Column('trainer_name', sa.String(length=64), nullable=True, comment='转训人姓名'),
        sa.Column('training_date', sa.Date(), nullable=True, comment='二级转训日期'),
        sa.Column('attachment_key', sa.String(length=255), nullable=True, comment='名单附件对象存储 key'),
        sa.Column('attachment_name', sa.String(length=255), nullable=True, comment='名单附件文件名'),
        sa.Column('attachment_content_type', sa.String(length=100), nullable=True, comment='附件 MIME'),
        sa.Column('attachment_size', sa.Integer(), nullable=True, comment='附件大小（字节）'),
        sa.Column('trainees', sa.JSON(), nullable=True,
                  comment='二级参训名单 [{employee_number,name}]（已按工号去重、剔除一级人员）'),
        sa.Column('status', sa.String(length=16), server_default='待转训', nullable=False,
                  comment='待转训/已完成'),
        sa.Column('ledgers_written_at', sa.DateTime(timezone=True), nullable=True,
                  comment='最近一次写入培训台账时间'),
        sa.UniqueConstraint('batch_id', 'department', name='uq_factory_rec_batch_dept'),
        schema='hr',
    )
    op.create_index('ix_factory_rec_batch', 'factory_training_dept_records', ['batch_id'], schema='hr')
    op.create_index('ix_factory_rec_department', 'factory_training_dept_records', ['department'], schema='hr')
    op.create_index('ix_factory_rec_status', 'factory_training_dept_records', ['status'], schema='hr')


def downgrade() -> None:
    op.drop_index('ix_factory_rec_status', table_name='factory_training_dept_records', schema='hr')
    op.drop_index('ix_factory_rec_department', table_name='factory_training_dept_records', schema='hr')
    op.drop_index('ix_factory_rec_batch', table_name='factory_training_dept_records', schema='hr')
    op.drop_table('factory_training_dept_records', schema='hr')

    op.drop_index('ix_factory_batch_status', table_name='factory_training_batches', schema='hr')
    op.drop_index('ix_factory_batch_year', table_name='factory_training_batches', schema='hr')
    op.drop_table('factory_training_batches', schema='hr')

    op.drop_column('dept_training_personnel', 'safety_officer', schema='hr')
    op.alter_column(
        'dept_training_personnel', 'level1_trainer',
        existing_type=sa.String(length=256), type_=sa.String(length=64),
        comment='一级培训师', schema='hr',
    )
    op.alter_column(
        'dept_training_personnel', 'department_head',
        existing_type=sa.String(length=256), type_=sa.String(length=64),
        comment='部门负责人', schema='hr',
    )
