"""媒体取流：Range 解析、ETag/304/If-Range、本地与 MinIO 双分支统一出口。

取流接口只认 cookie 登录态（``<video>`` 标签带不了请求头）。范围语义：
单范围回 206＋``Content-Range``（``bytes=N-``、``bytes=-N`` 都认）；越界回 416；
带了多个范围不拆、直接回 200 全量；一律带 ``Accept-Ranges: bytes``。
ETag 用所发文件的 SHA-256（库里存的）。连接必须在生成器的 ``finally`` 里
释放，HEAD 不进生成器、当场关流——iOS 会频繁中断请求，不释放会把 MinIO
连接耗光。
"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import format_datetime
from typing import TYPE_CHECKING, BinaryIO

from fastapi import Response
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.file_storage import content_disposition
from app.modules.safety.constants import LESSON_VIDEO
from app.modules.safety.models import LearnMedia
from app.modules.safety.service import learn_media_store

if TYPE_CHECKING:
    from urllib3.response import BaseHTTPResponse

    #: 按范围读出的流：本地分支是文件句柄，MinIO 分支是 urllib3 响应对象
    ObjectStream = BinaryIO | BaseHTTPResponse

logger = logging.getLogger(__name__)

STREAM_CHUNK_SIZE = 64 * 1024


@dataclass(frozen=True, slots=True)
class RangeSpec:
    """解析出的闭区间 [start, end]（end 含）。"""

    start: int
    end: int

    @property
    def length(self) -> int:
        return self.end - self.start + 1


#: 解析结果的三种形态
RANGE_FULL = "full"  # 没带/忽略 Range（含多范围）→ 200 全量
RANGE_PARTIAL = "partial"  # 单范围 → 206
RANGE_UNSATISFIABLE = "unsatisfiable"  # 越界 → 416


def parse_range(header: str | None, size: int) -> tuple[str, RangeSpec | None]:
    """按 RFC 9110 解析 Range 头；畸形头一律忽略（回全量）。

    - ``bytes=N-``：N..size-1；N ≥ size 不可满足。
    - ``bytes=-N``：末尾 N 字节；N=0 或 size=0 不可满足。
    - ``bytes=A-B``：A≤B 且 A<size；B 超尾截到 size-1。
    - 多个范围：不拆，回全量（规格如此）。
    """
    if not header:
        return RANGE_FULL, None
    text = header.strip()
    unit, _, spec = text.partition("=")
    if unit.strip().casefold() != "bytes" or not spec:
        return RANGE_FULL, None
    spec = spec.strip()
    if "," in spec:
        return RANGE_FULL, None  # 多范围：不拆
    if spec.startswith("-"):
        suffix = spec[1:].strip()
        if not suffix.isdigit():
            return RANGE_FULL, None
        n = int(suffix)
        if n <= 0 or size == 0:
            return RANGE_UNSATISFIABLE, None
        return RANGE_PARTIAL, RangeSpec(start=max(size - n, 0), end=size - 1)
    first, _, last = spec.partition("-")
    if not first.isdigit() or not last.strip().isdigit() and last.strip() != "":
        return RANGE_FULL, None
    start = int(first)
    if start >= size and size > 0:
        return RANGE_UNSATISFIABLE, None
    if size == 0:
        return RANGE_UNSATISFIABLE, None
    end = size - 1 if last.strip() == "" else min(int(last.strip()), size - 1)
    if end < start:
        return RANGE_FULL, None  # 畸形（end<start）：忽略
    return RANGE_PARTIAL, RangeSpec(start=start, end=end)


@dataclass(frozen=True, slots=True)
class ResolvedVariant:
    """一个取流变体的存储键、ETag 与响应类型。"""

    key: str
    etag: str
    content_type: str
    disposition: str | None = None  # file 变体要 inline 的文件名


def resolve_variant(media: LearnMedia, variant: str) -> ResolvedVariant | None:
    """video/file/cover → (键, ETag, Content-Type)；缺封面或缺成品返回 None。"""
    if variant == "video":
        if media.media_type != LESSON_VIDEO:
            return None
        key = media.processed_key or media.original_key
        etag = media.processed_sha256 or media.sha256
        # 未转码给原片：mov 原片的类型按原样给
        content_type = "video/mp4" if media.processed_key else media.content_type
        return ResolvedVariant(key=key, etag=etag, content_type=content_type)
    if variant == "file":
        if media.media_type == LESSON_VIDEO:
            return None
        return ResolvedVariant(
            key=media.original_key,
            etag=media.sha256,
            content_type=media.content_type,
            disposition=media.original_filename,
        )
    if variant == "cover":
        if not media.cover_key:
            return None
        return ResolvedVariant(
            key=media.cover_key,
            etag=media.cover_sha256 or "",
            content_type="image/jpeg",
        )
    return None


def _etag_matches(header_value: str | None, etag: str) -> bool:
    """``If-None-Match``：``*`` 或引号/弱比较器的列表里命中即算。"""
    if not header_value:
        return False
    if header_value.strip() == "*":
        return True
    for candidate in header_value.split(","):
        cleaned = candidate.strip()
        if cleaned.startswith("W/"):
            cleaned = cleaned[2:]
        if cleaned.strip('"') == etag:
            return True
    return False


def _http_date(moment: datetime) -> str:
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return format_datetime(moment.astimezone(UTC), usegmt=True)


def _base_headers(resolved: ResolvedVariant, last_modified: datetime) -> dict[str, str]:
    headers = {
        "ETag": f'"{resolved.etag}"',
        "Accept-Ranges": "bytes",
        "Cache-Control": "private",
        "Last-Modified": _http_date(last_modified),
    }
    if resolved.disposition:
        headers["Content-Disposition"] = content_disposition("inline", resolved.disposition)
    return headers


def _release_quietly(stream: object) -> None:
    release = getattr(stream, "release_conn", None)
    if release is not None:
        try:
            release()
        except Exception:
            logger.exception("safety 取流连接释放失败")


def _close_quietly(stream: object) -> None:
    """HEAD 不进生成器：当场关流并释放连接（与生成器 finally 的语义一致）。"""
    close = getattr(stream, "close", None)
    if close is not None:
        try:
            close()
        except Exception:
            logger.exception("safety 取流关闭失败")
    _release_quietly(stream)


def _body_iterator(stream: ObjectStream, length: int) -> Iterator[bytes]:
    """边读边回的同步生成器（Starlette 放线程池迭代）；finally 里释放连接。"""
    remaining = length
    try:
        while remaining > 0:
            chunk = stream.read(min(STREAM_CHUNK_SIZE, remaining))
            if not chunk:
                break
            remaining -= len(chunk)
            yield chunk
    finally:
        try:
            stream.close()
        except Exception:
            logger.exception("safety 取流关闭失败")
        _release_quietly(stream)


async def serve_media_stream(
    media: LearnMedia,
    *,
    variant: str,
    range_header: str | None,
    if_none_match: str | None,
    if_range: str | None,
    head_only: bool,
    db: AsyncSession,
) -> Response:
    """按变体构建取流响应（200/206/304/416）。"""
    resolved = resolve_variant(media, variant)
    if resolved is None:
        return Response(status_code=404)
    stat = await learn_media_store.stat_key(resolved.key)
    if stat is None:
        return Response(status_code=404)  # 记录在、对象没了：按不存在处理
    size = stat.size
    headers = _base_headers(resolved, media.updated_at)

    if _etag_matches(if_none_match, resolved.etag):
        headers["ETag"] = f'"{resolved.etag}"'
        return Response(status_code=304, headers=headers)

    # If-Range：给出的 ETag 对不上就回全量（对得上照常按 Range 处理）
    effective_range = range_header
    if if_range:
        given = if_range.strip()
        if given != f'"{resolved.etag}"' and given != resolved.etag:
            effective_range = None

    kind, spec = parse_range(effective_range, size)
    if kind == RANGE_UNSATISFIABLE:
        headers["Content-Range"] = f"bytes */{size}"
        return Response(status_code=416, headers=headers)

    if kind == RANGE_PARTIAL and spec is not None:
        fetched = await learn_media_store.read_range(resolved.key, spec.start, spec.length)
        if fetched is None:
            return Response(status_code=404)
        stream, content_type, _total = fetched
        headers["Content-Range"] = f"bytes {spec.start}-{spec.end}/{size}"
        headers["Content-Length"] = str(spec.length)
        if head_only:
            _close_quietly(stream)
            body: tuple[()] | Iterator[bytes] = ()
        else:
            body = _body_iterator(stream, spec.length)
        return StreamingResponse(
            body,
            status_code=206,
            media_type=content_type,
            headers=headers,
        )

    # 全量 200
    headers["Content-Length"] = str(size)
    if size == 0:
        return Response(status_code=200, media_type=resolved.content_type, headers=headers)
    fetched = await learn_media_store.read_range(resolved.key, 0, size)
    if fetched is None:
        return Response(status_code=404)
    stream, content_type, _total = fetched
    if head_only:
        _close_quietly(stream)
        body = ()
    else:
        body = _body_iterator(stream, size)
    return StreamingResponse(
        body,
        status_code=200,
        media_type=content_type,
        headers=headers,
    )
