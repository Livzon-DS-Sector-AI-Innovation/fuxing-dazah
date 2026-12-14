"""SOP 目录（重制）的请求 / 响应模型：岗位管理目录、SOP 主数据、过时文件库、导入。

字段与 ORM 模型（models/sop_directory.py）一一对应；聚合出来的数量、分组由 service 组装成同名字段。
"""

from datetime import date
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

NUMBER_MAX_LENGTH = 64


class SopPositionCreate(BaseModel):
    department: str = Field(..., min_length=1, max_length=128, description="所属部门")
    name: str = Field(..., min_length=1, max_length=128, description="岗位名称")


class SopPositionRename(BaseModel):
    name: str = Field(..., min_length=1, max_length=128, description="新的岗位名称")


class SopPositionItemsAdd(BaseModel):
    """把 SOP 目录里已有的文件加到岗位上（只能引用，不能在这里新建或删除 SOP 主数据）。"""

    sop_document_ids: list[UUID] = Field(..., min_length=1, description="要添加的文件")
    subject: str | None = Field(
        default=None,
        max_length=128,
        description="放进哪个适用对象分组；不传归入「手工添加」",
    )
    variant: str | None = Field(
        default=None, max_length=64, description="同一对象的哪一份（A线 / REC）"
    )


class SopDocumentResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    sop_number: str
    file_name: str
    file_name_en: str | None = None
    file_type: str | None = None
    department: str | None = None
    version: str | None = None
    effective_date: date | None = None
    # 关联它的岗位数（service 组装）
    position_count: int = 0


class SopPositionItemResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    subject: str | None = None
    variant: str | None = None
    source: str
    sort_order: int
    # 关联的文件（service 关联查询后组装）
    sop_document_id: UUID
    sop_number: str
    file_name: str
    file_name_en: str | None = None
    file_type: str | None = None
    version: str | None = None
    effective_date: date | None = None


class SopPositionItemGroup(BaseModel):
    """岗位下的一组文件：一份上传的目录（同一适用对象 + 后缀），或手工添加的那一组。"""

    subject: str | None = None
    variant: str | None = None
    label: str
    source: str
    items: list[SopPositionItemResponse] = Field(default_factory=list)


class SopPositionResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    department: str
    name: str
    # 下面两项由 service 组装
    item_count: int = 0
    group_count: int = 0


class SopPositionListResponse(BaseModel):
    code: int = 0
    message: str = "ok"
    data: list[SopPositionResponse] = Field(default_factory=list)


class SopPositionDetailData(BaseModel):
    """一个岗位的详情：岗位本身 + 按适用对象分好的文件。"""

    position: SopPositionResponse
    groups: list[SopPositionItemGroup] = Field(default_factory=list)


class SopPositionDetailResponse(BaseModel):
    code: int = 0
    message: str = "ok"
    data: SopPositionDetailData


class SopObsoleteAdd(BaseModel):
    numbers: list[str] = Field(
        ..., min_length=1, description="过时的文件编号，可带版本、大小写不限"
    )
    reason: str | None = Field(default=None, max_length=256, description="过时说明")


class SopObsoleteRemove(BaseModel):
    ids: list[UUID] = Field(..., min_length=1, description="要移出过时库的记录")


class SopObsoleteResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    sop_number: str
    file_name: str | None = None
    file_name_en: str | None = None
    department: str | None = None
    version: str | None = None
    effective_date: date | None = None
    reason: str | None = None
    source: str
    created_at: date | None = None
