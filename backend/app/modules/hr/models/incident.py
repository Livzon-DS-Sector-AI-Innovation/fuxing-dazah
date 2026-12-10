"""工伤/劳动纠纷台账 ORM 模型。"""

from sqlalchemy import Index, String
from sqlalchemy.orm import Mapped, mapped_column

from app.shared.base_model import BaseModel


class HrIncidentRecord(BaseModel):
    """工伤/劳动纠纷台账（人力看板用工风险指标数据源）。"""

    __tablename__ = "hr_incident_records"
    __table_args__ = (
        Index("ix_hr_incident_type", "incident_type"),
        Index("ix_hr_incident_occurred_date", "occurred_date"),
        {"schema": "hr"},
    )

    incident_type: Mapped[str] = mapped_column(
        String(32), nullable=False, comment="work_injury 工伤 / labor_dispute 劳动纠纷"
    )
    employee_name: Mapped[str | None] = mapped_column(
        String(64), nullable=True, comment="当事人姓名"
    )
    employee_number: Mapped[str | None] = mapped_column(
        String(64), nullable=True, comment="当事人工号"
    )
    department: Mapped[str | None] = mapped_column(
        String(128), nullable=True, comment="所属部门"
    )
    occurred_date: Mapped[str | None] = mapped_column(
        String(32), nullable=True, comment="发生日期 YYYY-MM-DD"
    )
    description: Mapped[str | None] = mapped_column(
        String(500), nullable=True, comment="情况描述"
    )
    status: Mapped[str] = mapped_column(
        String(32), default="processing", server_default="processing",
        comment="processing 处理中 / closed 已结案"
    )
    remark: Mapped[str | None] = mapped_column(String(200), nullable=True, comment="备注")
