"""责任书在线签发的请求／响应模型（R1）。"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class RespTemplateOut(BaseModel):
    """一个模板版本。"""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    audience: str
    version: int
    sha256: str
    status: str
    remark: str | None
    created_at: datetime


class RespTemplateStatusIn(BaseModel):
    """启停模板。"""

    model_config = ConfigDict(extra="forbid")

    status: Literal["active", "retired"]


class RespTaskCreateIn(BaseModel):
    """发起签署任务：范围二选一（全员或按部门）。"""

    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=128)
    year: int = Field(ge=2000, le=2999)
    template_id: uuid.UUID
    scope_kind: Literal["all", "departments"]
    departments: list[str] = Field(default_factory=list)
    force: bool = False


class RespTaskOut(BaseModel):
    """一条签署任务（含统计冗余）。"""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    title: str
    year: int
    template_id: uuid.UUID
    template_version: int
    template_sha256: str
    scope_kind: str
    scope_payload: dict[str, Any] | None
    kind: str
    status: str
    total_count: int
    signed_count: int
    frozen_count: int
    created_at: datetime


class RespSignatureBriefOut(BaseModel):
    """台账里的一条签署记录（列表用简要字段）。"""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    resp_no: str
    employee_no: str
    employee_name: str
    department: str
    status: str


class RespLedgerItemOut(BaseModel):
    """台账页的一条签署记录（含证据与固化字段）。"""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    task_id: uuid.UUID
    resp_no: str
    employee_no: str
    employee_name: str
    department: str
    status: str
    return_count: int
    signer_user_id: str | None
    signed_at: datetime | None
    frozen_sha256: str | None
    created_at: datetime


class RespStatsOut(BaseModel):
    """签署进度统计（签署率＝已签/应签，作废不计入应签）。"""

    total: int
    signed: int
    unsigned: int
    inconsistent: int
    frozen: int
    voided: int
    sign_rate: float


class RespTaskCreatedOut(BaseModel):
    """发起结果：任务＋生成计数（含因无飞书账号被跳过的人数）。"""

    task: RespTaskOut
    created_count: int
    skipped_unresolved: int


class RespTaskDetailOut(BaseModel):
    """任务详情：任务本体＋全部签署记录（按编号排序）。"""

    task: RespTaskOut
    records: list[RespSignatureBriefOut]


class RespRemindOut(BaseModel):
    """催签结果：本次新排出去的签署卡张数（去重后）。"""

    queued: int


class RespReturnIn(BaseModel):
    """人工审核退回：原因必填（进退回留痕与退回卡）。"""

    model_config = ConfigDict(extra="forbid")

    reason: str = Field(min_length=2, max_length=200)
