"""COA 客户标准 ↔ 质量标准：每个检测项目对应的检验方法 SOP 号。

检验方法只存在于质量标准文件里（标准文件台账「AI 导入」的结构化数据）。客户标准的
每个项目上存一份 method_codes：按质量标准「对齐」一次、人工确认后落库，之后读取不再
调模型。对齐分两步——先按归一化项目名对，对得上的直接填（不花模型）；剩下的交给
模型从质量标准的项目里挑（两份文件的版式和用词经常不同，按名字对不上是常态），
模型只回答「第几项对第几行」，程序校验行号后再取方法编号。

先定质量标准：手工指定（coa_standards.spec_document_id）优先；否则取标准码里的
4 位数字段（HAF-3205-006 → 3205）在台账编号里找，唯一命中才用。
"""

from __future__ import annotations

import asyncio
import json
import re
import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.exceptions import AppException
from app.modules.qa.models import (
    CoaStandard,
    CoaStandardItem,
    Document,
    DocumentVersion,
    RecordStatus,
)
from app.modules.qa.repository import coa as repo
from app.modules.qa.repository import (
    get_document,
    get_document_type,
    get_version,
    list_document_types,
    list_documents_with_current,
)
from app.modules.qa.service.coa import ai_parse
from app.modules.qa.service.coa.common import _actor_id, get_standard_or_404
from app.modules.qa.service.coa.docx_parse import item_code, normalize
from app.modules.qa.service.specification_extract import SPECIFICATION_TYPE_CODE
from app.platform.identity.models import User

COA_ALIGN_PROMPT_VERSION = "coa-spec-align-v1"

# 标准码里的 4 位数字段（HAF-3205-006 → 3205），对应台账编号 SOP.02.3205 的品种段
_DIGIT_SEGMENT_RE = re.compile(r"(?<!\d)(\d{4})(?!\d)")

# 没给出检验方法的原因，前端据此给引导文案
REASON_NO_MATCH = "no_match"
REASON_MISSING = "manual_missing"
REASON_NO_CURRENT_VERSION = "no_current_version"
REASON_NO_STRUCTURED_DATA = "no_structured_data"

_REASON_TEXT = {
    REASON_MISSING: "手工指定的质量标准已不存在",
    REASON_NO_MATCH: "没有找到对应的质量标准",
    REASON_NO_CURRENT_VERSION: "这份质量标准还没有设现行版本",
    REASON_NO_STRUCTURED_DATA: "这份质量标准还没有导入检验项目",
}

# 对齐是一次小任务：两边各几十行，输出只有行号。思考 token 也算在内，留足余量；
# 整体限时比提取短得多，页面等着这个结果
_ALIGN_MAX_TOKENS = 8192
_ALIGN_TIMEOUT = 90.0

_ALIGN_PROMPT = """你是制药 QA 的文件对照助手。下面给出两份清单：coa_items 是某客户 COA 标准里的检测项目，spec_items 是公司质量标准里的检验项目（每行带检验方法 SOP 编号）。请判断 COA 的每个检测项目对应质量标准里的哪几行。

判断规则：
1. 两份文件的版式和用词经常不同，要按检测项目的实际含义对应，不要只看字面：COA 的项目名可能带着大类（「微生物限度(需氧菌总数)」对「需氧菌总数」）、带序号字母、用同义说法（「炽灼残渣」对「硫酸灰分」、「残留溶剂」对「残留溶媒」）；标准要求（spec_text）的内容是判断依据；
2. COA 一行对应质量标准多行的（COA 一行「鉴别」对「鉴别-紫外」「鉴别-红外」「鉴别-氯化物」），把对得上的行都列出来；只对得上一部分的只列对得上的；
3. 质量标准里确实没有对应项目的，rows 给空数组，不要硬配——标准要求说的不是同一种检验就不算对应（鉴别项里紫外-可见光谱、红外吸收、氯化物反应、UPLC 各是各的，配错了方法编号就错了）；
4. rows 里只能出现 spec_items 给出的 row 值。

只输出一个 json 对象：
{"items": [{"i": COA 项目的 i, "rows": [质量标准的 row, ...]}]}
coa_items 里的每个项目都要输出一条。"""


