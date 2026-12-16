"""培训台账请求体：批量保存考核成绩、批量删除。"""

from uuid import UUID

from pydantic import BaseModel


class BatchScoreUpdate(BaseModel):
    id: str
    assessment_result: str


class BatchScoreRequest(BaseModel):
    records: list[BatchScoreUpdate]


class BatchDeleteRequest(BaseModel):
    ids: list[UUID]
