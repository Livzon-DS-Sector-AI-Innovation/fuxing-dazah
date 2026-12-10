"""员工标签的请求体模型。"""

from pydantic import BaseModel


class EmployeeTagSave(BaseModel):
    """操作员工标签的请求体（action 缺省为 add 打标）。"""

    employee_number: str = ""
    tag_name: str = ""
    action: str = "add"