async def _spec_type_id(db: AsyncSession) -> uuid.UUID | None:
    """文件类型「质量标准」的 id；系统里没有这个类型返回 None。"""
    for doc_type in await list_document_types(db, include_inactive=True):
        if doc_type.code == SPECIFICATION_TYPE_CODE:
            return doc_type.id
    return None


async def validate_spec_document(db: AsyncSession, document_id: uuid.UUID) -> uuid.UUID:
    """手工指定质量标准时的校验：必须是启用的「质量标准」类型台账。"""
    document = await get_document(db, document_id)
    if document is None or document.status != RecordStatus.ACTIVE.value:
        raise AppException(status_code=422, message="指定的质量标准不存在或已停用")
    doc_type = await get_document_type(db, document.document_type_id)
    if doc_type is None or doc_type.code != SPECIFICATION_TYPE_CODE:
        raise AppException(
            status_code=422, message="所选文件不是「质量标准」类型的台账"
        )
    return document_id


def _brief(document: Document) -> dict[str, Any]:
    return {
        "id": str(document.id),
        "document_no": document.document_no,
        "title": document.title,
    }


async def list_spec_documents(db: AsyncSession) -> list[dict[str, Any]]:
    """可选的质量标准台账：启用且已设当前版本，带当前版本号与是否已有结构化数据。"""
    type_id = await _spec_type_id(db)
    if type_id is None:
        return []
    documents = await list_documents_with_current(db, document_type_id=type_id)
    current_ids = [
        document.current_version_id
        for document in documents
        if document.current_version_id
    ]
    result = await db.execute(
        select(DocumentVersion).where(
            DocumentVersion.id.in_(current_ids),
            DocumentVersion.is_deleted.is_(False),
        )
    )
    versions = {version.id: version for version in result.scalars()}
    rows: list[dict[str, Any]] = []
    for document in documents:
        version = (
            versions.get(document.current_version_id)
            if document.current_version_id
            else None
        )
        data = (version.structured_data if version is not None else None) or {}
        rows.append(
            {
                **_brief(document),
                "current_version_label": (
                    version.version_label if version is not None else None
                ),
                "has_structured_data": bool(data.get("items")),
            }
        )
    return rows


async def _resolve_spec_document(
    db: AsyncSession, standard: CoaStandard
) -> tuple[Document | None, str | None, list[dict[str, Any]]]:
    """定质量标准：手工指定优先；否则按标准码的数字段找，唯一命中才用。

    返回 (台账, 匹配方式 manual/auto/None, 候选清单)。候选清单只在没定到时有值：
    数字段命中多份时是那几份，否则是全部可选台账，供人工选。
    """
    if standard.spec_document_id is not None:
        document = await get_document(db, standard.spec_document_id)
        if document is not None:
            doc_type = await get_document_type(db, document.document_type_id)
            if (
                document.status != RecordStatus.ACTIVE.value
                or doc_type is None
                or doc_type.code != SPECIFICATION_TYPE_CODE
            ):
                document = None
        return document, "manual", []
    type_id = await _spec_type_id(db)
    if type_id is None:
        return None, None, []
    documents = await list_documents_with_current(db, document_type_id=type_id)
    match = _DIGIT_SEGMENT_RE.search(standard.code or "")
    if match is None:
        return None, None, [_brief(document) for document in documents]
    segment = re.escape(match.group(1))
    hits = [
        document
        for document in documents
        if re.search(rf"(?<!\d){segment}(?!\d)", document.document_no)
    ]
    if len(hits) == 1:
        return hits[0], "auto", []
    return None, None, [_brief(document) for document in (hits or documents)]


@dataclass(frozen=True)
class _SpecSource:
    """对齐的依据：定到的质量标准台账、它的现行版本和项目行（没有就都是空）。"""

    document: Document | None
    matched_by: str | None
    candidates: list[dict[str, Any]]
    version: DocumentVersion | None
    rows: list[dict[str, Any]]


