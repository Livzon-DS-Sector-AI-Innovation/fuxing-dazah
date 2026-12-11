"""培训台账请求体：批量保存考核成绩。"""

from pydantic import BaseModel


class BatchScoreUpdate(BaseModel):
    id: str
    assessment_result: str


class BatchScoreRequest(BaseModel):
    records: list[BatchScoreUpdate]
