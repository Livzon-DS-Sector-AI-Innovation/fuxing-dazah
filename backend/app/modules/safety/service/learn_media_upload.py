"""媒体上传：先落临时文件、再整体入库；任何环节都不把文件读进内存。

顺序（照开发提示词 D 的做法建议）：建「上传中」记录并先提交（进程被杀留下的
记录由处理轮顺带清理）→ 边读边写临时目录、边算 SHA-256 → 校验（非空、魔数）
→ 整体入存储（MinIO 分支上传成功才删临时；本地分支直接改名到位）→ 记录改
「待处理」。任何一步失败：删临时目录、软删记录、已入存储的对象尽力删——
不留半截。
"""

from __future__ import annotations

import hashlib
import logging
import uuid
from pathlib import Path

from fastapi import Request, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from app.core.exceptions import AppException
from app.core.file_storage import magic_matches, safe_filename
from app.modules.safety.constants import (
    LESSON_DOC,
    LESSON_VIDEO,
    MEDIA_PENDING,
    MEDIA_UPLOADING,
)
from app.modules.safety.models import LearnMedia
from app.modules.safety.service import learn_media_store

logger = logging.getLogger(__name__)

#: 扩展名 → (媒体类型, 入库 MIME)。浏览器送来的 content_type 不可靠，不作为依据。
ALLOWED_MEDIA: dict[str, tuple[str, str]] = {
    ".mp4": (LESSON_VIDEO, "video/mp4"),
    ".mov": (LESSON_VIDEO, "video/quicktime"),
    ".pdf": (LESSON_DOC, "application/pdf"),
    ".jpg": (LESSON_DOC, "image/jpeg"),
    ".jpeg": (LESSON_DOC, "image/jpeg"),
    ".png": (LESSON_DOC, "image/png"),
}

#: 流式写盘的读块大小（1MB）
CHUNK_SIZE = 1024 * 1024

_SIZE_LIMIT_MESSAGE = "文件超过单个媒体上限 {label}"


async def upload_media(
    db: AsyncSession,
    request: Request,
    *,
    filename: str,
    max_bytes: int,
) -> LearnMedia:
    """流式接收一个媒体文件，处理完返回「待处理」状态的记录。"""
    declared = _declared_length(request)
    max_label = f"{max_bytes // (1024 * 1024)}MB" if max_bytes % (1024 * 1024) == 0 else f"{max_bytes}B"
    if declared > max_bytes:
        raise AppException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            message=_SIZE_LIMIT_MESSAGE.format(label=max_label),
        )

    safe_name = safe_filename(filename, "media")
    extension = Path(safe_name).suffix.lower()
    mapping = ALLOWED_MEDIA.get(extension)
    if mapping is None:
        raise AppException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            message="仅支持 mp4/mov 视频与 pdf/jpg/png 教材附件",
        )
    media_type, content_type = mapping

    media_id = uuid.uuid4()
    key = learn_media_store.original_key(media_id, extension[1:])
    media = LearnMedia(
        id=media_id,
        media_type=media_type,
        original_filename=safe_name,
        extension=extension[1:],
        content_type=content_type,
        size_bytes=0,
        sha256="",
        original_key=key,
        status=MEDIA_UPLOADING,
    )
    db.add(media)
    await db.flush()
    # 先提交「上传中」：上传中途进程被杀，处理轮才能按状态扫到并清理
    await db.commit()

    target = learn_media_store.tmp_dir(media_id) / "upload.bin"
    stored = False
    try:
        hasher, actual = await _stream_to_file(request, target, max_bytes)
        if actual == 0:
            raise AppException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, message="附件不能为空"
            )
        if actual < declared:
            raise AppException(
                status_code=status.HTTP_400_BAD_REQUEST,
                message="上传中断：收到的字节数少于声明的 Content-Length",
            )
        head = await run_in_threadpool(_read_head, target)
        if not magic_matches(extension, head):
            raise AppException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                message="附件内容与扩展名不匹配或文件已损坏",
            )
        await learn_media_store.store_from_file(key, target, content_type)
        stored = True
        learn_media_store.remove_tmp_dir(media_id)

        media.size_bytes = actual
        media.sha256 = hasher.hexdigest()
        media.status = MEDIA_PENDING
        await db.flush()
        # UPDATE 后 re-fetch（CLAUDE.md 铁律），返回最新一行
        refreshed = await _refetch(db, media_id)
        assert refreshed is not None  # 同事务内刚写过，不可能没有
        return refreshed
    except Exception:
        await _cleanup_failed(db, media_id)
        if stored:
            await learn_media_store.delete_keys([key])
        learn_media_store.remove_tmp_dir(media_id)
        raise


