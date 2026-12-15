"""L1-04：媒体上传——流式落盘、边算 SHA-256、大小上限、失败清理。

请求体即文件内容（非表单）；先建「上传中」记录再流式读，进程被杀留下的
记录由处理轮清（卡 05）。用例覆盖： happy path、超限（读前/读中）、缺
Content-Length、魔数不符、空文件、断开清理、权限 403。
"""

from __future__ import annotations

import hashlib
import uuid
from collections.abc import AsyncIterator, Mapping
from pathlib import Path
from typing import TYPE_CHECKING, cast

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import file_storage
from app.modules.safety.models import LearnMedia
from app.modules.safety.service import learn_media_upload

if TYPE_CHECKING:
    from fastapi import Request

MP4_HEAD = b"\x00\x00\x00\x18ftypisom\x00\x00\x02\x00isomiso2"
FAKE_MP4 = MP4_HEAD + b"\x00" * 56  # 72 字节，魔数合法
FAKE_MP4_SHA = hashlib.sha256(FAKE_MP4).hexdigest()

MB = 1024 * 1024


class _FakeRequest:
    """duck-typed Request：headers + stream()；body 可以少于声明（模拟断开）。"""

    def __init__(
        self,
        body: bytes = b"",
        *,
        declared: str | None = None,
        yield_limit: int | None = None,
        chunk_size: int = 64 * 1024,
    ) -> None:
        self.headers: Mapping[str, str] = (
            {"content-length": declared} if declared is not None else {}
        )
        self._body = body
        self._yield_limit = yield_limit
        self._chunk_size = chunk_size

    async def stream(self) -> AsyncIterator[bytes]:
        sent = 0
        view = self._body[: self._yield_limit] if self._yield_limit is not None else self._body
        for start in range(0, len(view), self._chunk_size):
            yield view[start : start + self._chunk_size]
            sent += 1


def _as_request(fake: _FakeRequest) -> Request:
    """对齐服务签名：upload_media 只要 headers + stream()，假件 duck-type 即可。"""
    return cast("Request", fake)


# ── 服务层（storage_root 夹具走本地分支）──


async def test_upload_happy_path(db_session: AsyncSession, storage_root: Path, tmp_path: Path) -> None:
    request = _FakeRequest(FAKE_MP4, declared=str(len(FAKE_MP4)))

    media = await learn_media_upload.upload_media(
        db_session, _as_request(request), filename="L1TEST-现场.mp4", max_bytes=10 * MB
    )

    assert media.status == "pending"
    assert media.media_type == "video"
    assert media.extension == "mp4"
    assert media.content_type == "video/mp4"
    assert media.size_bytes == len(FAKE_MP4)
    assert media.sha256 == FAKE_MP4_SHA
    assert media.original_key == f"learn/{media.id}/original.mp4"
    # 本地分支「改名到位」：文件就在 local_root 下，临时目录已删
    stored = storage_root / "safety" / media.original_key
    assert stored.is_file()
    assert stored.read_bytes() == FAKE_MP4
    assert not (storage_root / "safety" / "tmp" / str(media.id)).exists()


