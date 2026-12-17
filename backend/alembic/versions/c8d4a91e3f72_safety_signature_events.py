"""safety signature events

归档固化（签字事件链）：新表 safety.signature_events，只追加的 SHA-256 哈希
链（签字观测 / 归档冻结 / 每日时间戳锚定）。seq 用 PG identity 保证链序；
表上建 BEFORE UPDATE/DELETE 触发器，任何改删直接报错——链只许 append。

Revision ID: c8d4a91e3f72
Revises: e1bf23211f5a
Create Date: 2026-12-16
"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'c8d4a91e3f72'
down_revision: str | None = 'e1bf23211f5a'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_APPEND_ONLY_TRIGGER = """
CREATE FUNCTION safety.reject_signature_event_mutation() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'safety.signature_events is append-only (%)', TG_OP;
END;
$$;

CREATE TRIGGER trg_safety_signature_events_append_only
BEFORE UPDATE OR DELETE ON safety.signature_events
FOR EACH ROW EXECUTE FUNCTION safety.reject_signature_event_mutation();
"""

_DROP_APPEND_ONLY_TRIGGER = """
DROP TRIGGER IF EXISTS trg_safety_signature_events_append_only ON safety.signature_events;
DROP FUNCTION IF EXISTS safety.reject_signature_event_mutation();
"""


def upgrade() -> None:
    op.create_table(
        'signature_events',
        sa.Column(
            'seq', sa.BigInteger(), sa.Identity(), nullable=False,
            comment='链序（PG identity 单调递增；验证时按它从头走到尾）',
        ),
        sa.Column(
            'event_type', sa.String(length=32), nullable=False,
            comment='事件类型（signature_observed 签字观测 / archive_frozen 归档冻结 / day_anchored 每日锚定）',
        ),
        sa.Column(
            'archive_id', sa.Uuid(), nullable=True,
            comment='档案 id（training_archives.id，不建外键；锚定事件为空）',
        ),
        sa.Column(
            'prev_hash', sa.String(length=64), nullable=False,
            comment='上一行的 row_hash（创世行用全零）',
        ),
        sa.Column(
            'row_hash', sa.String(length=64), nullable=False,
            comment='本行哈希＝SHA-256(prev_hash|event_type|规范 payload)',
        ),
        sa.Column(
            'payload', sa.JSON(), nullable=False,
            comment='事件内容（验证时按同一规范序列化重算 row_hash）',
        ),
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
        'uq_safety_signature_events_seq',
        'signature_events',
        ['seq'],
        unique=True,
        schema='safety',
    )
    op.create_index(
        'uq_safety_signature_events_row_hash',
        'signature_events',
        ['row_hash'],
        unique=True,
        schema='safety',
    )
    op.create_index(
        'ix_safety_signature_events_archive_id',
        'signature_events',
        ['archive_id'],
        unique=False,
        schema='safety',
    )
    op.execute(_APPEND_ONLY_TRIGGER)


def downgrade() -> None:
    op.execute(_DROP_APPEND_ONLY_TRIGGER)
    op.drop_index('ix_safety_signature_events_archive_id', table_name='signature_events', schema='safety')
    op.drop_index('uq_safety_signature_events_row_hash', table_name='signature_events', schema='safety')
    op.drop_index('uq_safety_signature_events_seq', table_name='signature_events', schema='safety')
    op.drop_table('signature_events', schema='safety')