def _declared_length(request: Request) -> int:
    declared = request.headers.get("content-length")
    if declared is None or not declared.strip().isdigit():
        raise AppException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            message="上传必须带 Content-Length 请求头（不支持分块传输）",
        )
    size = int(declared.strip())
    if size <= 0:
        raise AppException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, message="附件不能为空"
        )
    return size


async def _stream_to_file(
    request: Request, target: Path, max_bytes: int
) -> tuple[hashlib._Hash, int]:
    """边读边写临时文件、边算 SHA-256；读到超限立刻停。"""
    hasher = hashlib.sha256()
    actual = 0
    with target.open("wb") as sink:
        async for chunk in request.stream():
            actual += len(chunk)
            if actual > max_bytes:
                raise AppException(
                    status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                    message=_SIZE_LIMIT_MESSAGE.format(
                        label=f"{max_bytes // (1024 * 1024)}MB"
                        if max_bytes % (1024 * 1024) == 0
                        else f"{max_bytes}B"
                    ),
                )
            hasher.update(chunk)
            await run_in_threadpool(sink.write, chunk)
    return hasher, actual


def _read_head(path: Path, count: int = 16) -> bytes:
    with path.open("rb") as handle:
        return handle.read(count)


async def _refetch(db: AsyncSession, media_id: uuid.UUID) -> LearnMedia | None:
    stmt = select(LearnMedia).where(LearnMedia.id == media_id)
    return (await db.execute(stmt)).scalar_one_or_none()


async def get_media(db: AsyncSession, media_id: uuid.UUID) -> LearnMedia | None:
    """媒体详情；软删的不算。"""
    stmt = select(LearnMedia).where(
        LearnMedia.id == media_id,
        LearnMedia.is_deleted.is_(False),
    )
    return (await db.execute(stmt)).scalar_one_or_none()


async def list_media(
    db: AsyncSession,
    *,
    media_type: str | None = None,
    status: str | None = None,
    keyword: str | None = None,
    page: int = 1,
    page_size: int = 50,
) -> tuple[list[LearnMedia], int]:
    """媒体列表（编辑页「选已有的媒体」用；按更新时间倒序）。"""
    from sqlalchemy import func as sa_func  # noqa: PLC0415

    stmt = select(LearnMedia).where(LearnMedia.is_deleted.is_(False))
    if media_type:
        stmt = stmt.where(LearnMedia.media_type == media_type)
    if status:
        stmt = stmt.where(LearnMedia.status == status)
    if keyword:
        stmt = stmt.where(LearnMedia.original_filename.ilike(f"%{keyword}%"))
    total = int(
        (await db.execute(select(sa_func.count()).select_from(stmt.subquery()))).scalar_one()
    )
    rows = (
        await db.execute(
            stmt.order_by(LearnMedia.updated_at.desc(), LearnMedia.id)
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
    ).scalars()
    return list(rows), total


async def _cleanup_failed(db: AsyncSession, media_id: uuid.UUID) -> None:
    """失败清理：软删记录并提交（记录是先提交过的，回滚收不掉它）。"""
    from sqlalchemy import update as sa_update

    await db.execute(
        sa_update(LearnMedia).where(LearnMedia.id == media_id).values(is_deleted=True)
    )
    await db.commit()
