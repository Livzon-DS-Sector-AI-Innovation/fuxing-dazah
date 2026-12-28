"""在线签字 ORM 模型（平台级能力，独立 ``signature`` schema）。

外部签字服务只按 token 留存且不保证留存，业务关联与签署证据（签名图、
签署时间、设备结论快照）落本表；``business_type``/``business_id`` 由各业务
模块自定义（逻辑引用，平台不解释，遵循「不加外键约束」的表设计约定）。
"""

import enum
from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, Index, Integer, String, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.shared.base_model import BaseModel


class SignatureStatus(enum.StrEnum):
    """签署状态；signed 的证据（签名图/设备结论）随状态一次性落库。
    signed / expired / revoked 是终态，刷新时不再向签字服务查询。"""

    PENDING = "pending"
    SIGNED = "signed"
    EXPIRED = "expired"
    #: 发起方撤销了签署（签字服务上链接已失效），没签成
    REVOKED = "revoked"


def _status_sql_list() -> str:
    return ", ".join(f"'{member.value}'" for member in SignatureStatus)


class SignatureRequest(BaseModel):
    """一次签字发起：``token`` 是外部服务的查询凭证，``sign_url`` 是发给
    签署人的签署链接原文（存返回值，不按服务 URL 规则拼装）。"""

    __tablename__ = "signature_requests"
    __table_args__ = (
        CheckConstraint(
            f"status IN ({_status_sql_list()})",
            name="ck_signature_signature_requests_status",
        ),
        Index(
            "ix_signature_signature_requests_business",
            "business_type",
            "business_id",
            "created_at",
        ),
        Index("uq_signature_signature_requests_token", "token", unique=True),
        Index("uq_signature_signature_requests_callback_key", "callback_key", unique=True),
        {"schema": "signature"},
    )

    business_type: Mapped[str] = mapped_column(String(100), nullable=False)
    business_id: Mapped[str] = mapped_column(String(100), nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    signer_name: Mapped[str] = mapped_column(String(100), nullable=False)
    signer_id: Mapped[str | None] = mapped_column(String(100), nullable=True)
    token: Mapped[str] = mapped_column(String(100), nullable=False)
    # 回调地址里的路由键（随机生成）：回调请求体里没有 token，按它找到记录再凭 token 查询。
    # None = 签字服务有回调之前发起的，那边没留回调地址
    callback_key: Mapped[str | None] = mapped_column(String(64), nullable=True)
    sign_url: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    signed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # 签署链接被打开的次数与最近一次打开时间（服务端计数）；
    # None = 尚未从服务端刷新到（发起时服务不返回，刷新/降级未触达时保持空）
    opened_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    last_opened_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # 签署时的设备校验结论与设备快照（first_binding/matched/unmatched/unknown）
    device_check: Mapped[str | None] = mapped_column(String(20), nullable=True)
    device_info: Mapped[dict[str, object] | None] = mapped_column(JSONB, nullable=True)
    # 签名图证据（base64 PNG），展示时解码；未签署为 NULL
    signature_png: Mapped[str | None] = mapped_column(Text, nullable=True)
    signature_width: Mapped[int | None] = mapped_column(Integer, nullable=True)
    signature_height: Mapped[int | None] = mapped_column(Integer, nullable=True)
