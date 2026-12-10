"""共享题库的请求体模型（加题入参）。"""

from typing import Any

from pydantic import BaseModel


class AddQuestionItems(BaseModel):
    items: list[dict[str, Any]]
    source: str = "手工录入"
