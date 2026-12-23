"""SOP 目录（重制）的请求 / 响应模型：文件板块、岗位目录、SOP 主数据、过时文件库、导入。

字段与 ORM 模型（models/sop_directory.py）一一对应；聚合出来的数量、分组由 service 组装成同名字段。
板块 = QA 文件目录的收纳单位（管理制度、物料检验…）；岗位 = 检验员这类真岗位，勾选若干板块。
"""

from datetime import date
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

NUMBER_MAX_LENGTH = 64

# 岗位名上限跟培训名单 position 列同宽（String(64)，review 17）：改名会级联 UPDATE 名单，
# 65 字以上的名字 API 收了也会在名单编辑里选不上、存不进。建岗 / 改名 / 从人事岗位导入共用
MAX_POSITION_NAME_LENGTH = 64


# ── 文件板块 ──


class SopSectionCreate(BaseModel):
    department: str = Field(..., min_length=1, max_length=128, description="所属部门")
    name: str = Field(..., min_length=1, max_length=128, description="板块名称")


class SopSectionRename(BaseModel):
    name: str = Field(..., min_length=1, max_length=128, description="新的板块名称")


class SopSectionItemsAdd(BaseModel):
    """把 SOP 目录里已有的文件加到板块下（只能引用，不能在这里新建或删除 SOP 主数据）。"""

    sop_document_ids: list[UUID] = Field(..., min_length=1, description="要添加的文件")
    subject: str | None = Field(
        default=None,
        max_length=128,
        description="放进哪个适用对象分组；不传归入「手工添加」",
    )
    variant: str | None = Field(
        default=None, max_length=64, description="同一对象的哪一份（A线 / REC）"
    )


class SopSectionItemResponse(BaseModel):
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


class SopSectionItemGroup(BaseModel):
    """板块下的一组文件：一份上传的目录（同一适用对象 + 后缀），或手工添加的那一组。"""

    subject: str | None = None
    variant: str | None = None
    label: str
    source: str
    items: list[SopSectionItemResponse] = Field(default_factory=list)


class SopSectionResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    department: str
    name: str
    # 下面两项由 service 组装
    item_count: int = 0
    group_count: int = 0
    # 2026-12-23 起培训管理员看得到全部部门的板块，写操作仍限授权部门——
    # 行上的「改名 / 删除」、抽屉里的「添加文件 / 移除」按它显隐
    can_manage: bool = True


class SopSectionListResponse(BaseModel):
    code: int = 0
    message: str = "ok"
    data: list[SopSectionResponse] = Field(default_factory=list)


class SopSectionDetailData(BaseModel):
    """一个板块的详情：板块本身 + 按适用对象分好的文件。"""

    section: SopSectionResponse
    groups: list[SopSectionItemGroup] = Field(default_factory=list)


class SopSectionDetailResponse(BaseModel):
    code: int = 0
    message: str = "ok"
    data: SopSectionDetailData


# ── 岗位目录 ──


class SopPositionCreate(BaseModel):
    department: str = Field(..., min_length=1, max_length=128, description="所属部门")
    name: str = Field(
        ..., min_length=1, max_length=MAX_POSITION_NAME_LENGTH, description="岗位名称"
    )


class SopPositionRename(BaseModel):
    name: str = Field(
        ..., min_length=1, max_length=MAX_POSITION_NAME_LENGTH, description="新的岗位名称"
    )


class SopPositionSectionsSet(BaseModel):
    """整体保存岗位勾选的板块（全量替换，界面是勾选列表）。"""

    section_ids: list[UUID] = Field(default_factory=list, description="勾选的板块")


class SopPositionResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    department: str
    name: str
    # 下面两项由 service 组装
    section_count: int = 0
    file_count: int = 0


class SopPositionSectionBrief(BaseModel):
    """岗位挂的一个板块（详情里用）。"""

    id: UUID
    name: str
    file_count: int = 0


class SopPositionFileGroup(BaseModel):
    """岗位文件清单里的一组：某板块下同一适用对象的文件。"""

    section_id: UUID
    section_name: str
    subject: str | None = None
    variant: str | None = None
    label: str
    source: str
    items: list[SopSectionItemResponse] = Field(default_factory=list)


class SopPositionDetailData(BaseModel):
    """一个岗位的详情：岗位本身 + 挂的板块 + 文件清单（板块并集，同份文件只出现一次）。"""

    position: SopPositionResponse
    sections: list[SopPositionSectionBrief] = Field(default_factory=list)
    groups: list[SopPositionFileGroup] = Field(default_factory=list)


class SopPositionListResponse(BaseModel):
    code: int = 0
    message: str = "ok"
    data: list[SopPositionResponse] = Field(default_factory=list)


class SopPositionDetailResponse(BaseModel):
    code: int = 0
    message: str = "ok"
    data: SopPositionDetailData


# ── SOP 主数据 / 过时文件库 / 导入 ──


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
    # 引用它的板块数（service 组装）
    section_count: int = 0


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
