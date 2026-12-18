"""岗位目录清单的表：一个岗位一份清单（表头）+ 清单明细。

岗位目录里岗位勾选板块得到文件并集，那是「板块决定」的只读清单；这里的清单是培训管理员
自己维护的一份：第一次按板块并集带出，保存后归岗位自己，可自由增删改排序，导出
「员工培训目录清单」（TEM.01.1106.003）。不参与入职培训取数（入职培训仍按板块并集）。
"""

from uuid import UUID

from sqlalchemy import Index, Integer, String, Uuid, text
from sqlalchemy.orm import Mapped, mapped_column

from app.shared.base_model import BaseModel


class SopPositionCatalog(BaseModel):
    """岗位目录清单：一个岗位一份，只存表头信息；明细见 sop_position_catalog_items。

    行存在（未软删）= 这个岗位的清单保存过，哪怕明细是空的——空清单也是培训管理员保存的
    结果，不能再拿板块并集的草稿去顶替。
    """

    __tablename__ = "sop_position_catalogs"
    __table_args__ = (
        # 一个岗位只有一份有效清单（部分唯一索引，软删的不占位）
        Index(
            "ix_sop_position_catalogs_position_unique", "position_id",
            unique=True, postgresql_where=text("is_deleted = false"),
        ),
        {"schema": "hr"},
    )

    position_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), nullable=False, comment="岗位 ID（逻辑关联，无外键）"
    )
    training_category: Mapped[str | None] = mapped_column(
        String(128), comment="培训类别（导出表头，培训管理员手填）"
    )
    # 乐观版本（review 2nd-1）：每次保存显式 +1。不用 updated_at 当版本——它靠 onupdate，
    # 只改明细、表头字段没变时不发 UPDATE，版本会原地不动（时钟精度也撑不住高频保存）
    version: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default="1", comment="乐观版本：每次保存 +1"
    )


class SopPositionCatalogItem(BaseModel):
    """岗位目录清单明细：一行 = 清单里的一份培训文件，保存后可自由增删改。"""

    __tablename__ = "sop_position_catalog_items"
    __table_args__ = (
        Index("ix_sop_position_catalog_items_catalog", "catalog_id"),
        {"schema": "hr"},
    )

    catalog_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), nullable=False, comment="清单 ID（逻辑关联，无外键）"
    )
    sop_document_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True), comment="SOP 主数据 ID（逻辑关联）；手填的行为空"
    )
    sop_number: Mapped[str] = mapped_column(
        String(64), nullable=False, default="", server_default="",
        comment="文件编号（导出「文件编号」列）",
    )
    file_name: Mapped[str] = mapped_column(
        String(256), nullable=False, comment="文件名称（导出「培训内容/文件名称」列）"
    )
    section_name: Mapped[str | None] = mapped_column(
        String(128), comment="从板块带出时所在的板块名；目录挑选、手填的为空"
    )
    source: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default="section",
        server_default="section",
        comment="来源：section=从板块带出，catalog=从 SOP 目录挑选，manual=手填",
    )
    sort_order: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0", comment="清单内顺序"
    )
