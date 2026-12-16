"""hr 转正资料 + 摘除试用期审批流程

转正申请与审批都在飞书里办，平台不再承载试用期审批流程，只留「通知发起转正」
和转正资料归档：

1. 新表 hr.regularization_files：员工转正资料（申请表、评估表、审批单等扫描件），
   一人多份、各自独立，存量员工默认为空
2. 删表 hr.probation_reviews（转正评估记录）、hr.probation_safety_exams（安全考试记录）：
   两张表只服务已摘除的平台审批流程，数据随表删除、不可恢复
   （hr.probation_remind_logs 保留：30 天提醒的去重记录仍在用）
3. 改 4 处列注释，去掉「转正评估第 N 级审批人」的过期字样

注意：
- 本迁移只有 DDL，不写入任何数据；不带外键约束（仓库惯例，BaseModel 的
  created_by/updated_by FK 不落库）
- 不要在模块顶层 import 业务包——空库环境没有 .env，导入链会让迁移图加载失败
- 删表不可逆：部署前备份生产库，并确认没有进行中的平台评估 / 延长待处理
- 不支持降级：两张旧表的数据已删、完整结构也无可回建，downgrade 直接报错，需从备份恢复

Revision ID: 4c92d9a1b959
Revises: 29289506e539
Create Date: 2026-12-14 18:30:52.546033
"""
from collections.abc import Sequence
from typing import Any

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = '4c92d9a1b959'
down_revision: str | None = '29289506e539'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SCHEMA = 'hr'
FILES = 'regularization_files'
DROPPED_TABLES = ('probation_reviews', 'probation_safety_exams')


def _base_columns() -> list[sa.Column[Any]]:
    return [
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('created_by', sa.Uuid(), nullable=True),
        sa.Column('updated_by', sa.Uuid(), nullable=True),
        sa.Column('is_deleted', sa.Boolean(), server_default='false', nullable=False),
    ]


def upgrade() -> None:
    # 1. 转正资料
    op.create_table(
        FILES,
        sa.Column('employee_id', sa.Uuid(), nullable=False, comment='员工档案ID（逻辑关联，无外键）'),
        sa.Column('storage_key', sa.String(length=255), nullable=False, comment='对象存储key'),
        sa.Column('file_name', sa.String(length=255), nullable=False, comment='原始文件名（展示/下载）'),
        sa.Column('content_type', sa.String(length=64), nullable=False, comment='MIME类型'),
        sa.Column('size', sa.Integer(), nullable=False, comment='文件大小（字节）'),
        sa.Column('remark', sa.String(length=512), nullable=True, comment='备注'),
        sa.Column('uploaded_by_name', sa.String(length=64), nullable=True, comment='上传人姓名（落库时冗余，列表展示用）'),
        *_base_columns(),
        sa.PrimaryKeyConstraint('id'),
        schema=SCHEMA,
    )
    op.create_index('ix_regularization_files_employee', FILES, ['employee_id'], unique=False, schema=SCHEMA)

    # 2. 删表（索引随表删除）
    for table in DROPPED_TABLES:
        op.execute(f'DROP TABLE IF EXISTS {SCHEMA}.{table}')

    # 3. 列注释
    op.alter_column('probation_remind_logs', 'remind_type',
                    existing_type=sa.String(length=32),
                    comment='提醒类型: probation_30d 转正前30天',
                    existing_comment='提醒类型: safety_exam_60d满60天安全考试/probation_30d转正前30天',
                    existing_nullable=True,
                    schema=SCHEMA)
    op.alter_column('departments', 'department_manager_name',
                    existing_type=sa.String(length=64),
                    comment='部门负责人',
                    existing_comment='部门负责人（转正审批第二级）',
                    existing_nullable=True,
                    schema=SCHEMA)
    op.alter_column('departments', 'supervising_leader_name',
                    existing_type=sa.String(length=64),
                    comment='分管领导',
                    existing_comment='分管领导（转正审批第三级）',
                    existing_nullable=True,
                    schema=SCHEMA)
    op.alter_column('employees', 'direct_manager_name',
                    existing_type=sa.String(length=64),
                    comment='直属上级姓名',
                    existing_comment='直属上级姓名（转正评估第一级）',
                    existing_nullable=True,
                    schema=SCHEMA)


def downgrade() -> None:
    raise RuntimeError(
        '该迁移不可降级：hr.probation_reviews / hr.probation_safety_exams 及数据已删除，'
        '请从生产库备份恢复；转正资料表与列注释改动也需手工回退'
    )