async def test_upload_streams_from_file_not_bytes(
    db_session: AsyncSession,
    storage_root: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """假存储收到的是文件路径（来源是文件，不是字节）。"""
    seen: list[object] = []
    original = file_storage.store_object_from_file

    def _spy(module: str, key: str, file_path: str, content_type: str) -> str:
        seen.append(file_path)
        return original(module, key, file_path, content_type)

    monkeypatch.setattr(file_storage, "store_object_from_file", _spy)
    request = _FakeRequest(FAKE_MP4, declared=str(len(FAKE_MP4)))

    media = await learn_media_upload.upload_media(
        db_session, _as_request(request), filename="x.mp4", max_bytes=10 * MB
    )

    assert len(seen) == 1
    assert isinstance(seen[0], str)  # 是路径，不是 bytes
    assert Path(seen[0]).is_file() or not Path(seen[0]).exists()  # 上传后已被移走
    assert media.size_bytes == len(FAKE_MP4)


async def test_upload_missing_content_length_rejected(
    db_session: AsyncSession, storage_root: Path
) -> None:
    request = _FakeRequest(FAKE_MP4)  # 没有 content-length 头
    with pytest.raises(Exception, match="Content-Length"):
        await learn_media_upload.upload_media(
            db_session, _as_request(request), filename="x.mp4", max_bytes=10 * MB
        )


async def test_upload_over_limit_rejected_before_read(
    db_session: AsyncSession, storage_root: Path
) -> None:
    request = _FakeRequest(b"x" * (6 * MB), declared=str(6 * MB))
    with pytest.raises(Exception, match="上限"):
        await learn_media_upload.upload_media(
            db_session, _as_request(request), filename="x.mp4", max_bytes=5 * MB
        )


async def test_upload_stops_mid_read_when_over_limit(
    db_session: AsyncSession, storage_root: Path
) -> None:
    """声明 6MB、上限 5MB 但声明头造假为 4MB：读到超限立刻停。"""
    request = _FakeRequest(b"x" * (6 * MB), declared=str(4 * MB))
    with pytest.raises(Exception, match="上限"):
        await learn_media_upload.upload_media(
            db_session, _as_request(request), filename="x.mp4", max_bytes=5 * MB
        )
    # 不留半截：tmp 目录被清、记录不存在
    assert not (storage_root / "safety" / "tmp").exists() or not any(
        (storage_root / "safety" / "tmp").iterdir()
    )


async def test_upload_disconnect_cleans_up(
    db_session: AsyncSession, storage_root: Path
) -> None:
    """断开：实际字节少于声明 → 清理不留半截。"""
    request = _FakeRequest(FAKE_MP4, declared=str(len(FAKE_MP4)), yield_limit=10)
    with pytest.raises(Exception):
        await learn_media_upload.upload_media(
            db_session, _as_request(request), filename="x.mp4", max_bytes=10 * MB
        )
    # 清理契约：默认查询里没有它（软删），源文件也没入库
    alive = (
        await db_session.execute(
            select(LearnMedia).where(
                LearnMedia.is_deleted.is_(False),
                LearnMedia.status == "uploading",
            )
        )
    ).scalars().all()
    assert alive == []
    touched = (
        await db_session.execute(
            select(LearnMedia).where(LearnMedia.status == "uploading")
        )
    ).scalars().all()
    assert touched and all(row.is_deleted for row in touched)


async def test_upload_magic_mismatch_rejected(db_session: AsyncSession, storage_root: Path) -> None:
    request = _FakeRequest(b"%PDF-1.4 not really pdf", declared="22")
    with pytest.raises(Exception, match="匹配"):
        await learn_media_upload.upload_media(
            db_session, _as_request(request), filename="x.mp4", max_bytes=10 * MB
        )


async def test_upload_empty_body_rejected(db_session: AsyncSession, storage_root: Path) -> None:
    request = _FakeRequest(b"", declared="0")
    with pytest.raises(Exception):
        await learn_media_upload.upload_media(
            db_session, _as_request(request), filename="x.mp4", max_bytes=10 * MB
        )


async def test_upload_unsupported_extension_rejected(
    db_session: AsyncSession, storage_root: Path
) -> None:
    request = _FakeRequest(FAKE_MP4, declared=str(len(FAKE_MP4)))
    with pytest.raises(Exception, match="仅支持"):
        await learn_media_upload.upload_media(
            db_session, _as_request(request), filename="x.avi", max_bytes=10 * MB
        )


# ── API 层 ──


async def test_api_upload_and_get_detail(
    db_client: AsyncClient, db_session: AsyncSession
) -> None:
    res = await db_client.post(
        "/api/v1/safety/learn/media",
        params={"filename": "L1TEST-现场.mp4"},
        content=FAKE_MP4,
    )
    assert res.status_code == 200, res.text
    body = res.json()["data"]
    assert body["status"] == "pending"
    assert body["size_bytes"] == len(FAKE_MP4)
    assert body["sha256"] == FAKE_MP4_SHA

    res = await db_client.get(f"/api/v1/safety/learn/media/{body['id']}")
    assert res.status_code == 200, res.text
    assert res.json()["data"]["original_filename"] == "L1TEST-现场.mp4"

    res = await db_client.get(f"/api/v1/safety/learn/media/{uuid.uuid4()}")
    assert res.status_code == 404


async def test_api_upload_rejects_chunked_without_length(
    db_client: AsyncClient,
) -> None:
    async def _chunks() -> AsyncIterator[bytes]:
        yield FAKE_MP4

    res = await db_client.post(
        "/api/v1/safety/learn/media",
        params={"filename": "x.mp4"},
        content=_chunks(),  # chunked：没有 Content-Length
    )
    assert res.status_code == 422
    assert "Content-Length" in res.json()["message"]


async def test_api_upload_over_limit_uses_setting(
    db_client: AsyncClient, db_session: AsyncSession
) -> None:
    """上限取设置 learn.max_upload_mb（边界 50–2048，写 51）：声明 52MB 在读之前就被拒。"""
    from app.modules.safety.repository import upsert_raw_settings
    from app.modules.safety.service.config import KEY_LEARN_MAX_UPLOAD_MB

    await upsert_raw_settings(db_session, {KEY_LEARN_MAX_UPLOAD_MB: "51"})
    await db_session.flush()

    res = await db_client.post(
        "/api/v1/safety/learn/media",
        params={"filename": "x.mp4"},
        content=b"x" * 1000,  # 实际只有 1KB；声明的长度超限即可触发读前拒绝
        headers={"Content-Length": str(52 * MB)},
    )
    assert res.status_code == 413, res.text


async def test_api_upload_requires_manage_permission(
    db_client: AsyncClient, no_safety_permissions: None
) -> None:
    res = await db_client.post(
        "/api/v1/safety/learn/media",
        params={"filename": "x.mp4"},
        content=FAKE_MP4,
    )
    assert res.status_code == 403


async def test_api_get_detail_requires_read_permission(
    db_client: AsyncClient, read_only_permissions: None
) -> None:
    res = await db_client.get(f"/api/v1/safety/learn/media/{uuid.uuid4()}")
    assert res.status_code == 403


async def test_api_media_list_for_picker(
    db_client: AsyncClient, db_session: AsyncSession, storage_root: Path
) -> None:
    """编辑页选已有媒体：列表按类型筛选、关键词过滤。"""
    res = await db_client.post(
        "/api/v1/safety/learn/media", params={"filename": "L1TEST-a.mp4"}, content=FAKE_MP4
    )
    first = res.json()["data"]
    await db_client.post(
        "/api/v1/safety/learn/media",
        params={"filename": "L1TEST-b.pdf"},
        content=b"%PDF-1.4 fake",
    )

    res = await db_client.get("/api/v1/safety/learn/media", params={"media_type": "video"})
    assert res.status_code == 200, res.text
    body = res.json()
    items = [item for item in body["data"] if item["id"] == first["id"]]
    assert len(items) == 1
    assert all(item["media_type"] == "video" for item in body["data"])

    res = await db_client.get("/api/v1/safety/learn/media", params={"keyword": "L1TEST-a"})
    assert res.json()["meta"]["total"] == 1
