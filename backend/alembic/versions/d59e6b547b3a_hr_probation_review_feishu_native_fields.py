"""hr 转正评估：员工飞书原生发起流程字段

Revision ID: d59e6b547b3a
Revises: e6a1b3c8d2f4
Create Date: 2026-12-02 15:53:14.468036
"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'd59e6b547b3a'
down_revision: str | None = 'e6a1b3c8d2f4'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # 飞书原生发起的评估不经过平台三级卡片：直属上级字段不再必填（留空由列表兜底展示）
    op.alter_column('probation_reviews', 'direct_manager_name',
                    existing_type=sa.String(length=64), nullable=True, schema='hr')
    op.alter_column('probation_reviews', 'direct_manager_open_id',
                    existing_type=sa.String(length=64), nullable=True, schema='hr')
    op.add_column('probation_reviews', sa.Column(
        'source', sa.String(length=16), nullable=False, server_default='platform',
        comment='流程来源: platform 平台三级卡片 / feishu 员工飞书原生审批发起',
    ), schema='hr')
    op.add_column('probation_reviews', sa.Column(
        'feishu_instance_code', sa.String(length=64), nullable=True,
        comment='飞书原生审批实例码（source=feishu）',
    ), schema='hr')
    op.add_column('probation_reviews', sa.Column(
        'current_node', sa.String(length=64), nullable=True,
        comment='飞书审批当前节点名（approval_task 事件同步）',
    ), schema='hr')
    op.add_column('probation_reviews', sa.Column(
        'employee_summary', sa.Text(), nullable=True, comment='员工个人总结（飞书表单回读）',
    ), schema='hr')
    op.add_column('probation_reviews', sa.Column(
        'safety_exam_note', sa.String(length=256), nullable=True,
        comment='安全考试情况（飞书表单回读，重点岗位跟进用）',
    ), schema='hr')
    op.add_column('probation_reviews', sa.Column(
        'extend_requested', sa.Boolean(), nullable=False, server_default='false',
        comment='部门经理建议延长试用期（并行补充卡片，不阻塞飞书审批）',
    ), schema='hr')
    op.add_column('probation_reviews', sa.Column(
        'extend_card_sent', sa.Boolean(), nullable=False, server_default='false',
        comment='延长建议卡片已私发（approval_task 事件重复到达防重发）',
    ), schema='hr')
    op.add_column('probation_reviews', sa.Column(
        'extend_to', sa.Date(), nullable=True, comment='建议延长至',
    ), schema='hr')
    op.add_column('probation_reviews', sa.Column(
        'extend_by', sa.String(length=64), nullable=True, comment='延长建议人（部门经理）',
    ), schema='hr')
    op.add_column('probation_reviews', sa.Column(
        'extend_at', sa.DateTime(timezone=True), nullable=True, comment='延长建议提交时间',
    ), schema='hr')


def downgrade() -> None:
    for col in (
        'source', 'feishu_instance_code', 'current_node', 'employee_summary', 'safety_exam_note',
        'extend_requested', 'extend_card_sent', 'extend_to', 'extend_by', 'extend_at',
    ):
        op.drop_column('probation_reviews', col, schema='hr')
    op.alter_column('probation_reviews', 'direct_manager_name',
                    existing_type=sa.String(length=64), nullable=False, schema='hr')
    op.alter_column('probation_reviews', 'direct_manager_open_id',
                    existing_type=sa.String(length=64), nullable=False, schema='hr')
