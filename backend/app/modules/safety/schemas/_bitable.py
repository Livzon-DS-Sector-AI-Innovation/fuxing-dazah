"""中转表 bootstrap 的请求／响应模型。"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

# ── 中转表 bootstrap ──


class BootstrapIn(BaseModel):
    """body 可省略；create_base 为 true 时用 API 新建一个 Base 并把 app_token 写回配置。"""

    model_config = ConfigDict(extra="forbid")

    create_base: bool = False
    base_name: str | None = Field(default=None, max_length=64)


class BootstrapTableOut(BaseModel):
    key: str
    name: str
    table_id: str
    field_ids: dict[str, str]
    created_table: bool
    created_fields: list[str]


class BootstrapResultOut(BaseModel):
    app_token: str
    created_base: bool
    tables: list[BootstrapTableOut]