async def _load_spec(db: AsyncSession, standard: CoaStandard) -> _SpecSource:
    document, matched_by, candidates = await _resolve_spec_document(db, standard)
    if document is None:
        return _SpecSource(None, None, candidates, None, [])
    version = (
        await get_version(db, document.current_version_id)
        if document.current_version_id
        else None
    )
    data = (version.structured_data if version is not None else None) or {}
    raw_items = data.get("items")
    rows = (
        [row for row in raw_items if isinstance(row, dict)]
        if isinstance(raw_items, list)
        else []
    )
    return _SpecSource(document, matched_by, candidates, version, rows)


def _reason(source: _SpecSource, standard: CoaStandard) -> str | None:
    """为什么没法对齐：没定到质量标准 / 没有现行版本 / 没有项目行；能对齐返回 None。"""
    if source.document is None:
        return (
            REASON_MISSING if standard.spec_document_id is not None else REASON_NO_MATCH
        )
    if source.version is None:
        return REASON_NO_CURRENT_VERSION
    if not source.rows:
        return REASON_NO_STRUCTURED_DATA
    return None


def _spec_brief(source: _SpecSource) -> dict[str, Any] | None:
    if source.document is None:
        return None
    return {
        **_brief(source.document),
        "version_label": (
            source.version.version_label if source.version is not None else None
        ),
        "version_id": str(source.version.id) if source.version is not None else None,
        "matched_by": source.matched_by,
    }


_TRAILING_ANNOTATION_RE = re.compile(r"\s*[\(（\[【].*[\)）\]】]\s*$")


def _strip_trailing_annotation(value: str) -> str:
    """去掉名称末尾的括号标注，例如「杂质A (RRT≈0.82)」→「杂质A」。"""
    text = normalize(value).strip()
    while (match := _TRAILING_ANNOTATION_RE.search(text)) and match.start() > 0:
        text = text[: match.start()].rstrip()
    return text


def _index(
    rows: list[dict[str, Any]], key: str
) -> tuple[dict[str, list[int]], dict[str, list[int]]]:
    """归一化名称 → 下标；另列去掉末尾括号标注后的名称，供精确名缺失时兜底。"""
    index: dict[str, list[int]] = {}
    annotated: dict[str, list[int]] = {}
    for position, row in enumerate(rows):
        raw = str(row.get(key) or "")
        if code := item_code(raw):
            index.setdefault(code, []).append(position)
            base = item_code(_strip_trailing_annotation(raw))
            if base and base != code:
                annotated.setdefault(base, []).append(position)
    return index, annotated


def _lookup(
    index: dict[str, list[int]], annotated: dict[str, list[int]], code: str
) -> list[int]:
    """按归一化名取行：先精确；取不到再看质量标准项目名是否只多了一段括号标注
    （COA「杂质A」↔ 质量标准「杂质A (RRT≈0.82)」）。"""
    if not code:
        return []
    if exact := index.get(code):
        return exact
    return annotated.get(code, [])


def _codes_of(rows: list[dict[str, Any]], positions: Iterable[int]) -> list[str]:
    """这些行上的检验方法编号：去空、转大写、去重，保持行序。"""
    codes: list[str] = []
    for position in positions:
        code = str(rows[position].get("method_code") or "").strip().upper()
        if code and code not in codes:
            codes.append(code)
    return codes


def _row_no(row: dict[str, Any], position: int) -> int:
    """给模型看的行号：用结构化数据里的 row_no，没有就按顺序。"""
    value = row.get("row_no")
    return value if isinstance(value, int) else position + 1


def _item_row(item: CoaStandardItem) -> dict[str, Any]:
    return {
        "item_id": str(item.id),
        "name_cn": item.name_cn,
        "name_en": item.name_en,
        "spec_text": item.spec_text,
        # None = 还没对齐过；[] = 对过、质量标准里没有
        "method_codes": list(item.method_codes)
        if item.method_codes is not None
        else None,
    }


def _require_ai() -> None:
    """AI 对齐必须配置了模型；没配置是部署问题，返回 503 而不是 500。"""
    settings = get_settings()
    if not settings.QA_AI_ENABLED or not settings.QA_AI_API_KEY:
        raise AppException(
            status_code=503, message="AI 服务未配置，暂时无法使用 AI 对齐"
        )


