"""试卷的请求体模型（保存试卷入参）。"""

from typing import Any

from pydantic import BaseModel


class SaveExamPaperRequest(BaseModel):
    subject: str
    department: str | None = None
    training_date: str | None = None
    training_method: str | None = None
    questions: dict[str, Any] | None = None
    full_score: int = 100
    pass_line: int = 80
    choice_count: int = 0
    true_false_count: int = 0
    multi_choice_count: int = 0
    fill_blank_count: int = 0
