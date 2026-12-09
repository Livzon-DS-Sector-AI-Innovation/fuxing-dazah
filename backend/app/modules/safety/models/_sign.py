"""签字存证模型：每个签字点一行签字记录，每次退回一行退回记录。

签字表在飞书侧是「平台只建行、不回写」，取证的全部结果落在平台端这两张表：
签名图（文件存储）、签字人账号与姓名、签字时间（取「最后更新时间」）、
退回历史（被清除的输入签字图同样留存）。无外键约束。
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Index,
    Integer,
    String,
    Text,
    Uuid,
)
from sqlalchemy import text as sa_text
from sqlalchemy.orm import Mapped, mapped_column

from app.modules.safety.constants import SIGN_ROW_PENDING
from app.shared.base_model import BaseModel

#: 活行唯一（排除软删与已作废：作废记录留档可见，重建的新行不撞键）
NOT_DELETED_AND_NOT_VOIDED = sa_text("is_deleted = false AND status != '已作废'")


class SignRecord(BaseModel):
    """一个签字点的存证：开启签字点即建行，取证后补齐签名图与签字人；换人作废另建。"""

    __tablename__ = "sign_records"
    __table_args__ = (
        Index(
            "uq_safety_sign_records_archive_level_role",
            "archive_id",
            "level_code",
            "sign_role",
            unique=True,
            postgresql_where=NOT_DELETED_AND_NOT_VOIDED,
        ),
        Index("ix_safety_sign_records_archive_id", "archive_id"),
        {"schema": "safety"},
    )

    archive_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        nullable=False,
        comment="档案 id（training_archives.id，不建外键）",
    )
    level_code: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        comment="级次（company/department/team；上岗证签字点用 work_cert）",
    )
    sign_role: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        comment="签字角色面（educatee 受教育人/educator 教育人/manager 部门经理）",
    )
    signee_name: Mapped[str | None] = mapped_column(
        String(64), nullable=True, comment="应签人姓名（开启签字点时的快照，事后不追改）"
    )
    signee_feishu_user_id: Mapped[str | None] = mapped_column(
        String(128),
        nullable=True,
        comment="应签人飞书 user_id（开启签字点时的快照，事后不追改）",
    )
    bitable_record_id: Mapped[str | None] = mapped_column(
        String(64), nullable=True, comment="签字表行的 record_id（建行成功后写回）"
    )
    status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default=SIGN_ROW_PENDING,
        server_default=SIGN_ROW_PENDING,
        comment="签字记录状态（待建行/待签/已取证/不一致/已作废）",
    )
    row_built_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, comment="签字表建行成功的时间"
    )
    granted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, comment="应签人授权成功的时间"
    )
    card_edition: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default="0",
        comment="签字卡版次（0＝首张；重发/重建后 +1，去重键带它防重）",
    )
    file_token: Mapped[str | None] = mapped_column(
        String(128), nullable=True, comment="飞书侧签名附件的 file_token（取证时读回）"
    )
    storage_key: Mapped[str | None] = mapped_column(
        String(255), nullable=True, comment="签名图在平台文件存储里的键（原图字节）"
    )
    sha256: Mapped[str | None] = mapped_column(
        String(64), nullable=True, comment="签名图原字节的 SHA-256 校验值"
    )
    file_size: Mapped[int | None] = mapped_column(
        Integer, nullable=True, comment="签名图字节数"
    )
    signer_user_id: Mapped[str | None] = mapped_column(
        String(128), nullable=True, comment="实际签字人飞书 user_id（取「修改人」）"
    )
    signer_name: Mapped[str | None] = mapped_column(
        String(64), nullable=True, comment="实际签字人姓名（修改人对象带回）"
    )
    signed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, comment="签字时间（取签字表「最后更新时间」）"
    )
    captured_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, comment="平台取证完成的时间"
    )
    return_count: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default="0",
        comment="连续退回次数（重签通过后不清零，历史见退回记录表）",
    )
    last_returned_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, comment="最近一次退回的时间"
    )
    uncertain: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default="false",
        comment="判定不确定（落在手写与输入签字阈值之间，按手写放行，待安环科复核）",
    )
    features: Mapped[dict[str, Any] | None] = mapped_column(
        JSON, nullable=True, comment="最近一次判定的特征值快照（笔画宽度/墨迹像素数）"
    )
    error: Mapped[str | None] = mapped_column(
        Text, nullable=True, comment="最近一次建行/授权/取证的出错信息"
    )
    attempts: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default="0",
        comment="建行与授权的重试计数（用尽标异常；传输类失败不计次）",
    )


class SignatureReturn(BaseModel):
    """一次退回：判定为输入签字清除签名的那一次，被清除的图与判定依据一并留档。"""

    __tablename__ = "signature_returns"
    __table_args__ = (
        Index("ix_safety_signature_returns_sign_record_id", "sign_record_id"),
        {"schema": "safety"},
    )

    sign_record_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        nullable=False,
        comment="签字记录 id（sign_records.id，不建外键）",
    )
    returned_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, comment="退回发生的时间"
    )
    reason: Mapped[str] = mapped_column(
        String(255), nullable=False, comment="退回原因（判定为输入签字等）"
    )
    removed_storage_key: Mapped[str | None] = mapped_column(
        String(255), nullable=True, comment="被清除签名图在平台文件存储里的键"
    )
    removed_sha256: Mapped[str | None] = mapped_column(
        String(64), nullable=True, comment="被清除签名图的 SHA-256 校验值"
    )
    features: Mapped[dict[str, Any] | None] = mapped_column(
        JSON, nullable=True, comment="这次判定的特征值快照（判定依据）"
    )
