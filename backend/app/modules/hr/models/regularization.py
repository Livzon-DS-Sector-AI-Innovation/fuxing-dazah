"""转正资料 ORM 模型。"""

from uuid import UUID

from sqlalchemy import Index, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.shared.base_model import BaseModel


class RegularizationFile(BaseModel):
    """员工转正资料：转正申请表、评估表、审批单等文件的电子档案（一人多份，各自独立）。

    转正申请与审批都在飞书里办，平台只做归档：文件存对象存储（storage_key），
    查看 / 下载经后端代理并记审计；删除为软删，存储对象保留。
    """

    __tablename__ = "regularization_files"
    __table_args__ = (
        Index("ix_regularization_files_employee", "employee_id"),
        {"schema": "hr"},
    )

    employee_id: Mapped[UUID] = mapped_column(
        nullable=False, comment="员工档案ID（逻辑关联，无外键）",
    )
    storage_key: Mapped[str] = mapped_column(String(255), nullable=False, comment="对象存储key")
    file_name: Mapped[str] = mapped_column(
        String(255), nullable=False, comment="原始文件名（展示/下载）",
    )
    content_type: Mapped[str] = mapped_column(String(64), nullable=False, comment="MIME类型")
    size: Mapped[int] = mapped_column(Integer, nullable=False, comment="文件大小（字节）")
    remark: Mapped[str | None] = mapped_column(String(512), nullable=True, comment="备注")
    uploaded_by_name: Mapped[str | None] = mapped_column(
        String(64), nullable=True, comment="上传人姓名（落库时冗余，列表展示用）",
    )
