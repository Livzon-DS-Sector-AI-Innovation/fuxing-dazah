"""标准文件 AI 导入：按文件类型分派的结构化提取与预览 / 确认 / 读取 / 更新。

一份文件只做一次 OCR：这里的结构化提取直读 docx（docx_text），不调 OCR；
保存后后台 MinerU 照旧转 markdown（知识库用）。模型输出只是草稿，人工核对后
才落库。加一种文件类型 = 写一个提取器模块（提示词 + 确定性复判 + 结构 schema）
并登记进 STRUCTURED_EXTRACTORS，预览 / 确认 / 读取 / 更新的骨架不用动。
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import PurePath
from typing import Any

from pydantic import BaseModel, ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.exceptions import AppException, NotFoundException
from app.modules.qa import file_service
from app.modules.qa.models import Document, DocumentType, RecordStatus, VersionStatus
from app.modules.qa.repository import (
    get_document,
    get_document_by_no,
    get_document_type,
    get_version,
    get_versions,
    list_document_types,
)
from app.modules.qa.schemas import (
    AiImportConfirm,
    DocumentCreate,
    SpecificationStructure,
)
from app.modules.qa.service import specification_extract
from app.modules.qa.service._shared import _actor_id, _require_text, normalize_code
from app.modules.qa.service.coa import ai_parse
from app.modules.qa.service.document import create_document, document_to_dict
from app.modules.qa.service.docx_text import render_docx_text
from app.modules.qa.service.version import (
    _get_version_with_document_lock,
    create_version,
    make_current,
)
from app.platform.identity.models import User

logger = logging.getLogger(__name__)

# 结构化数据只在登记 / 现行版本上可改，历史与停用版本冻结（与「关联」同一道闸门）
EDITABLE_VERSION_STATES = frozenset(
    {VersionStatus.REGISTERED.value, VersionStatus.CURRENT.value}
)
# 模型输出上限（含思考 token）。长质量标准的推理 token 实测 3.5k～13k 且不稳定，
# 用 COA 那档 16k 时约两成文件被截断；放到 32k 留足余量
_MAX_OUTPUT_TOKENS = 32768
# 项目名取错格、同名多行没区分开的行达到这个数就先换一次重试；只有一行时直接标出来交人工核对
_SHIFT_RETRY_THRESHOLD = 2
_SHIFT_MARK = "对不上"
_DUPLICATE_MARK = "同名多行"


def _shift_count(row_flags: dict[int, str]) -> int:
    """该换一次重试的行数：逐行提示里带「对不上」的（项目名取错格、区分词对不上），加上同名多行没区分开的。"""
    return sum(
        _SHIFT_MARK in message or _DUPLICATE_MARK in message
        for message in row_flags.values()
    )


@dataclass(frozen=True)
class StructuredExtractor:
    """一种文件类型的结构化提取：提示词、结构 schema、确定性复判、落库前规整。"""

    kind: str
    prompt: str
    prompt_version: str
    schema_version: int
    structure_model: type[BaseModel]
    build: Callable[
        [dict[str, Any], str], specification_extract.SpecificationBuildResult
    ]
    normalize: Callable[[dict[str, Any]], dict[str, Any]]
    # 成片取错格、同名多行没区分后重试时追加在提示词后面的纠偏说明；为空就是原样再发一遍
    retry_hint: str = ""


@dataclass(frozen=True)
class StructuredExtraction:
    """一次提取的结果：结构化草稿、核对提示、拒收原因、模型元信息。"""

    structure: dict[str, Any]
    flags: list[str]
    row_flags: dict[int, str]
    reject: str | None
    meta: dict[str, Any]


# 文件类型编码 → 提取器。本轮只有质量标准；加类型就是在这里登记一项
STRUCTURED_EXTRACTORS: dict[str, StructuredExtractor] = {
    specification_extract.SPECIFICATION_TYPE_CODE: StructuredExtractor(
        kind=specification_extract.SPECIFICATION_KIND,
        prompt=specification_extract.SPECIFICATION_PROMPT,
        prompt_version=specification_extract.SPECIFICATION_PROMPT_VERSION,
        schema_version=specification_extract.SPECIFICATION_SCHEMA_VERSION,
        structure_model=SpecificationStructure,
        build=specification_extract.build_specification,
        normalize=specification_extract.normalize_specification_structure,
        retry_hint=specification_extract.SPECIFICATION_RETRY_HINT,
    )
}

_EXTRACTOR_BY_KIND = {item.kind: item for item in STRUCTURED_EXTRACTORS.values()}


def _require_ai() -> None:
    """AI 导入必须配置了模型；没配置是部署问题，返回 503 而不是 500。"""
    settings = get_settings()
    if not settings.QA_AI_ENABLED or not settings.QA_AI_API_KEY:
        raise AppException(
            status_code=503, message="AI 服务未配置，暂时无法使用 AI 导入"
        )


def _validate_docx(
    filename: str | None, data: bytes, content_type: str | None = None
) -> None:
    """AI 导入只收 docx（.doc 请先另存为 .docx）；大小、魔数校验同台账上传。"""
    extension = PurePath(filename or "").suffix.lower()
    if extension != ".docx":
        raise AppException(
            status_code=422,
            message="AI 导入只支持 .docx 文件（.doc 请先另存为 .docx）",
        )
    try:
        file_service.validate_file(filename, content_type, data)
    except file_service.FileValidationError as exc:
        raise AppException(status_code=422, message=str(exc)) from exc


async def extract_structured(
    data: bytes, extractor: StructuredExtractor
) -> StructuredExtraction:
    """docx 字节流 → 行式文本 → 模型提取 → 确定性复判。失败按配置重试，超时 502。"""
    _require_ai()
    try:
        text = await asyncio.to_thread(render_docx_text, data)
    # 非法包、损坏文档一律按「不是有效的 docx」报
    except Exception as exc:
        raise AppException(
            status_code=422, message="文件不是有效的 .docx 文档"
        ) from exc
    settings = get_settings()
    last_error: Exception | None = None
    best: StructuredExtraction | None = None
    async with ai_parse.ai_client() as client:
        try:
            async with asyncio.timeout(ai_parse._EXTRACT_TIMEOUT * 2):
                for attempt in range(max(1, int(settings.QA_AI_MAX_RETRIES) + 1)):
                    try:
                        payload = await ai_parse._chat_extract(
                            client,
                            text,
                            # 重试不原样重发：带上针对「取错格」的纠偏说明
                            extractor.prompt
                            if attempt == 0
                            else extractor.prompt + extractor.retry_hint,
                            require_key=None,
                            max_tokens=_MAX_OUTPUT_TOKENS,
                        )
                        structure, flags, row_flags, reject = extractor.build(
                            payload, text
                        )
                    # 记下原因换一次重试
                    except Exception as exc:
                        last_error = exc
                        logger.warning("AI 导入提取失败（%s）: %s", extractor.kind, exc)
                        continue
                    extraction = StructuredExtraction(
                        structure,
                        flags,
                        row_flags,
                        reject,
                        {
                            "source": "ai_import",
                            "prompt_version": extractor.prompt_version,
                            "model": settings.QA_AI_MODEL,
                            "extracted_at": datetime.now(UTC).isoformat(),
                            "raw_extract": payload,
                        },
                    )
                    if _shift_count(row_flags) < _SHIFT_RETRY_THRESHOLD:
                        return extraction
                    # 成片取错格或同名没区分：换一次重试；几次都不理想时留问题最少的那次交人工核对
                    logger.info(
                        "AI 导入提取有 %d 行项目名有问题（取错格 / 同名未区分），换一次重试（%s）",
                        _shift_count(row_flags),
                        extractor.kind,
                    )
                    if best is None or _shift_count(row_flags) < _shift_count(
                        best.row_flags
                    ):
                        best = extraction
        except TimeoutError as exc:
            if best is None:
                raise AppException(
                    status_code=502, message="AI 提取超时，请稍后重试"
                ) from exc
    if best is not None:
        return best
    raise AppException(
        status_code=502, message="AI 提取失败，请稍后重试", detail=str(last_error)
    )


async def _extractor_for(
    db: AsyncSession, document_type_id: uuid.UUID
) -> tuple[DocumentType, StructuredExtractor]:
    doc_type = await get_document_type(db, document_type_id)
    if doc_type is None or doc_type.status != RecordStatus.ACTIVE.value:
        raise AppException(status_code=422, message="文件类型不存在或已停用")
    extractor = STRUCTURED_EXTRACTORS.get(doc_type.code)
    if extractor is None:
        raise AppException(status_code=422, message="该文件类型暂不支持 AI 导入")
    return doc_type, extractor


async def list_import_types(db: AsyncSession) -> list[dict[str, Any]]:
    """支持 AI 导入的文件类型：分派表里登记过、启用中的。"""
    return [
        {
            "document_type_id": str(doc_type.id),
            "code": doc_type.code,
            "name": doc_type.name,
            "kind": STRUCTURED_EXTRACTORS[doc_type.code].kind,
        }
        for doc_type in await list_document_types(db)
        if doc_type.code in STRUCTURED_EXTRACTORS
    ]


async def _existing_document(
    db: AsyncSession, document_no: str
) -> dict[str, Any] | None:
    """同编号台账的现状：预览据此提示「将登记为新版本」、版本号是否已占用。"""
    document = await get_document_by_no(db, document_no) if document_no else None
    if document is None:
        return None
    versions = await get_versions(db, document.id)
    return {
        "id": str(document.id),
        "title": document.title,
        "status": document.status,
        "document_type_id": str(document.document_type_id),
        "responsible_department_id": document.responsible_department_id,
        "responsible_department_name_snapshot": (
            document.responsible_department_name_snapshot
        ),
        "current_version_label": next(
            (v.version_label for v in versions if v.id == document.current_version_id),
            None,
        ),
        "version_labels": [v.version_label for v in versions],
    }


async def preview_import(
    db: AsyncSession,
    *,
    data: bytes,
    filename: str | None,
    document_type_id: uuid.UUID,
    content_type: str | None = None,
) -> dict[str, Any]:
    """提取草稿（不落库）：结构化数据、核对提示、同编号台账现状。草案直接拒收。"""
    doc_type, extractor = await _extractor_for(db, document_type_id)
    _validate_docx(filename, data, content_type)
    extraction = await extract_structured(data, extractor)
    if extraction.reject:
        raise AppException(status_code=422, message=extraction.reject)
    file_info = extraction.structure.get("file") or {}
    return {
        "draft": {**extraction.structure, "meta": extraction.meta},
        "review_flags": extraction.flags,
        "row_flags": {
            str(row): message for row, message in extraction.row_flags.items()
        },
        "existing": await _existing_document(db, file_info.get("document_no") or ""),
        "document_type": {
            "id": str(doc_type.id),
            "code": doc_type.code,
            "name": doc_type.name,
        },
    }


def _validated_structure(
    extractor: StructuredExtractor, structure: dict[str, Any]
) -> dict[str, Any]:
    """按该文件类型的 schema 校验并规整；不合法 422。"""
    try:
        model = extractor.structure_model.model_validate(structure)
    except ValidationError as exc:
        raise AppException(
            status_code=422,
            message="结构化数据格式不正确",
            detail=exc.errors(
                include_url=False, include_context=False, include_input=False
            ),
        ) from exc
    return extractor.normalize(model.model_dump(mode="json"))


def _sync_file_fields(
    data: dict[str, Any], *, document_no: str, version_label: str, title: str
) -> None:
    """结构里 file 段的编号、版本、标题跟台账走（人工核对时可能改过台账字段）。"""
    file_info = data.get("file")
    if isinstance(file_info, dict):
        file_info.update(document_no=document_no, version=version_label, title=title)


def _carry_meta(structure: dict[str, Any]) -> dict[str, Any]:
    """预览草稿带来的模型元信息（模型名、提取时间、原始输出）原样带进落库数据。"""
    incoming = structure.get("meta")
    if not isinstance(incoming, dict):
        return {}
    return {
        key: incoming[key]
        for key in ("model", "extracted_at", "raw_extract")
        if key in incoming
    }


async def confirm_import(
    db: AsyncSession,
    *,
    data: bytes,
    filename: str | None,
    content_type: str | None,
    payload: AiImportConfirm,
    user: User | None,
) -> dict[str, Any]:
    """人工核对后落库：建或复用台账 → 登记版本（存文件）→ 写结构化数据 → 可选设为当前。"""
    doc_type, extractor = await _extractor_for(db, payload.document_type_id)
    _validate_docx(filename, data, content_type)
    document_no = normalize_code(_require_text(payload.document_no, "文件编号"))
    title = _require_text(payload.title, "文件标题")
    version_label = _require_text(payload.version_label, "版本号")
    structured = _validated_structure(extractor, payload.structure)
    file_info = structured.get("file")
    file_info = file_info if isinstance(file_info, dict) else {}
    if reason := specification_extract.draft_reason(
        file_info.get("document_no_full"), document_no, title=title
    ):
        raise AppException(
            status_code=422,
            message=f"识别为草案或未生效文件（{reason}），草案不进台账",
        )
    existing = await get_document_by_no(db, document_no)
    if existing is None:
        document = await create_document(
            db,
            DocumentCreate(
                document_no=document_no,
                title=title,
                document_type_id=payload.document_type_id,
                responsible_department_id=payload.responsible_department_id,
                responsible_department_name_snapshot=payload.responsible_department_name_snapshot,
            ),
            user,
        )
    else:
        locked = await db.execute(
            select(Document)
            .where(Document.id == existing.id, Document.is_deleted.is_(False))
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        existing = locked.scalar_one_or_none()
        if existing is None:
            raise AppException(
                status_code=422, message="该编号的台账已被删除，请刷新后重试"
            )
        if existing.status != RecordStatus.ACTIVE.value:
            raise AppException(
                status_code=422, message="该编号的台账已停用，不能登记新版本"
            )
        if existing.document_type_id != payload.document_type_id:
            raise AppException(
                status_code=409, message="该编号已登记为其他文件类型，不能按本类型导入"
            )
        document = existing
    version = await create_version(
        db,
        document.id,
        version_label=version_label,
        approved_declared=True,
        filename=filename,
        content_type=content_type,
        data=data,
        user=user,
    )
    _sync_file_fields(
        structured,
        document_no=document.document_no,
        version_label=version.version_label,
        title=document.title,
    )
    version.structured_data = {
        **structured,
        "meta": {
            **_carry_meta(payload.structure),
            "source": "ai_import",
            "prompt_version": extractor.prompt_version,
            "schema_version": extractor.schema_version,
            "confirmed_by": str(user.id) if user is not None else None,
            "confirmed_at": datetime.now(UTC).isoformat(),
        },
    }
    await db.flush()
    if payload.set_current:
        await make_current(db, document.id, version.id, user)
    refreshed = await get_document(db, document.id) or document
    return await document_to_dict(db, refreshed, include_versions=True)


async def get_structured(db: AsyncSession, version_id: uuid.UUID) -> dict[str, Any]:
    """某版本的结构化数据；未导入过时 data 为空、kind 为空。"""
    version = await get_version(db, version_id)
    if version is None:
        raise NotFoundException("文件版本", str(version_id))
    data = version.structured_data or None
    return {
        "version_id": version.id,
        "kind": (data or {}).get("kind"),
        "editable": version.status in EDITABLE_VERSION_STATES,
        "data": data,
    }


async def update_structured(
    db: AsyncSession,
    version_id: uuid.UUID,
    structure: dict[str, Any],
    user: User | None,
) -> dict[str, Any]:
    """整份替换结构化数据：登记 / 现行版本可改，历史 / 停用返回 409。"""
    version = await _get_version_with_document_lock(db, version_id)
    if version is None:
        raise NotFoundException("文件版本", str(version_id))
    if version.status not in EDITABLE_VERSION_STATES:
        raise AppException(status_code=409, message="历史或停用版本不能修改结构化数据")
    current = version.structured_data or {}
    extractor = _EXTRACTOR_BY_KIND.get(str(current.get("kind") or ""))
    if extractor is None:
        raise AppException(
            status_code=409, message="该版本还没有结构化数据，请通过 AI 导入生成"
        )
    if structure.get("kind") not in (None, extractor.kind):
        raise AppException(status_code=422, message="结构化数据的类型与该版本不符")
    structured = _validated_structure(extractor, {**structure, "kind": extractor.kind})
    document = await get_document(db, version.document_id)
    if document is not None:
        _sync_file_fields(
            structured,
            document_no=document.document_no,
            version_label=version.version_label,
            title=document.title,
        )
    version.structured_data = {
        **structured,
        "meta": {
            **(current.get("meta") or {}),
            "edited_by": str(user.id) if user is not None else None,
            "edited_at": datetime.now(UTC).isoformat(),
        },
    }
    version.updated_by = _actor_id(user)
    await db.flush()
    return await get_structured(db, version_id)


__all__ = [
    "EDITABLE_VERSION_STATES",
    "STRUCTURED_EXTRACTORS",
    "StructuredExtraction",
    "StructuredExtractor",
    "confirm_import",
    "extract_structured",
    "get_structured",
    "list_import_types",
    "preview_import",
    "update_structured",
]
