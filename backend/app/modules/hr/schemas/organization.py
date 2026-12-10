"""部门请求/响应模型。"""

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class DepartmentBase(BaseModel):
    name: str = Field(..., max_length=64, description="部门名称")
    code: str = Field(..., max_length=32, description="部门编码")
    description: str | None = Field(default=None, max_length=256, description="部门描述")
    department_manager_name: str | None = Field(default=None, max_length=64, description="部门负责人（转正审批第二级）")
    supervising_leader_name: str | None = Field(default=None, max_length=64, description="分管领导（转正审批第三级）")


class DepartmentCreate(DepartmentBase):
    pass


class DepartmentUpdate(BaseModel):
    name: str | None = Field(default=None, max_length=64)
    code: str | None = Field(default=None, max_length=32)
    description: str | None = Field(default=None, max_length=256)
    department_manager_name: str | None = Field(default=None, max_length=64)
    supervising_leader_name: str | None = Field(default=None, max_length=64)


class DepartmentResponse(DepartmentBase):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    employee_count: int = 0
    created_at: datetime | None = None
    updated_at: datetime | None = None
