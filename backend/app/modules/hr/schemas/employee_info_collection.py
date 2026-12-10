"""新员工信息收集请求模型（自 api/employee_info_collection.py 原样搬入）。"""

from uuid import UUID

from pydantic import BaseModel, Field


class InfoCollectionCreatePayload(BaseModel):
    employee_ids: list[UUID] = Field(min_length=1)


class RejectPayload(BaseModel):
    reason: str = Field(min_length=1, max_length=200)
