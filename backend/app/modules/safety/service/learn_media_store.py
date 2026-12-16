"""在线学习媒体的存储封装：存储键格式、线程池调用、临时目录与清理。

业务代码不直接 import ``app.core``——同步的存储调用全部进线程池（不卡事件
循环），键的拼装、临时目录的创建与清理都收在这里。存储键形如
``learn/{媒体id}/original.{ext}``、``learn/{媒体id}/video.mp4``、
``learn/{媒体id}/cover.jpg``。
"""

from __future__ import annotations

import logging
import shutil
import uuid
from collections.abc import Iterable
from pathlib import Path
from typing import TYPE_CHECKING, BinaryIO

from starlette.concurrency import run_in_threadpool

from app.core import file_storage
from app.core.storage import ObjectStatInfo

if TYPE_CHECKING:
    from urllib3.response import BaseHTTPResponse

logger = logging.getLogger(__name__)

_MODULE = "safety"
#: 临时目录段：local_root("safety")/tmp/{媒体id}——私有前缀内，不会被 /uploads 暴露
_TMP_SEGMENT = "tmp"


def original_key(media_id: uuid.UUID, extension: str) -> str:
    return f"learn/{media_id}/original.{extension}"


def processed_key(media_id: uuid.UUID) -> str:
    return f"learn/{media_id}/video.mp4"


def cover_key(media_id: uuid.UUID) -> str:
    return f"learn/{media_id}/cover.jpg"


def tmp_dir(media_id: uuid.UUID) -> Path:
    """本次上传/处理的临时目录（不存在则创建）。"""
    path = file_storage.local_root(_MODULE) / _TMP_SEGMENT / str(media_id)
    path.mkdir(parents=True, exist_ok=True)
    return path


def tmp_path_of(media_id: uuid.UUID) -> Path:
    """临时目录的路径（不创建——清理用）。"""
    return file_storage.local_root(_MODULE) / _TMP_SEGMENT / str(media_id)


def remove_tmp_dir(media_id: uuid.UUID) -> None:
    """删掉本次上传/处理的临时目录（不存在也安全）。"""
    shutil.rmtree(tmp_path_of(media_id), ignore_errors=True)


def cleanup_tmp_dirs(older_than_days: float = 1.0) -> int:
    """清理 ``tmp`` 下的残留目录（进程被杀留下的），返回删掉的个数。"""
    root = file_storage.local_root(_MODULE) / _TMP_SEGMENT
    if not root.is_dir():
        return 0
    cutoff = _now_ts() - older_than_days * 86400
    removed = 0
    for entry in root.iterdir():
        try:
            if entry.stat().st_mtime < cutoff:
                shutil.rmtree(entry, ignore_errors=True)
                removed += 1
        except OSError:
            continue
    return removed


def _now_ts() -> float:
    from app.core.time import now

    return now().timestamp()


async def store_from_file(key: str, source: Path, content_type: str) -> str:
    """按文件路径写入对象（本地分支把文件移到位；MinIO 分支直传），返回 key。"""
    return await run_in_threadpool(
        file_storage.store_object_from_file, _MODULE, key, str(source), content_type
    )


async def store_bytes(key: str, data: bytes, content_type: str) -> str:
    """按字节写入对象（人脸底照/抓拍这类小文件用），返回 key。"""
    return await run_in_threadpool(file_storage.store_object, _MODULE, key, data, content_type)


async def read_bytes(key: str) -> tuple[bytes, str] | None:
    """整读一个小对象（底照发给比对前要用原字节）；返回 (字节, content_type)。"""
    return await run_in_threadpool(file_storage.read_object, _MODULE, key)


async def read_range(
    key: str, offset: int, length: int
) -> tuple[BinaryIO | BaseHTTPResponse, str, int] | None:
    """按范围读对象，返回 (流, content_type, 总大小)；流由调用方关闭释放。"""
    return await run_in_threadpool(
        file_storage.read_object_range, _MODULE, key, offset, length
    )


async def stat_key(key: str) -> ObjectStatInfo | None:
    return await run_in_threadpool(file_storage.stat_object, _MODULE, key)


async def download_to_tmp(key: str, dest: Path) -> bool:
    """下载对象到临时目录的文件（处理管线取原片用）。"""
    return await run_in_threadpool(file_storage.download_object, _MODULE, key, str(dest))


async def delete_keys(keys: Iterable[str]) -> list[str]:
    """尽力删除一组存储对象；**返回删除失败的键**（清理轮据此决定要不要再试）。

    换媒体释放的旧对象也走这里；失败只记日志，不阻塞操作。
    """
    failed: list[str] = []
    for key in keys:
        try:
            await run_in_threadpool(file_storage.cleanup_object, _MODULE, key)
        except Exception:
            logger.exception("safety 媒体存储对象删除失败：%s", key)
            failed.append(key)
    return failed
