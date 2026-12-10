"""员工自定义分类的请求体模型。"""

from typing import Any

from pydantic import BaseModel


class EmployeeClassificationCreate(BaseModel):
    """新增分类的请求体。"""

    name: str = ""


class EmployeeClassificationRename(BaseModel):
    """修改分类名称的请求体。"""

    name: str = ""


class EmployeeClassificationRemoveMembers(BaseModel):
    """批量移除分类人员的请求体（工号列表原样交给业务层清洗）。"""

    employee_numbers: list[Any] = []