async def get_spec_methods(db: AsyncSession, standard_id: uuid.UUID) -> dict[str, Any]:
    """客户标准各项目已保存的检验方法 SOP 号，以及依据的质量标准现状。读取不调模型。"""
    standard = await get_standard_or_404(db, standard_id)
    items = await repo.list_items(db, standard_id)
    source = await _load_spec(db, standard)
    filled = any(item.method_codes is not None for item in items)
    # 对齐之后质量标准换过现行版本：存下的方法编号是按旧版本填的，提示重新对齐
    stale = (
        filled
        and standard.method_spec_version_id is not None
        and source.version is not None
        and source.version.id != standard.method_spec_version_id
    )
    method_version = (
        await get_version(db, standard.method_spec_version_id)
        if standard.method_spec_version_id is not None
        else None
    )
    return {
        "standard_id": str(standard.id),
        "spec_document_id": (
            str(standard.spec_document_id) if standard.spec_document_id else None
        ),
        "spec_document": _spec_brief(source),
        "reason": _reason(source, standard),
        "candidates": source.candidates,
        "method_spec_version_label": (
            method_version.version_label if method_version is not None else None
        ),
        "method_spec_version_id": (
            str(standard.method_spec_version_id)
            if standard.method_spec_version_id is not None
            else None
        ),
        "stale": stale,
        # 质量标准现行版本里出现过的全部方法编号：手工填写时的候选
        "method_codes": _codes_of(source.rows, range(len(source.rows))),
        "rows": [_item_row(item) for item in items],
    }


async def _ai_align(
    pending: list[CoaStandardItem],
    rows: list[dict[str, Any]],
    *,
    taken: set[int],
) -> dict[uuid.UUID, list[int]]:
    """模型对齐：COA 的每个项目对应质量标准的哪几行。返回 {项目 id: [行下标, ...]}。

    只把按名字对剩下的项目和还没被认领的质量标准行交给模型。模型给出的话不作数：
    行号不在清单里的丢掉，一个都没剩的项目就是不匹配。
    """
    available = {
        position: _row_no(row, position)
        for position, row in enumerate(rows)
        if position not in taken
    }
    document = json.dumps(
        {
            "coa_items": [
                {
                    "i": index,
                    "name_cn": item.name_cn,
                    "name_en": item.name_en,
                    "spec_text": item.spec_text,
                }
                for index, item in enumerate(pending)
            ],
            "spec_items": [
                {
                    "row": row_no,
                    **{
                        key: rows[position].get(key)
                        for key in (
                            "name_cn",
                            "name_en",
                            "method_code",
                            "method_source",
                        )
                    },
                }
                for position, row_no in available.items()
            ],
        },
        ensure_ascii=False,
    )
    try:
        async with asyncio.timeout(_ALIGN_TIMEOUT):
            async with ai_parse.ai_client() as client:
                payload = await ai_parse._chat_extract(
                    client,
                    document,
                    _ALIGN_PROMPT,
                    require_key="items",
                    max_tokens=_ALIGN_MAX_TOKENS,
                )
                # _chat_extract 已经查过一次；这里再查，免得换个调用方式就静默变成「全没对上」
                if not isinstance(payload.get("items"), list):
                    raise ValueError("模型输出缺少 items 数组")
    except TimeoutError as exc:
        raise AppException(status_code=502, message="AI 对齐超时，请稍后重试") from exc
    except AppException:
        raise
    except Exception as exc:
        raise AppException(status_code=502, message="AI 对齐失败，请稍后重试") from exc

    position_of = {row_no: position for position, row_no in available.items()}
    hits: dict[uuid.UUID, list[int]] = {}
    for entry in payload.get("items") or []:
        if not isinstance(entry, dict):
            continue
        index, row_nos = entry.get("i"), entry.get("rows")
        if not isinstance(index, int) or not 0 <= index < len(pending):
            continue
        if not isinstance(row_nos, list):
            continue
        positions = [position_of[n] for n in row_nos if n in position_of]
        if positions:
            hits.setdefault(pending[index].id, []).extend(positions)
    return {item_id: sorted(set(found)) for item_id, found in hits.items()}


