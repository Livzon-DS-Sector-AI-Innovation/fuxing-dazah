"""月度绩效考核请求/响应模型。"""

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class PerformanceItemInput(BaseModel):
    category: str = Field(default="key_work", max_length=16, description="类别: key_work/routine_work/reward_penalty")
    indicator: str = Field(..., max_length=256, description="考核指标")
    standard: str | None = Field(default=None, max_length=512, description="考核标准/目标")
    weight: float = Field(default=0, description="权重(%)")
    self_score: float | None = Field(default=None, description="自评分")
    leader_score: float | None = Field(default=None, description="分管领导评分")
    final_score: float | None = Field(default=None, description="核定分")
    completion: str | None = Field(default=None, max_length=512, description="完成情况")
    sort_order: int = Field(default=0, description="排序")


class PerformanceEvaluationCreate(BaseModel):
    department: str = Field(..., max_length=128, description="部门名称")
    department_head: str | None = Field(default=None, max_length=64, description="部门负责人")
    evaluator_leader: str | None = Field(default=None, max_length=64, description="分管领导")
    evaluation_month: str = Field(..., max_length=7, description="考核月份 YYYY-MM")
    headcount: int | None = Field(default=None, description="考核定编")
    items: list[PerformanceItemInput] = Field(default_factory=list, description="考核指标列表")


class PerformanceEvaluationUpdate(BaseModel):
    department_head: str | None = Field(default=None, max_length=64)
    evaluator_leader: str | None = Field(default=None, max_length=64)
    headcount: int | None = Field(default=None)
    items: list[PerformanceItemInput] | None = Field(default=None, description="考核指标列表(全量替换)")


class PerformanceItemResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    category: str
    indicator: str
    standard: str | None = None
    weight: float
    self_score: float | None = None
    leader_score: float | None = None
    final_score: float | None = None
    completion: str | None = None
    sort_order: int


class PerformanceEvaluationResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    department: str
    department_head: str
    evaluator_leader: str | None = None
    evaluation_month: str
    headcount: int | None = None
    status: str
    self_submitted_at: datetime | None = None
    leader_submitted_at: datetime | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None
    items: list[PerformanceItemResponse] = Field(default_factory=list)


class PerformanceSelfSubmit(BaseModel):
    """提交自评的请求体"""


class PerformanceLeaderSubmit(BaseModel):
    """提交领导评分的请求体"""


class PerformanceListParams(BaseModel):
    evaluation_month: str | None = Field(default=None, description="按月份筛选")
    department: str | None = Field(default=None, description="按部门筛选")
    status: str | None = Field(default=None, description="按状态筛选")
    page: int = Field(default=1, ge=1)
    page_size: int = Field(default=20, ge=1, le=100)


class PerformanceCategoryCreate(BaseModel):
    name: str = Field(..., max_length=64, description="考核项目名称")
    weight: float = Field(default=0, description="权重(%)")
    evaluator: str | None = Field(default=None, max_length=64, description="项目负责人")
    sort_order: int = Field(default=0)
    # 默认启用（不传时与此前行为一致）；表单里关掉开关即建成停用
    is_active: bool = Field(default=True, description="是否启用")


class PerformanceCategoryUpdate(BaseModel):
    name: str | None = Field(default=None, max_length=64)
    weight: float | None = Field(default=None)
    evaluator: str | None = Field(default=None, max_length=64)
    is_active: bool | None = Field(default=None)
    sort_order: int | None = Field(default=None)


class PerformanceCategoryResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    name: str
    weight: float
    evaluator: str | None = None
    is_active: bool
    sort_order: int
    created_at: datetime | None = None


class CategoryScoreInput(BaseModel):
    evaluation_id: UUID
    category_id: UUID
    score: float | None = None
    weight: float = 0


class CategoryScoreBatchInput(BaseModel):
    scores: list[CategoryScoreInput]


class DeptWeightInput(BaseModel):
    department: str = Field(..., description="部门名称")
    weight: float = Field(..., description="该部门此项目权重(%)")


class DeptWeightsSaveInput(BaseModel):
    """保存部门权重的请求体（原路由内联 dict，缺 weights 键视为空列表）"""

    weights: list[DeptWeightInput] = Field(default_factory=list, description="部门权重列表")


class CategoryScoreResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    evaluation_id: UUID
    category_id: UUID
    score: float | None = None
    scored_by: str | None = None
    scored_at: datetime | None = None
