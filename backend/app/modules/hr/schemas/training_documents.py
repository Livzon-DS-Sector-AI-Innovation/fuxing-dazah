"""培训文档生成路由的请求体模型（入职/新员工培训记录、岗前培训计划、实操考核成绩单）。"""

from typing import Any

from pydantic import BaseModel


class TrainingItem(BaseModel):
    sop_number: str = ""
    file_name: str = ""
    content: str = ""
    method: str = ""
    trainer: str = ""
    plan_date: str = ""


class TrainingExportRequest(BaseModel):
    training_items: list[TrainingItem] = []
    # 培训岗位：传入时文档里的「体现岗位」写它，而不是员工实际岗位
    training_position: str | None = None


class PrejobTrainingItems(BaseModel):
    training_items: list[dict[str, Any]] = []
    # 培训岗位：传入时文档里的「体现岗位」写它，而不是员工实际岗位
    training_position: str | None = None


class AssessmentScoreInput(BaseModel):
    training_content: str = ""
    training_date: str = ""
    department: str = ""
    scores: list[dict[str, Any]] = []
