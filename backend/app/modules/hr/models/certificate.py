"""员工证件资料 ORM 模型。"""

from datetime import date
from uuid import UUID

from sqlalchemy import Boolean, Date, Index, Integer, String, text
from sqlalchemy.orm import Mapped, mapped_column

from app.shared.base_model import BaseModel


class EmployeeCertificate(BaseModel):
    """员工证件：按员工+类别归档，换证/补交上传新版本（旧版本保留可查）。

    当前版本唯一：部分唯一索引 (employee_id, category) WHERE is_current
    AND NOT is_deleted；上传新版本 = 旧行 is_current=false + 新行 version_no+1。
    原件存对象存储（storage_key），调阅/下载经后端代理并记审计。
    """

    __tablename__ = "employee_certificates"
    __table_args__ = (
        Index("ix_emp_cert_employee", "employee_id"),
        Index("ix_emp_cert_category", "category"),
        Index(
            "uq_emp_cert_current",
            "employee_id", "category",
            unique=True,
            postgresql_where=text("is_current = true AND is_deleted = false"),
        ),
        {"schema": "hr"},
    )

    CATEGORY_ID_CARD = "id_card"
    CATEGORY_GRADUATION = "graduation"
    CATEGORY_PROFESSIONAL = "professional_qualification"
    CATEGORY_SPECIAL_OPERATION = "special_operation"
    CATEGORY_HEALTH = "health"
    CATEGORY_OTHER = "other"
    CATEGORIES = (
        CATEGORY_ID_CARD, CATEGORY_GRADUATION, CATEGORY_PROFESSIONAL,
        CATEGORY_SPECIAL_OPERATION, CATEGORY_HEALTH, CATEGORY_OTHER,
    )
    CATEGORY_LABELS = {
        CATEGORY_ID_CARD: "身份证",
        CATEGORY_GRADUATION: "学历证",
        CATEGORY_PROFESSIONAL: "职业资格证",
        CATEGORY_SPECIAL_OPERATION: "特种作业操作证",
        CATEGORY_HEALTH: "健康证",
        CATEGORY_OTHER: "其他",
    }

    employee_id: Mapped[UUID] = mapped_column(nullable=False, comment="员工档案ID")
    category: Mapped[str] = mapped_column(
        String(32), nullable=False, comment="证件类别（见 CATEGORIES）",
    )
    certificate_name: Mapped[str | None] = mapped_column(
        String(128), nullable=True, comment="证件名称（如：低压电工证）",
    )
    certificate_no: Mapped[str | None] = mapped_column(
        String(64), nullable=True, comment="证件号码（输出时脱敏）",
    )
    issue_date: Mapped[date | None] = mapped_column(Date, nullable=True, comment="发证日期")
    expiry_date: Mapped[date | None] = mapped_column(
        Date, nullable=True, comment="有效期至（长期有效时为空）",
    )
    is_permanent: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false", comment="长期有效",
    )
    version_no: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default="1",
        comment="版本号（同员工同类别递增，1 为首版）",
    )
    is_current: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true", comment="是否当前版本",
    )
    storage_key: Mapped[str] = mapped_column(String(256), nullable=False, comment="对象存储key")
    filename: Mapped[str] = mapped_column(String(255), nullable=False, comment="原始文件名")
    content_type: Mapped[str] = mapped_column(String(64), nullable=False, comment="MIME类型")
    size: Mapped[int] = mapped_column(Integer, nullable=False, comment="文件大小（字节）")
    remark: Mapped[str | None] = mapped_column(String(512), nullable=True, comment="备注")


class CertificateRequirement(BaseModel):
    """应交证件配置：按适用范围维护清单，供缺件标注（待补交）计算。

    缺件 = 应交（applies_to=all ∪ 重点岗位追加 key_position）− 已交
    （该员工该类别存在 is_current 证件）。
    """

    __tablename__ = "certificate_requirements"
    __table_args__ = (
        Index(
            "uq_cert_req_active",
            "category", "applies_to",
            unique=True,
            postgresql_where=text("is_deleted = false"),
        ),
        {"schema": "hr"},
    )

    APPLIES_ALL = "all"
    APPLIES_KEY_POSITION = "key_position"

    category: Mapped[str] = mapped_column(String(32), nullable=False, comment="证件类别")
    applies_to: Mapped[str] = mapped_column(
        String(16), nullable=False,
        comment="适用范围: all全员必交/key_position仅重点岗位追加",
    )
