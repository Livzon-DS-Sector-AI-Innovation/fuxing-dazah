"""试用期转正接口请求模型。"""

from datetime import date
from uuid import UUID

from pydantic import BaseModel, Field

# 「建议延长待HR处理」的处理方式：接口契约的一部分，service 层从这里取用
FINALIZE_ACTION_EXTEND = "extend"
FINALIZE_ACTION_APPROVE = "approve"


class ProbationCreatePayload(BaseModel):
    employee_id: UUID


class FinalizePayload(BaseModel):
    hr_note: str | None = Field(None, max_length=256)
    # 「建议延长待HR处理」必选：extend=按建议延长试用期 / approve=不采纳、按通过生效
    action: str | None = Field(
        None, pattern=f"^({FINALIZE_ACTION_EXTEND}|{FINALIZE_ACTION_APPROVE})$",
        description="处理方式：extend 按建议延长 / approve 按通过生效",
    )


class SafetyExamPayload(BaseModel):
    employee_id: UUID
    exam_date: date = Field(description="考试日期")
    passed: bool = Field(description="是否合格")
    score: float | None = Field(None, ge=0, le=200)
    remark: str | None = Field(None, max_length=256)
