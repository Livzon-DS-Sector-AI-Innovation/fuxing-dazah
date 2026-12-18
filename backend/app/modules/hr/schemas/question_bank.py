"""共享题库的请求体模型（加题入参）。"""

from typing import Any

from pydantic import BaseModel


class AddQuestionItems(BaseModel):
    items: list[dict[str, Any]]
    source: str = "手工录入"
    # 关联的年度计划明细 ID（厂级培训计划 / 年度培训计划的培训内容）：传了就以它的培训内容做主题
    plan_item_id: str | None = None
    # 关联的 SOP 培训登记表记录 ID（12-18）：传了这批题严格绑定该条登记
    sop_record_id: str | None = None
