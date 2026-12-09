"""safety: 签字记录与退回记录表，档案补归档操作人

本迁移做两件事：
1. 在 safety schema 下新建 sign_records（每个签字点一行：开启签字点即建行，取证后
   补齐签名图与签字人；(档案,级次,签字角色) 活行唯一，软删安全）与
   signature_returns（每次退回一行：被清除的输入签字图与判定依据留档）；
2. training_archives 补归档操作人两列（archived_by_name / archived_by_user_id）——
   批准上岗日期与归档时间 M1 已预留，操作人当时没留。

Revision ID: b0ea6ce98811
Revises: e5bfc33c5520
Create Date: 2026-12-08 17:22:41
"""

from collections.abc import Sequence
from typing import Any

import sqlalchemy as sa

from alembic import op

revision: str = "b0ea6ce98811"
down_revision: str | None = "e5bfc33c5520"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SCHEMA = "safety"


def _base_columns() -> list[sa.Column[Any]]:
    """BaseModel 自带的列：主键、时间戳、软删除、创建人与更新人。"""
    return [
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("created_by", sa.Uuid(), nullable=True),
        sa.Column("updated_by", sa.Uuid(), nullable=True),
        sa.Column("is_deleted", sa.Boolean(), server_default="false", nullable=False),
    ]


def _base_constraints() -> list[sa.Constraint]:
    return [
        sa.ForeignKeyConstraint(["created_by"], ["identity.users.id"]),
        sa.ForeignKeyConstraint(["updated_by"], ["identity.users.id"]),
    ]


def _sign_record_columns() -> list[sa.Column[Any]]:
    return [
        sa.Column(
            "archive_id",
            sa.Uuid(),
            nullable=False,
            comment="档案 id（training_archives.id，不建外键）",
        ),
        sa.Column(
            "level_code",
            sa.String(length=16),
            nullable=False,
            comment="级次（company/department/team；上岗证签字点用 work_cert）",
        ),
        sa.Column(
            "sign_role",
            sa.String(length=16),
            nullable=False,
            comment="签字角色面（educatee 受教育人/educator 教育人/manager 部门经理）",
        ),
        sa.Column(
            "signee_name",
            sa.String(length=64),
            nullable=True,
            comment="应签人姓名（开启签字点时的快照，事后不追改）",
        ),
        sa.Column(
            "signee_feishu_user_id",
            sa.String(length=128),
            nullable=True,
            comment="应签人飞书 user_id（开启签字点时的快照，事后不追改）",
        ),
        sa.Column(
            "bitable_record_id",
            sa.String(length=64),
            nullable=True,
            comment="签字表行的 record_id（建行成功后写回）",
        ),
        sa.Column(
            "status",
            sa.String(length=16),
            nullable=False,
            server_default="待建行",
            comment="签字记录状态（待建行/待签/已取证/不一致/已作废）",
        ),
        sa.Column(
            "row_built_at",
            sa.DateTime(timezone=True),
            nullable=True,
            comment="签字表建行成功的时间",
        ),
        sa.Column(
            "granted_at",
            sa.DateTime(timezone=True),
            nullable=True,
            comment="应签人授权成功的时间",
        ),
        sa.Column(
            "card_edition",
            sa.Integer(),
            nullable=False,
            server_default="0",
            comment="签字卡版次（0＝首张；重发/重建后 +1，去重键带它防重）",
        ),
        sa.Column(
            "file_token",
            sa.String(length=128),
            nullable=True,
            comment="飞书侧签名附件的 file_token（取证时读回）",
        ),
        sa.Column(
            "storage_key",
            sa.String(length=255),
            nullable=True,
            comment="签名图在平台文件存储里的键（原图字节）",
        ),
        sa.Column(
            "sha256",
            sa.String(length=64),
            nullable=True,
            comment="签名图原字节的 SHA-256 校验值",
        ),
        sa.Column("file_size", sa.Integer(), nullable=True, comment="签名图字节数"),
        sa.Column(
            "signer_user_id",
            sa.String(length=128),
            nullable=True,
            comment="实际签字人飞书 user_id（取「修改人」）",
        ),
        sa.Column(
            "signer_name",
            sa.String(length=64),
            nullable=True,
            comment="实际签字人姓名（修改人对象带回）",
        ),
        sa.Column(
            "signed_at",
            sa.DateTime(timezone=True),
            nullable=True,
            comment="签字时间（取签字表「最后更新时间」）",
        ),
        sa.Column(
            "captured_at",
            sa.DateTime(timezone=True),
            nullable=True,
            comment="平台取证完成的时间",
        ),
        sa.Column(
            "return_count",
            sa.Integer(),
            nullable=False,
            server_default="0",
            comment="连续退回次数（重签通过后不清零，历史见退回记录表）",
        ),
        sa.Column(
            "last_returned_at",
            sa.DateTime(timezone=True),
            nullable=True,
            comment="最近一次退回的时间",
        ),
        sa.Column(
            "uncertain",
            sa.Boolean(),
            nullable=False,
            server_default="false",
            comment="判定不确定（落在手写与输入签字阈值之间，按手写放行，待安环科复核）",
        ),
        sa.Column(
            "features",
            sa.JSON(),
            nullable=True,
            comment="最近一次判定的特征值快照（笔画宽度/墨迹像素数）",
        ),
        sa.Column(
            "error",
            sa.Text(),
            nullable=True,
            comment="最近一次建行/授权/取证的出错信息",
        ),
        sa.Column(
            "attempts",
            sa.Integer(),
            nullable=False,
            server_default="0",
            comment="建行与授权的重试计数（用尽标异常；传输类失败不计次）",
        ),
    ]


