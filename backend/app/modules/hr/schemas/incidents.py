"""工伤/劳动纠纷台账的请求体模型。"""

from pydantic import BaseModel, Field


class IncidentCreate(BaseModel):
    incident_type: str = Field(..., description="work_injury 工伤 / labor_dispute 劳动纠纷")
    employee_name: str | None = None
    employee_number: str | None = None
    department: str | None = None
    occurred_date: str | None = None
    description: str | None = None
    status: str = "processing"
    remark: str | None = None


class IncidentUpdate(BaseModel):
    employee_name: str | None = None
    employee_number: str | None = None
    department: str | None = None
    occurred_date: str | None = None
    description: str | None = None
    status: str | None = None
    remark: str | None = None
