"""试用期提醒记录 ORM 模型。"""

from datetime import datetime
from uuid import UUID

from sqlalchemy import DateTime, Index, String, text
from sqlalchemy.orm import Mapped, mapped_column

from app.shared.base_model import BaseModel


class ProbationRemindLog(BaseModel):
    """试用期节点提醒记录（每员工每类型只提醒一次，防重复轰炸）。"""

    __tablename__ = "probation_remind_logs"
    __table_args__ = (
        Index(
            "uq_prl_once",
            "employee_id", "remind_type",
            unique=True,
            postgresql_where=text("is_deleted = false"),
        ),
        {"schema": "hr"},
    )

    TYPE_PROBATION_30D = "probation_30d"

    employee_id: Mapped[UUID] = mapped_column(nullable=False, comment="员工档案ID")
    remind_type: Mapped[str] = mapped_column(
        String(32), nullable=True,
        comment="提醒类型: probation_30d 转正前30天",
    )
    reminded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, comment="提醒时间")
