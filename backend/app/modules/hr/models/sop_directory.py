"""SOP 目录的表：SOP 主数据、岗位、岗位-文件关联、过时文件库。

SOP 目录由三个基底组成：
- 【SOP目录】= sop_documents：全公司的文件清单，一个编号一行，只由上传目录文件写入；
- 【岗位管理目录】= sop_positions + sop_position_items：各部门的岗位，以及每个岗位要培训的文件；
- 【过时文件库】= sop_obsolete_documents：已作废的编号，上传和存量目录里命中的一律剔除。

与旧的 hr.sop_catalog / hr.position_trainings 是两组表：旧表还在给入职培训供数，这里不动它。
"""

from datetime import date
from uuid import UUID

from sqlalchemy import Date, Index, Integer, String, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from app.shared.base_model import BaseModel


class SopDocument(BaseModel):
    __tablename__ = "sop_documents"
    __table_args__ = (
        Index("ix_sop_documents_number", "sop_number"),
        Index("ix_sop_documents_department", "department"),
        {"schema": "hr"},
    )

    # 编号去掉末尾版本段（SOP.06.4701.003 → SOP.06.4701），过时库按它比对
    sop_number: Mapped[str] = mapped_column(
        String(64), nullable=False, comment="文件编号（不含版本段）"
    )
    file_name: Mapped[str] = mapped_column(
        String(256), nullable=False, comment="文件名称（中文）"
    )
    file_name_en: Mapped[str | None] = mapped_column(
        String(512), comment="文件名称（英文）"
    )
    file_type: Mapped[str | None] = mapped_column(String(16), comment="标准文件 / 记录")
    department: Mapped[str | None] = mapped_column(
        String(128), comment="归属部门（上传时所选）"
    )
    version: Mapped[str | None] = mapped_column(
        String(16), comment="最近一次上传到的版本段"
    )
    effective_date: Mapped[date | None] = mapped_column(Date, comment="生效日期")
    source_file: Mapped[str | None] = mapped_column(
        String(256), comment="最近一次带入它的目录文件名"
    )


class SopPosition(BaseModel):
    __tablename__ = "sop_positions"
    __table_args__ = (
        Index("ix_sop_positions_department", "department"),
        {"schema": "hr"},
    )

    department: Mapped[str] = mapped_column(
        String(128), nullable=False, comment="所属部门"
    )
    name: Mapped[str] = mapped_column(
        String(128), nullable=False, comment="岗位名称（部门内唯一）"
    )
    sort_order: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0", comment="排序"
    )


class SopPositionItem(BaseModel):
    """岗位与文件的关联：一行 = 岗位要培训的一份文件。"""

    __tablename__ = "sop_position_items"
    __table_args__ = (
        Index("ix_sop_position_items_position", "position_id"),
        Index("ix_sop_position_items_document", "sop_document_id"),
        {"schema": "hr"},
    )

    position_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), nullable=False, comment="岗位 ID（逻辑关联，无外键）"
    )
    sop_document_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), nullable=False, comment="SOP 主数据 ID（逻辑关联，无外键）"
    )
    subject: Mapped[str | None] = mapped_column(
        String(128),
        comment="适用对象：目录文件名括号里的最后一段（品种 / 车间）；手工添加的可以为空",
    )
    variant: Mapped[str | None] = mapped_column(
        String(64),
        comment="同一对象多份目录之间的后缀（A线 / REC）；重新上传按「对象 + 后缀」替换",
    )
    source: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default="upload",
        server_default="upload",
        comment="来源：upload=上传目录带入，manual=在岗位上手工添加",
    )
    source_file: Mapped[str | None] = mapped_column(
        String(256), comment="最近一次带入它的目录文件名"
    )
    group_order: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default="0",
        comment="所在分组在岗位内的排序：按分组第一次出现的先后，重新上传不变",
    )
    sort_order: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0", comment="组内排序"
    )
    removed_reason: Mapped[str | None] = mapped_column(
        String(16),
        comment="软删原因：obsolete=因过时剔除（移出过时库时原样恢复）；空=手工移除或随岗位删除",
    )


class SopObsoleteDocument(BaseModel):
    """过时文件库：在这些编号上的文件，上传时跳过、存量目录里剔除。"""

    __tablename__ = "sop_obsolete_documents"
    __table_args__ = (
        Index("ix_sop_obsolete_documents_number", "sop_number"),
        Index("ix_sop_obsolete_documents_department", "department"),
        {"schema": "hr"},
    )

    sop_number: Mapped[str] = mapped_column(
        String(64), nullable=False, comment="文件编号（不含版本段）"
    )
    file_name: Mapped[str | None] = mapped_column(
        String(256), comment="剔除时的文件名称"
    )
    file_name_en: Mapped[str | None] = mapped_column(String(512))
    department: Mapped[str | None] = mapped_column(
        String(128), comment="剔除时的归属部门"
    )
    version: Mapped[str | None] = mapped_column(String(16))
    effective_date: Mapped[date | None] = mapped_column(Date)
    reason: Mapped[str | None] = mapped_column(
        String(256), comment="过时原因（重新上传后不再出现 / 手工填写的说明）"
    )
    source: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default="manual",
        server_default="manual",
        comment="来源：upload=重新上传目录后自动识别，manual=手工登记",
    )
