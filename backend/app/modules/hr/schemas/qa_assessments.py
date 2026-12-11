"""问答考核场次的请求体模型（创建场次、保存成绩）。"""

from typing import Any

from pydantic import BaseModel, Field


class QaAssessmentCreateBody(BaseModel):
    subject: str
    department: str | None = None
    training_date: str | None = None
    training_method: str | None = None
    assessment_method: str | None = "问答"
    trainer: str | None = None
    questions: list[dict[str, Any]] | None = None
    question_count: int = 0
    full_score: int = 100
    excellent_line: int = 90
    pass_line: int = 80
    trainee_names: list[str] = []
    # 培训对象全文：厂级一级培训建场次时记下，之后导出问答记录表/评估表照这句写（四份材料同一句）
    trainee_target: str | None = Field(None, max_length=512)


class QaScoreSaveBody(BaseModel):
    assessed_date: str | None = None
    scores: list[dict[str, Any]] = []