def _signature_return_columns() -> list[sa.Column[Any]]:
    return [
        sa.Column(
            "sign_record_id",
            sa.Uuid(),
            nullable=False,
            comment="签字记录 id（sign_records.id，不建外键）",
        ),
        sa.Column(
            "returned_at",
            sa.DateTime(timezone=True),
            nullable=False,
            comment="退回发生的时间",
        ),
        sa.Column(
            "reason",
            sa.String(length=255),
            nullable=False,
            comment="退回原因（判定为输入签字等）",
        ),
        sa.Column(
            "removed_storage_key",
            sa.String(length=255),
            nullable=True,
            comment="被清除签名图在平台文件存储里的键",
        ),
        sa.Column(
            "removed_sha256",
            sa.String(length=64),
            nullable=True,
            comment="被清除签名图的 SHA-256 校验值",
        ),
        sa.Column(
            "features",
            sa.JSON(),
            nullable=True,
            comment="这次判定的特征值快照（判定依据）",
        ),
    ]


def upgrade() -> None:
    op.create_table(
        "sign_records",
        *_base_columns(),
        *_base_constraints(),
        *_sign_record_columns(),
        sa.PrimaryKeyConstraint("id"),
        schema=SCHEMA,
    )
    op.create_index(
        "ix_safety_sign_records_archive_id",
        "sign_records",
        ["archive_id"],
        unique=False,
        schema=SCHEMA,
    )
    op.create_index(
        "uq_safety_sign_records_archive_level_role",
        "sign_records",
        ["archive_id", "level_code", "sign_role"],
        unique=True,
        schema=SCHEMA,
        postgresql_where=sa.text("is_deleted = false AND status != '已作废'"),
    )

    op.create_table(
        "signature_returns",
        *_base_columns(),
        *_base_constraints(),
        *_signature_return_columns(),
        sa.PrimaryKeyConstraint("id"),
        schema=SCHEMA,
    )
    op.create_index(
        "ix_safety_signature_returns_sign_record_id",
        "signature_returns",
        ["sign_record_id"],
        unique=False,
        schema=SCHEMA,
    )

    # 归档操作人（批准上岗日期与归档时间 M1 已预留）
    op.add_column(
        "training_archives",
        sa.Column(
            "archived_by_name",
            sa.String(length=64),
            nullable=True,
            comment="归档操作人姓名（终审卡确认人）",
        ),
        schema=SCHEMA,
    )
    op.add_column(
        "training_archives",
        sa.Column(
            "archived_by_user_id",
            sa.String(length=128),
            nullable=True,
            comment="归档操作人飞书 user_id（终审卡确认人）",
        ),
        schema=SCHEMA,
    )


def downgrade() -> None:
    op.drop_column("training_archives", "archived_by_user_id", schema=SCHEMA)
    op.drop_column("training_archives", "archived_by_name", schema=SCHEMA)
    op.drop_index(
        "ix_safety_signature_returns_sign_record_id",
        table_name="signature_returns",
        schema=SCHEMA,
    )
    op.drop_table("signature_returns", schema=SCHEMA)
    op.drop_index(
        "uq_safety_sign_records_archive_level_role",
        table_name="sign_records",
        schema=SCHEMA,
    )
    op.drop_index(
        "ix_safety_sign_records_archive_id",
        table_name="sign_records",
        schema=SCHEMA,
    )
    op.drop_table("sign_records", schema=SCHEMA)
