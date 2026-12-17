"""多部门访问授权请求模型。"""

from uuid import UUID

from pydantic import BaseModel


class UserDepartmentAccessCreate(BaseModel):
    user_id: UUID
    department: str
    # 可管理内容：不传或空 = 全部内容
    scopes: list[str] | None = None
    # 品种限定：不传或空 = 不限定；非空 = 该部门只能看到/操作这些品种关联的人员
    varieties: list[str] | None = None
    # 指定人员（工号）：不传或空 = 没有；非空 = 这些人在本授权下恒可见
    employee_numbers: list[str] | None = None


class UserDepartmentAccessUpdate(BaseModel):
    scopes: list[str] | None = None
    varieties: list[str] | None = None
    employee_numbers: list[str] | None = None
