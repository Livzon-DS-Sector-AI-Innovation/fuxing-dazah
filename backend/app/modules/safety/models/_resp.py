"""责任书在线签发模型：模板、签署任务、签署记录与退回留痕。

采集端在飞书侧独立的「责任书签署」Base 上，铁律与三级档案签字表一致：
平台只建行、签后不回写（唯一例外是退回时清签字字段）。取证与固化的
全部结果落在平台端这四张表；人员信息是发起时的快照，事后不追改。
无外键约束（同 ``_sign.py`` 口径）。
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    JSON,
    DateTime,
    Index,
    Integer,
    String,
    Text,
    Uuid,
)
from sqlalchemy import text as sa_text
from sqlalchemy.orm import Mapped, mapped_column

from app.modules.safety.constants import (
    RESP_STATUS_ROW_PENDING,
    RESP_TASK_IN_PROGRESS,
    RESP_TEMPLATE_ACTIVE,
)
from app.shared.base_model import BaseModel

#: 活行唯一（排除软删与已作废：作废记录留档可见，重建的新行不撞键）
_NOT_DELETED_AND_NOT_VOIDED = sa_text("is_deleted = false AND status != '已作废'")


class RespTemplate(BaseModel):
    """责任书模板：同名多版本，上传即算版本号；任务发起时快照版本与哈希。"""

    __tablename__ = "resp_templates"
    __table_args__ = (
        Index("uq_safety_resp_templates_name_version", "name", "version", unique=True),
        {"schema": "safety"},
    )

    name: Mapped[str] = mapped_column(
        String(128), nullable=False, comment="模板名（如「安全生产责任书·一线操作岗」）"
    )
    audience: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="worker",
        server_default="worker",
        comment="适用对象（R1 只用 worker 工人；预留 team_leader/manager）",
    )
    version: Mapped[int] = mapped_column(
        Integer, nullable=False, comment="版本号，同名每次上传自增（从 1 起）"
    )
    storage_key: Mapped[str] = mapped_column(
        String(255), nullable=False, comment="模板 PDF 在平台文件存储里的键"
    )
    sha256: Mapped[str] = mapped_column(
        String(64), nullable=False, comment="模板文件字节的 SHA-256 校验值"
    )
    status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default=RESP_TEMPLATE_ACTIVE,
        server_default=RESP_TEMPLATE_ACTIVE,
        comment="active 启用中（可发起任务）/ retired 停用（历史引用保留）",
    )
    stamp_layout: Mapped[dict[str, Any] | None] = mapped_column(
        JSON,
        nullable=True,
        comment="签署栏盖章坐标 {page,sig:[x,y,w],dept:[x,y],date:[x,y]}（pt，fpdf2 顶部起算）；空＝默认版式（末页底部）",
    )
    remark: Mapped[str | None] = mapped_column(String(255), nullable=True, comment="备注")


class RespTask(BaseModel):
    """一次签署任务：年度批量或入职补签；发起时快照模板版本与哈希。"""

    __tablename__ = "resp_tasks"
    __table_args__ = (
        Index("ix_safety_resp_tasks_year_kind", "year", "kind"),
        Index("ix_safety_resp_tasks_status", "status"),
        {"schema": "safety"},
    )

    title: Mapped[str] = mapped_column(
        String(128), nullable=False, comment="任务名（如「2027 年度安全生产责任书签订」）"
    )
    year: Mapped[int] = mapped_column(Integer, nullable=False, comment="年度（编号前缀与年度任务去重用）")
    template_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), nullable=False, comment="模板 id（resp_templates.id，不建外键）"
    )
    template_version: Mapped[int] = mapped_column(
        Integer, nullable=False, comment="发起时快照的模板版本（模板后续换版不影响本任务）"
    )
    template_sha256: Mapped[str] = mapped_column(
        String(64), nullable=False, comment="发起时快照的模板哈希"
    )
    scope_kind: Mapped[str] = mapped_column(
        String(16), nullable=False, comment="范围类型（all 全员 / departments 按部门）"
    )
    scope_payload: Mapped[dict[str, Any] | None] = mapped_column(
        JSON, nullable=True, comment="范围参数（departments 时为部门名列表）"
    )
    kind: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default=RESP_TASK_IN_PROGRESS,
        server_default=RESP_TASK_IN_PROGRESS,
        comment="annual 年度批量 / onboarding 入职补签（后者按年一条长期滚动）",
    )
    status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default=RESP_TASK_IN_PROGRESS,
        server_default=RESP_TASK_IN_PROGRESS,
        comment="in_progress 进行中 / completed 已完成 / closed 已关闭",
    )
    total_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0", comment="应签人数"
    )
    signed_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0", comment="已取证人数"
    )
    frozen_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0", comment="已固化人数"
    )
    closed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, comment="任务关闭时间"
    )


class RespSignature(BaseModel):
    """一条签署记录：发起即建，取证后补齐签名证据，固化后补齐归档件键。"""

    __tablename__ = "resp_signatures"
    __table_args__ = (
        Index(
            "uq_safety_resp_signatures_task_employee",
            "task_id",
            "employee_no",
            unique=True,
            postgresql_where=_NOT_DELETED_AND_NOT_VOIDED,
        ),
        Index("uq_safety_resp_signatures_resp_no", "resp_no", unique=True),
        Index("ix_safety_resp_signatures_task_status", "task_id", "status"),
        Index("ix_safety_resp_signatures_feishu_user_id", "feishu_user_id"),
        {"schema": "safety"},
    )

    task_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), nullable=False, comment="任务 id（resp_tasks.id，不建外键）"
    )
    employee_no: Mapped[str] = mapped_column(String(32), nullable=False, comment="工号（发起时快照）")
    employee_name: Mapped[str] = mapped_column(String(64), nullable=False, comment="姓名（发起时快照）")
    department: Mapped[str] = mapped_column(String(64), nullable=False, comment="部门（发起时快照，调岗不追改）")
    feishu_user_id: Mapped[str] = mapped_column(
        String(128), nullable=False, comment="应签人飞书 user_id（发起时快照）"
    )
    resp_no: Mapped[str] = mapped_column(
        String(32), nullable=False, comment="责任书编号 RZS-{年}-{6位序号}，全局唯一"
    )
    bitable_record_id: Mapped[str | None] = mapped_column(
        String(64), nullable=True, comment="签字表行的 record_id（建行成功后写回）"
    )
    attachment_file_token: Mapped[str | None] = mapped_column(
        String(128), nullable=True, comment="行内责任书 PDF 附件的 file_token（建行后写回）"
    )
    attachment_sha256: Mapped[str | None] = mapped_column(
        String(64), nullable=True, comment="平台上传的责任书 PDF 哈希（＝模板哈希，取证时比对行内现值）"
    )
    status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default=RESP_STATUS_ROW_PENDING,
        server_default=RESP_STATUS_ROW_PENDING,
        comment="待建行/待签/已取证/已固化/不一致/已作废",
    )
    signature_file_token: Mapped[str | None] = mapped_column(
        String(128), nullable=True, comment="飞书侧签名附件的 file_token（重签会变，三元组之一）"
    )
    signature_storage_key: Mapped[str | None] = mapped_column(
        String(255), nullable=True, comment="签名图在平台文件存储里的键（原图字节）"
    )
    signature_sha256: Mapped[str | None] = mapped_column(
        String(64), nullable=True, comment="签名图原字节的 SHA-256 校验值"
    )
    signature_size: Mapped[int | None] = mapped_column(Integer, nullable=True, comment="签名图字节数")
    signer_user_id: Mapped[str | None] = mapped_column(
        String(128), nullable=True, comment="实际签字人飞书 user_id（取「修改人」；≠应签人标不一致）"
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
        comment="退回次数（重签通过后不清零，历史见退回记录表）",
    )
    last_returned_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, comment="最近一次退回的时间"
    )
    frozen_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, comment="固化完成的时间"
    )
    frozen_pdf_key: Mapped[str | None] = mapped_column(
        String(255), nullable=True, comment="归档件内容寻址键 resp_archives/{id}/{sha256}.pdf"
    )
    frozen_sha256: Mapped[str | None] = mapped_column(
        String(64), nullable=True, comment="归档件整文件的 SHA-256 校验值"
    )
    freeze_error: Mapped[str | None] = mapped_column(
        Text, nullable=True, comment="最近一次固化的出错信息（空＝正常）"
    )
    card_edition: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default="0",
        comment="签署卡版次（0＝首张；重发/重建后 +1，去重键带它防重）",
    )
    attempts: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default="0",
        comment="建行与授权的重试计数（用尽标异常；传输类失败不计次）",
    )
    error: Mapped[str | None] = mapped_column(
        Text, nullable=True, comment="最近一次建行/授权/取证的出错信息"
    )


class RespReturn(BaseModel):
    """一次退回：判定为输入签字清除签名的那一次，被清除的图与判定依据一并留档。"""

    __tablename__ = "resp_returns"
    __table_args__ = (
        Index("ix_safety_resp_returns_signature_id", "signature_id"),
        {"schema": "safety"},
    )

    signature_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), nullable=False, comment="签署记录 id（resp_signatures.id，不建外键）"
    )
    returned_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, comment="退回发生的时间"
    )
    reason: Mapped[str] = mapped_column(String(255), nullable=False, comment="退回原因（判定为输入签字等）")
    removed_storage_key: Mapped[str | None] = mapped_column(
        String(255), nullable=True, comment="被清除签名图在平台文件存储里的键"
    )
    removed_sha256: Mapped[str | None] = mapped_column(
        String(64), nullable=True, comment="被清除签名图的 SHA-256 校验值"
    )
    features: Mapped[dict[str, Any] | None] = mapped_column(
        JSON, nullable=True, comment="这次判定的特征值快照（判定依据）"
    )
