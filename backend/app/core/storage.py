"""MinIO / S3-compatible object storage service — 模块级 bucket 隔离。

每个模块拥有独立 bucket：{MINIO_BUCKET_PREFIX}-{module}，例如：
    dazah-equipment、dazah-production、dazah-quality。

所有文件访问通过后端代理，浏览器不需要直连 MinIO——只需一个端点。

Usage:
    from app.core.storage import upload_object, get_object, delete_object, is_enabled

    if is_enabled():
        upload_object("equipment", "inspection/abc.jpg", data, len(data), "image/jpeg")
        data, ct = get_object("equipment", "inspection/abc.jpg")
        delete_object("equipment", "inspection/abc.jpg")
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime
from io import BytesIO
from typing import TYPE_CHECKING, BinaryIO

from app.core.config import get_settings

if TYPE_CHECKING:
    from minio import Minio
    from urllib3.response import BaseHTTPResponse

logger = logging.getLogger(__name__)

_client: Minio | None = None
_enabled: bool | None = None
_known_buckets: set[str] = set()


@dataclass(frozen=True, slots=True)
class ObjectStatInfo:
    """对象元信息（stat_object_info 的返回；本地回退分支也用它）。"""

    size: int
    etag: str
    content_type: str
    last_modified: datetime | None = None


def _init() -> None:
    global _client, _enabled
    if _enabled is not None:
        return
    settings = get_settings()
    _enabled = settings.MINIO_ENABLED
    if _enabled:
        from minio import Minio
        _client = Minio(
            endpoint=settings.MINIO_ENDPOINT,
            access_key=settings.MINIO_ACCESS_KEY,
            secret_key=settings.MINIO_SECRET_KEY,
            secure=settings.MINIO_SECURE,
        )


def _get_client() -> Minio | None:
    _init()
    return _client if _enabled else None


def _module_bucket(module: str) -> str:
    return f"{get_settings().MINIO_BUCKET_PREFIX}-{module}"


def _ensure_bucket(module: str) -> None:
    client = _get_client()
    if client is None:
        return
    bucket = _module_bucket(module)
    if bucket in _known_buckets:
        return
    try:
        if not client.bucket_exists(bucket):
            client.make_bucket(bucket)
            logger.info("Created MinIO bucket: %s", bucket)
        _known_buckets.add(bucket)
    except Exception:
        logger.exception("Failed to ensure MinIO bucket: %s", bucket)


def upload_object(
    module: str,
    object_key: str,
    data: bytes,
    length: int,
    content_type: str = "application/octet-stream",
) -> str:
    """上传对象，返回 object_key。"""
    client = _get_client()
    if client is None:
        raise RuntimeError("MinIO is not enabled")
    _ensure_bucket(module)
    client.put_object(
        bucket_name=_module_bucket(module),
        object_name=object_key,
        data=BytesIO(data),
        length=length,
        content_type=content_type,
    )
    return object_key


def get_object(module: str, object_key: str) -> tuple[bytes, str] | None:
    """读取对象，返回 (data, content_type)；不存在返回 None。"""
    client = _get_client()
    if client is None:
        return None
    from minio.error import S3Error
    try:
        resp = client.get_object(
            bucket_name=_module_bucket(module),
            object_name=object_key,
        )
        data = resp.read()
        ct = resp.getheader("Content-Type") or "application/octet-stream"
        resp.close()
        resp.release_conn()
        return data, ct
    except S3Error:
        return None


def upload_file_object(
    module: str,
    object_key: str,
    file_path: str | BinaryIO,
    content_type: str = "application/octet-stream",
) -> str:
    """按文件路径上传对象（不经内存），返回 object_key。"""
    client = _get_client()
    if client is None:
        raise RuntimeError("MinIO is not enabled")
    _ensure_bucket(module)
    client.fput_object(
        bucket_name=_module_bucket(module),
        object_name=object_key,
        file_path=str(file_path),
        content_type=content_type,
    )
    return object_key


def stat_object_info(module: str, object_key: str) -> ObjectStatInfo | None:
    """取对象元信息（大小、ETag、类型、修改时间）；不存在返回 None。"""
    client = _get_client()
    if client is None:
        return None
    from minio.error import S3Error
    try:
        stat = client.stat_object(
            bucket_name=_module_bucket(module),
            object_name=object_key,
        )
    except S3Error:
        return None
    return ObjectStatInfo(
        size=stat.size or 0,
        etag=stat.etag or "",
        content_type=stat.content_type or "application/octet-stream",
        last_modified=stat.last_modified,
    )


def get_object_range(
    module: str, object_key: str, offset: int, length: int
) -> BaseHTTPResponse | None:
    """按范围读对象，返回流式响应；**调用方负责 close 与 release_conn**。

    返回的是 urllib3 的响应对象（有 getheader/release_conn，但不是 BinaryIO）。
    不存在返回 None。响应头里的 Content-Type 与 Content-Range 由调用方按需取。
    """
    client = _get_client()
    if client is None:
        return None
    from minio.error import S3Error
    try:
        return client.get_object(
            bucket_name=_module_bucket(module),
            object_name=object_key,
            offset=offset,
            length=length,
        )
    except S3Error:
        return None


def download_object_to_file(module: str, object_key: str, dest_path: str) -> bool:
    """下载对象到本地文件（fget_object）；不存在返回 False。"""
    client = _get_client()
    if client is None:
        raise RuntimeError("MinIO is not enabled")
    from minio.error import S3Error
    try:
        client.fget_object(
            bucket_name=_module_bucket(module),
            object_name=object_key,
            file_path=str(dest_path),
        )
    except S3Error:
        return False
    return True


def delete_object(module: str, object_key: str) -> None:
    """删除对象。"""
    client = _get_client()
    if client is None:
        raise RuntimeError("MinIO is not enabled")
    client.remove_object(
        bucket_name=_module_bucket(module),
        object_name=object_key,
    )


def list_objects(module: str, prefix: str = "") -> list[str]:
    """列出对象键（可选前缀过滤）。MinIO 未启用返回空列表。"""
    client = _get_client()
    if client is None:
        return []
    try:
        objs = client.list_objects(
            bucket_name=_module_bucket(module),
            prefix=prefix,
        )
        return [o.object_name for o in objs]
    except Exception:
        logger.exception("Failed to list MinIO objects: %s/%s", module, prefix)
        return []


def parse_minio_uri(uri: str) -> tuple[str, str] | None:
    """解析 minio://{module}/{object_key}，返回 (module, object_key)。

    module 段对应 bucket（实际名为 {MINIO_BUCKET_PREFIX}-{module}），
    object_key 是 bucket 内的对象键。格式不符（缺 module/key 段）返回 None。
    """
    if not uri.startswith("minio://"):
        return None
    module, sep, object_key = uri[len("minio://"):].partition("/")
    if not sep or not module or not object_key:
        return None
    return module, object_key


def is_enabled() -> bool:
    _init()
    return _enabled or False
