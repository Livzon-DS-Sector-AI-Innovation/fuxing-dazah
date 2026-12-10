"""多部门访问授权请求模型。"""

from uuid import UUID

from pydantic import BaseModel


class UserDepartmentAccessCreate(BaseModel):
    user_id: UUID
    department: str
