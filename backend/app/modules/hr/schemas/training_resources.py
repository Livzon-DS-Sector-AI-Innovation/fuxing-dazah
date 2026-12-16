"""培训基础资料的请求体模型（岗位培训内容、内训师、部门培训人员）。"""

from datetime import date

from pydantic import BaseModel


class PositionTrainingCreate(BaseModel):
    department: str
    position_name: str
    training_category: str
    sop_number: str | None = None
    file_name: str


class TrainerCreate(BaseModel):
    name: str
    department: str | None = None
    trainable_departments: str | None = None
    qualification_scope: str | None = None
    certification_date: date | None = None
    confirmation_date: date | None = None
    confirmation_reminder: date | None = None
    is_level1: str | None = None
    admin: str | None = None
    remarks: str | None = None
    period: str | None = None


class DeptTrainingPersonnelCreateBody(BaseModel):
    display_department: str
    variety: str | None = None
    department: str
    training_admin: str | None = None
    department_head: str | None = None
    safety_officer: str | None = None
    level1_trainer: str | None = None
