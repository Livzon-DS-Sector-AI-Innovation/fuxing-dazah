"""标准文件 AI 导入与结构化数据的入参模型（按文件类型分派，本轮只有质量标准）。

响应统一走 service 层 dict 序列化，此处只定义入参。结构里的文字字段全部可空
——质量标准文件不一定有这些信息，缺了不报错。文本只去首尾空白、不做 NFKC
归一：项目名要照抄原文（全角括号、尾部星号都保留）。
"""

from __future__ import annotations

import re
import uuid
from typing import Annotated, Any, Literal

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, field_validator

_MAX_ITEMS = 500
_LIST_SPLIT_RE = re.compile(r"[、,，;；\s]+")


def _optional_text(value: object) -> object:
    """可空文本：数字原样转文字，空串归 None，其余去首尾空白。"""
    if value is None:
        return None
    if isinstance(value, bool | int | float):
        return str(value)
    if not isinstance(value, str):
        # 文本位上出现列表/对象（模型偶发）：丢弃，不让一次导入整体失败
        return None
    return value.strip() or None


def _empty_to_none(value: object) -> object:
    """数值位：空串归 None（表单空格），其余原样交给 pydantic。"""
    if isinstance(value, str) and not value.strip():
        return None
    return value


def _string_list(value: object) -> list[str]:
    """字符串数组：给了单个字符串（顿号、逗号分隔）时拆开；其余丢弃。"""
    if isinstance(value, str):
        return [part for part in _LIST_SPLIT_RE.split(value) if part]
    if isinstance(value, list | tuple):
        return [
            str(item).strip()
            for item in value
            if isinstance(item, str) and item.strip()
        ]
    return []


_opt_text = Annotated[str | None, BeforeValidator(_optional_text)]
_opt_int = Annotated[int | None, BeforeValidator(_empty_to_none)]


class _StructureModel(BaseModel):
    # 多出来的键（模型偶发字段、前端行键）直接丢，不让一次导入整体失败
    model_config = ConfigDict(extra="ignore")


class SpecificationItemIn(_StructureModel):
    """质量标准的一行检验项目：一条表格行一条，同名多行各存各的。

    只收检验项目（中/英）和检验方法；大类、合格标准不进结构。
    """

    row_no: _opt_int = None
    seq: _opt_text = None
    name_cn: _opt_text = None
    name_en: _opt_text = None
    method_code: _opt_text = None
    method_source: _opt_text = None


class SpecificationFileIn(_StructureModel):
    document_no: _opt_text = None
    document_no_full: _opt_text = None
    version: _opt_text = None
    title: _opt_text = None
    title_en: _opt_text = None
    effective_date: _opt_text = None
    issuing_department: _opt_text = None
    remark: _opt_text = None


class SpecificationProductIn(_StructureModel):
    generic_name: _opt_text = None
    generic_name_en: _opt_text = None
    cas_no: _opt_text = None
    product_codes: list[str] = Field(default_factory=list)
    product_symbols: list[str] = Field(default_factory=list)
    storage: _opt_text = None
    shelf_life: _opt_text = None

    @field_validator("product_codes", "product_symbols", mode="before")
    @classmethod
    def _split_list(cls, value: object) -> list[str]:
        return _string_list(value)


class SpecificationStructure(_StructureModel):
    kind: Literal["specification"] = "specification"
    schema_version: int = 1
    file: SpecificationFileIn = Field(default_factory=SpecificationFileIn)
    product: SpecificationProductIn = Field(default_factory=SpecificationProductIn)
    items: list[SpecificationItemIn] = Field(
        default_factory=list, max_length=_MAX_ITEMS
    )


class AiImportConfirm(BaseModel):
    """AI 导入确认：人工核对后的台账字段、版本与结构化数据（structure 按文件类型再校验）。"""

    document_type_id: uuid.UUID
    document_no: str = Field(min_length=1, max_length=100)
    title: str = Field(min_length=1, max_length=500)
    responsible_department_id: str | None = Field(default=None, max_length=64)
    responsible_department_name_snapshot: str | None = Field(
        default=None, max_length=200
    )
    version_label: str = Field(min_length=1, max_length=64)
    set_current: bool = False
    structure: dict[str, Any]

    @field_validator("document_no", "title", "version_label", mode="before")
    @classmethod
    def _strip(cls, value: object) -> object:
        return value.strip() if isinstance(value, str) else value


class StructuredUpdate(BaseModel):
    """整份替换某版本的结构化数据。"""

    structure: dict[str, Any]
