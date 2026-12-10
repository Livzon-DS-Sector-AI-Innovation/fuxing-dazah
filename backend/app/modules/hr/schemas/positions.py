"""职位（编制）请求模型。"""

from pydantic import BaseModel


class PositionCreate(BaseModel):
    department: str
    name: str
    headcount: int | None = None


class PositionHeadcountUpdate(BaseModel):
    headcount: int | None = None
