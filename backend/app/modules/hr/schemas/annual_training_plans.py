"""年度培训计划请求体：新增 / 修改计划明细。"""

from pydantic import BaseModel


class CreatePlanItemBody(BaseModel):
    month: str | None = None
    content_and_textbook: str | None = None
    target_audience: str | None = None
    position_and_count: str | None = None
    training_method: str | None = None
    assessment_method: str | None = None
    location: str | None = None
    duration_hours: float | None = None
    confirm_date: str | None = None
    notes: str | None = None
    remarks: str | None = None
