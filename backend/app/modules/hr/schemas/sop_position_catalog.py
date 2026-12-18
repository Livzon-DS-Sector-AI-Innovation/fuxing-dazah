"""岗位目录清单的请求 / 响应模型：清单（表头 + 明细）、整体保存入参。

一个岗位一份清单：没保存过时 items 是按所挂板块文件并集带出的草稿（未落库，行没有 id）；
保存后归岗位自己。字段与 ORM 模型（models/sop_position_catalog.py）一一对应。
"""

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.modules.hr.schemas.sop_directory import SopPositionResponse

# 一份清单的明细上限：防误操作（把整份目录粘进来之类），正常岗位清单远用不到
MAX_CATALOG_ITEMS = 5000

SopCatalogItemSource = Literal["section", "catalog", "manual"]


class SopPositionCatalogItemResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    # 草稿行没落库，没有 id
    id: UUID | None = None
    sop_document_id: UUID | None = None
    sop_number: str
    file_name: str
    section_name: str | None = None
    source: SopCatalogItemSource
    sort_order: int


class SopPositionCatalogItemInput(BaseModel):
    """保存时的一行明细：带 id 的是已有行（改内容 / 调顺序），不带的是新增。"""

    id: UUID | None = None
    sop_document_id: UUID | None = None
    sop_number: str = Field(default="", max_length=64, description="文件编号，可空")
    file_name: str = Field(..., max_length=256, description="文件名称，必填")
    section_name: str | None = Field(default=None, max_length=128)
    source: SopCatalogItemSource = "manual"


class SopPositionCatalogSave(BaseModel):
    """整体保存岗位目录清单（全量替换，界面是可编辑的明细表）。"""

    training_category: str | None = Field(
        default=None, max_length=128, description="培训类别（导出表头，手填）"
    )
    items: list[SopPositionCatalogItemInput] = Field(
        default_factory=list, max_length=MAX_CATALOG_ITEMS
    )
    # 乐观版本（review 9）：打开清单时服务端返回的 updated_at（ISO 串，没保存过为 null）。
    # 传了且与库里的现值对不上 → 409（他处已保存），不传不校验（兼容旧客户端）
    base_updated_at: str | None = Field(
        default=None, max_length=64, description="打开清单时的版本（updated_at，ISO）"
    )


class SopPositionCatalogData(BaseModel):
    """一个岗位的清单：岗位本身 + 是否保存过 + 培训类别 + 明细 + 版本。"""

    position: SopPositionResponse
    # false = 还没保存过，items 是按板块并集带出的草稿
    is_saved: bool
    training_category: str | None = None
    items: list[SopPositionCatalogItemResponse] = Field(default_factory=list)
    # 保存过的清单的 updated_at（ISO 串）：保存时原样带回做乐观版本校验；草稿为 null
    updated_at: str | None = None


class SopPositionCatalogResponse(BaseModel):
    code: int = 0
    message: str = "ok"
    data: SopPositionCatalogData


class SopPositionCatalogCategoryListResponse(BaseModel):
    code: int = 0
    message: str = "ok"
    data: list[str] = Field(default_factory=list)
