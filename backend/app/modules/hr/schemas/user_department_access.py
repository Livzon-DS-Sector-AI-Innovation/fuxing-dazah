"""多部门访问授权请求模型。"""

from uuid import UUID

from pydantic import BaseModel


class UserDepartmentAccessCreate(BaseModel):
    user_id: UUID
    department: str
    # 可管理内容：不传或空 = 全部内容
    scopes: list[str] | None = None


class UserDepartmentAccessUpdate(BaseModel):
    scopes: list[str] | None = None
