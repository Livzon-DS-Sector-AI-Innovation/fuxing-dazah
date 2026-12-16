"""SOP 目录的表：SOP 主数据、板块、岗位、岗位-板块关联、过时文件库。

SOP 目录由三个基底组成：
- 【SOP目录】= sop_documents：全公司的文件清单，一个编号一行，只由上传目录文件写入；
- 【文件板块】= sop_sections + sop_section_items：QA 文件目录的收纳单位（管理制度、物料检验、
  发酵生产（一）…），上传时按文件名自动建，每个板块下挂着要培训的文件；
- 【岗位目录】= sop_positions + sop_position_sections：检验员这类真岗位，勾选若干板块，
  岗位的培训文件清单 = 所挂板块文件的并集；
- 【过时文件库】= sop_obsolete_documents：已作废的编号，上传和存量目录里命中的一律剔除。

与旧的 hr.sop_catalog / hr.position_trainings 是两组表：旧表还在给入职培训供数，这里不动它。
"""

from datetime import date
from uuid import UUID

from sqlalchemy import Date, Index, Integer, String, Uuid, text
from sqlalchemy.orm import Mapped, mapped_column

from app.shared.base_model import BaseModel


class SopDocument(BaseModel):
    __tablename__ = "sop_documents"
    __table_args__ = (
        Index("ix_sop_documents_number", "sop_number"),
        Index("ix_sop_documents_department", "department"),
        # 文件编号全局唯一（review 2nd-3）：同迁移 bbb26a6e300d，声明防 autogenerate drop_index
        Index(
            "ix_sop_documents_number_unique", "sop_number",
            unique=True, postgresql_where=text("is_deleted = false"),
        ),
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


class SopSection(BaseModel):
    """文件板块：QA 文件目录的收纳单位（管理制度、物料检验…），上传时自动建。"""

    __tablename__ = "sop_sections"
    __table_args__ = (
        Index("ix_sop_sections_department", "department"),
        # 部门内板块名唯一（review 2nd-3）：部分唯一索引与迁移 bbb26a6e300d 同名同谓词，
        # 声明在模型里，autogenerate 才不会带出 drop_index
        Index(
            "ix_sop_sections_dept_name_unique", "department", "name",
            unique=True, postgresql_where=text("is_deleted = false"),
        ),
        {"schema": "hr"},
    )

    department: Mapped[str] = mapped_column(
        String(128), nullable=False, comment="所属部门"
    )
    name: Mapped[str] = mapped_column(
        String(128), nullable=False, comment="板块名称（部门内唯一）"
    )
    sort_order: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0", comment="排序"
    )


class SopSectionItem(BaseModel):
    """板块与文件的关联：一行 = 板块里要培训的一份文件。"""

    __tablename__ = "sop_section_items"
    __table_args__ = (
        Index("ix_sop_section_items_section", "section_id"),
        Index("ix_sop_section_items_document", "sop_document_id"),
        {"schema": "hr"},
    )

    section_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), nullable=False, comment="板块 ID（逻辑关联，无外键）"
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
        comment="来源：upload=上传目录带入，manual=在板块下手工添加",
    )
    source_file: Mapped[str | None] = mapped_column(
        String(256), comment="最近一次带入它的目录文件名"
    )
    group_order: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default="0",
        comment="所在分组在板块内的排序：按分组第一次出现的先后，重新上传不变",
    )
    sort_order: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0", comment="组内排序"
    )
    removed_reason: Mapped[str | None] = mapped_column(
        String(16),
        comment="软删原因：obsolete=因过时剔除（移出过时库时原样恢复）；空=手工移除或随板块删除",
    )


class SopPosition(BaseModel):
    """岗位：检验员这类真岗位，按部门手工维护；勾选若干板块得到培训文件清单。"""

    __tablename__ = "sop_positions"
    __table_args__ = (
        Index("ix_sop_positions_department", "department"),
        # 部门内岗位名唯一（review 2nd-3）：同迁移 bbb26a6e300d，声明防 autogenerate drop_index
        Index(
            "ix_sop_positions_dept_name_unique", "department", "name",
            unique=True, postgresql_where=text("is_deleted = false"),
        ),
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


class SopPositionSection(BaseModel):
    """岗位与板块的关联：岗位勾选的板块；文件清单 = 所挂板块文件的并集。"""

    __tablename__ = "sop_position_sections"
    __table_args__ = (
        Index("ix_sop_position_sections_position", "position_id"),
        Index("ix_sop_position_sections_section", "section_id"),
        {"schema": "hr"},
    )

    position_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), nullable=False, comment="岗位 ID（逻辑关联，无外键）"
    )
    section_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), nullable=False, comment="板块 ID（逻辑关联，无外键）"
    )
    sort_order: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0", comment="板块在岗位内的排序"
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