async def align_spec_methods(
    db: AsyncSession, standard_id: uuid.UUID
) -> dict[str, Any]:
    """按质量标准给每个项目找检验方法：先按名字对，剩下的交给模型。只出提案，不落库。"""
    standard = await get_standard_or_404(db, standard_id)
    source = await _load_spec(db, standard)
    if reason := _reason(source, standard):
        raise AppException(
            status_code=422, message=f"没有可对齐的质量标准：{_REASON_TEXT[reason]}"
        )
    _require_ai()
    items = await repo.list_items(db, standard_id)
    rows = source.rows
    by_cn, by_cn_annotated = _index(rows, "name_cn")
    by_en, by_en_annotated = _index(rows, "name_en")
    positions_of: dict[uuid.UUID, list[int]] = {}
    pending: list[CoaStandardItem] = []
    for item in items:
        positions = _lookup(by_cn, by_cn_annotated, item_code(item.name_cn)) or _lookup(
            by_en, by_en_annotated, item_code(item.name_en or "")
        )
        if positions:
            positions_of[item.id] = positions
        else:
            pending.append(item)
    sources = {item.id: "name" for item in items if item.id in positions_of}
    if pending:
        ai_hits = await _ai_align(
            pending, rows, taken={p for found in positions_of.values() for p in found}
        )
        positions_of.update(ai_hits)
        sources.update({item_id: "ai" for item_id in ai_hits})
    return {
        "spec_document": _spec_brief(source),
        "spec_version_id": str(source.version.id) if source.version else None,
        # 质量标准现行版本里出现过的全部方法编号：手工修改时的候选
        "method_codes": _codes_of(rows, range(len(rows))),
        "rows": [
            {
                **_item_row(item),
                "method_codes": (
                    _codes_of(rows, positions_of[item.id])
                    if item.id in positions_of
                    # 没对上的保持未填，交人工处理
                    else None
                ),
                # name = 按名字对的；ai = 模型对的；None = 没对上
                "source": sources.get(item.id),
                "spec_names": [
                    rows[position].get("name_cn")
                    for position in positions_of.get(item.id, [])
                ],
            }
            for item in items
        ],
        "name_matched": sum(1 for value in sources.values() if value == "name"),
        "ai_matched": sum(1 for value in sources.values() if value == "ai"),
    }


def _normalize_codes(codes: list[str]) -> list[str]:
    """手工填写的编号规整：去空白、转大写、去重、去掉空串。"""
    result: list[str] = []
    for code in codes:
        value = str(code).strip().upper()
        if value and value not in result:
            result.append(value)
    return result


async def save_spec_methods(
    db: AsyncSession,
    standard_id: uuid.UUID,
    *,
    items: list[tuple[uuid.UUID, list[str]]],
    spec_version_id: uuid.UUID | None,
    user: User | None,
) -> dict[str, Any]:
    """保存各项目的检验方法 SOP 号（对齐结果经人工确认，或手工填写）。

    只动载荷里给出的项目；spec_version_id 记下这次是按质量标准的哪个版本填的，
    质量标准以后换了现行版本，页面据此提示重新对齐。
    """
    standard = await get_standard_or_404(db, standard_id)
    if spec_version_id is not None and await get_version(db, spec_version_id) is None:
        raise AppException(status_code=422, message="质量标准版本不存在")
    by_id = {item.id: item for item in await repo.list_items(db, standard_id)}
    actor = _actor_id(user)
    for item_id, codes in items:
        item = by_id.get(item_id)
        if item is None:
            raise AppException(
                status_code=422,
                message="有项目已不在本标准里（可能刚被替换），请刷新后重试",
            )
        item.method_codes = _normalize_codes(codes)
        item.updated_by = actor
    standard.method_spec_version_id = spec_version_id
    standard.updated_by = actor
    await db.flush()
    return await get_spec_methods(db, standard_id)


__all__ = [
    "COA_ALIGN_PROMPT_VERSION",
    "REASON_MISSING",
    "REASON_NO_CURRENT_VERSION",
    "REASON_NO_STRUCTURED_DATA",
    "REASON_NO_MATCH",
    "align_spec_methods",
    "get_spec_methods",
    "list_spec_documents",
    "save_spec_methods",
    "validate_spec_document",
]
