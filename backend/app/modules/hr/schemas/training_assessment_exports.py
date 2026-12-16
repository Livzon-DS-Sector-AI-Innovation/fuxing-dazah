"""考核材料导出的请求体模型（问答实操记录表、成绩单导出入参）。"""

from pydantic import BaseModel


class QaRecordExportRequest(BaseModel):
    training_content: str = ""
    training_date: str = ""
    training_method: str = ""
    training_department: str = ""
    questions_json: str = "[]"
    trainee_names_json: str = "[]"
    scores_json: str = "[]"
    trainer_name: str = ""
    # 培训对象全文：厂级一级培训写「发起部门、勾选部门全体员工，及其余部门带出的角色」，四份材料同一句
    trainee_target: str = ""
