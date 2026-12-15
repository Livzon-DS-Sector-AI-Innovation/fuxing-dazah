"""L1-06：媒体取流——Range 各写法、416、多范围 200、HEAD、ETag/304、If-Range、双分支、连接释放。

ETag＝所发文件的 SHA-256（库里存的）。本地分支走 storage_root；MinIO 分支用
假件（记录调用，不连真 MinIO），断言连接在流完后被释放。
"""

from __future__ import annotations

import hashlib
import uuid
from pathlib import Path

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import storage as object_storage
from app.modules.safety.constants import MEDIA_READY, MEDIA_UNTRANSCODED
from app.modules.safety.models import LearnMedia
from app.modules.safety.service.learn_stream import (
    RANGE_FULL,
    RANGE_PARTIAL,
    RANGE_UNSATISFIABLE,
    parse_range,
)

PAYLOAD = bytes(range(100))  # 100 字节 0..99
SHA = hashlib.sha256(PAYLOAD).hexdigest()
MB = 1024 * 1024


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# ── parse_range 纯函数 ──


@pytest.mark.parametrize(
    ("header", "size", "expected_kind", "expected"),
    [
        (None, 100, RANGE_FULL, None),
        ("bytes=0-", 100, RANGE_PARTIAL, (0, 99)),
        ("bytes=10-", 100, RANGE_PARTIAL, (10, 99)),
        ("bytes=-5", 100, RANGE_PARTIAL, (95, 99)),  # 末尾 5 字节
        ("bytes=-200", 100, RANGE_PARTIAL, (0, 99)),  # 后缀超长截全量
        ("bytes=0-9", 100, RANGE_PARTIAL, (0, 9)),
        ("bytes=95-500", 100, RANGE_PARTIAL, (95, 99)),  # 越尾截断
        ("bytes=100-", 100, RANGE_UNSATISFIABLE, None),  # 越界
        ("bytes=0-0", 0, RANGE_UNSATISFIABLE, None),  # 空对象
        ("bytes=-0", 100, RANGE_UNSATISFIABLE, None),  # 后缀 0
        ("bytes=0-1,3-4", 100, RANGE_FULL, None),  # 多范围：不拆
        ("bytes=abc", 100, RANGE_FULL, None),  # 畸形：忽略
        ("bytes=5-2", 100, RANGE_FULL, None),  # end<start：忽略
        ("items=0-5", 100, RANGE_FULL, None),  # 非 bytes 单位
        ("", 100, RANGE_FULL, None),
    ],
)
def test_parse_range_cases(
    header: str | None,
    size: int,
    expected_kind: str,
    expected: tuple[int, int] | None,
) -> None:
    kind, spec = parse_range(header, size)
    assert kind == expected_kind
    if expected is None:
        assert spec is None
    else:
        assert (spec.start, spec.end) == expected  # type: ignore[union-attr]


# ── 造数 ──


async def _seed_ready_video(
    db: AsyncSession, storage_root: Path, *, status: str = MEDIA_READY
) -> LearnMedia:
    media_id = uuid.uuid4()
    original_key = f"learn/{media_id}/original.mp4"
    processed_key = f"learn/{media_id}/video.mp4"
    cover_key = f"learn/{media_id}/cover.jpg"
    media = LearnMedia(
        id=media_id,
        media_type="video",
        original_filename="L1TEST-现场.mp4",
        extension="mp4",
        content_type="video/mp4",
        size_bytes=len(PAYLOAD),
        sha256=SHA,
        original_key=original_key,
        processed_key=processed_key,
        processed_sha256=_sha(PAYLOAD),
        cover_key=cover_key,
        cover_sha256=_sha(b"COVERBYTES"),
        status=status,
    )
    db.add(media)
    await db.flush()
    for key, payload in (
        (original_key, b"ORIGINAL" + PAYLOAD),
        (processed_key, PAYLOAD),
        (cover_key, b"COVERBYTES"),
    ):
        path = storage_root / "safety" / key
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(payload)
    return media


# ── 本地分支（API）──


async def test_video_full_download(db_client: AsyncClient, db_session: AsyncSession, storage_root: Path) -> None:
    media = await _seed_ready_video(db_session, storage_root)

    res = await db_client.get(f"/api/v1/safety/learn/media/{media.id}/video")

    assert res.status_code == 200, res.text
    assert res.content == PAYLOAD
    assert res.headers["content-type"] == "video/mp4"
    assert res.headers["etag"] == f'"{SHA}"'
    assert res.headers["accept-ranges"] == "bytes"
    assert res.headers["cache-control"] == "private"
    assert res.headers["content-length"] == str(len(PAYLOAD))
    assert "last-modified" in res.headers


@pytest.mark.parametrize(
    ("range_header", "expected_status", "expected_body", "expected_content_range"),
    [
        ("bytes=0-9", 206, PAYLOAD[:10], f"bytes 0-9/{len(PAYLOAD)}"),
        ("bytes=10-", 206, PAYLOAD[10:], f"bytes 10-99/{len(PAYLOAD)}"),
        ("bytes=-5", 206, PAYLOAD[95:], f"bytes 95-99/{len(PAYLOAD)}"),
        ("bytes=95-500", 206, PAYLOAD[95:], f"bytes 95-99/{len(PAYLOAD)}"),
        ("bytes=100-", 416, b"", f"bytes */{len(PAYLOAD)}"),
    ],
)
async def test_video_range_requests(
    db_client: AsyncClient,
    db_session: AsyncSession,
    storage_root: Path,
    range_header: str,
    expected_status: int,
    expected_body: bytes,
    expected_content_range: str,
) -> None:
    media = await _seed_ready_video(db_session, storage_root)

    res = await db_client.get(
        f"/api/v1/safety/learn/media/{media.id}/video",
        headers={"Range": range_header},
    )

    assert res.status_code == expected_status, res.text
    assert res.content == expected_body
    assert res.headers["content-range"] == expected_content_range
    assert res.headers["accept-ranges"] == "bytes"


async def test_video_multi_range_returns_full(
    db_client: AsyncClient, db_session: AsyncSession, storage_root: Path
) -> None:
    media = await _seed_ready_video(db_session, storage_root)

    res = await db_client.get(
        f"/api/v1/safety/learn/media/{media.id}/video",
        headers={"Range": "bytes=0-1,3-4"},
    )

    assert res.status_code == 200
    assert res.content == PAYLOAD  # 不拆，回全量


async def test_video_head_returns_headers_only(
    db_client: AsyncClient, db_session: AsyncSession, storage_root: Path
) -> None:
    media = await _seed_ready_video(db_session, storage_root)

    res = await db_client.head(f"/api/v1/safety/learn/media/{media.id}/video")

    assert res.status_code == 200
    assert res.content == b""
    assert res.headers["content-length"] == str(len(PAYLOAD))
    assert res.headers["etag"] == f'"{SHA}"'


async def test_video_head_closes_stream(
    db_client: AsyncClient,
    db_session: AsyncSession,
    storage_root: Path,
    fake_minio_stream: _FakeMinioStream,
) -> None:
    """HEAD 不进生成器也要当场关流（MinIO 连接不还会被高频请求耗光）。"""
    media = await _seed_ready_video(db_session, storage_root)

    res = await db_client.head(f"/api/v1/safety/learn/media/{media.id}/video")

    assert res.status_code == 200
    assert fake_minio_stream.response is not None
    assert fake_minio_stream.response.closed
    assert fake_minio_stream.response.released


async def test_video_if_none_match_304(
    db_client: AsyncClient, db_session: AsyncSession, storage_root: Path
) -> None:
    media = await _seed_ready_video(db_session, storage_root)

    res = await db_client.get(
        f"/api/v1/safety/learn/media/{media.id}/video",
        headers={"If-None-Match": f'"{SHA}"'},
    )
    assert res.status_code == 304
    assert res.content == b""
    assert res.headers["etag"] == f'"{SHA}"'

    res = await db_client.get(
        f"/api/v1/safety/learn/media/{media.id}/video",
        headers={"If-None-Match": '"stale-etag"'},
    )
    assert res.status_code == 200


async def test_video_if_range_semantics(
    db_client: AsyncClient, db_session: AsyncSession, storage_root: Path
) -> None:
    media = await _seed_ready_video(db_session, storage_root)
    url = f"/api/v1/safety/learn/media/{media.id}/video"

    res = await db_client.get(url, headers={"Range": "bytes=0-4", "If-Range": '"stale"'})
    assert res.status_code == 200  # ETag 对不上 → 全量
    assert res.content == PAYLOAD

    res = await db_client.get(url, headers={"Range": "bytes=0-4", "If-Range": f'"{SHA}"'})
    assert res.status_code == 206  # 对得上 → 正常按 Range
    assert res.content == PAYLOAD[:5]


async def test_untranscoded_serves_original(
    db_client: AsyncClient, db_session: AsyncSession, storage_root: Path
) -> None:
    media_id = uuid.uuid4()
    original_key = f"learn/{media_id}/original.mov"
    media = LearnMedia(
        id=media_id,
        media_type="video",
        original_filename="L1TEST-手机.mov",
        extension="mov",
        content_type="video/quicktime",
        size_bytes=len(PAYLOAD),
        sha256=SHA,
        original_key=original_key,
        processed_key=original_key,  # 未转码：成品键指向原片
        processed_sha256=SHA,
        status=MEDIA_UNTRANSCODED,
    )
    db_session.add(media)
    await db_session.flush()
    path = storage_root / "safety" / original_key
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(PAYLOAD)

    res = await db_client.get(f"/api/v1/safety/learn/media/{media_id}/video")

    assert res.status_code == 200
    assert res.content == PAYLOAD
    assert res.headers["content-type"] == "video/quicktime"  # 原片按原类型


async def test_file_inline_disposition(
    db_client: AsyncClient, db_session: AsyncSession, storage_root: Path
) -> None:
    media_id = uuid.uuid4()
    original_key = f"learn/{media_id}/original.pdf"
    media = LearnMedia(
        id=media_id,
        media_type="doc",
        original_filename="L1TEST-操作规程.pdf",
        extension="pdf",
        content_type="application/pdf",
        size_bytes=len(PAYLOAD),
        sha256=SHA,
        original_key=original_key,
        status=MEDIA_READY,
    )
    db_session.add(media)
    await db_session.flush()
    path = storage_root / "safety" / original_key
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(PAYLOAD)

    res = await db_client.get(f"/api/v1/safety/learn/media/{media_id}/file")

    assert res.status_code == 200
    assert res.content == PAYLOAD
    assert res.headers["content-type"] == "application/pdf"
    assert "inline" in res.headers["content-disposition"]


async def test_cover_404_when_missing(
    db_client: AsyncClient, db_session: AsyncSession, storage_root: Path
) -> None:
    media_id = uuid.uuid4()
    media = LearnMedia(
        id=media_id,
        media_type="video",
        original_filename="L1TEST-x.mp4",
        extension="mp4",
        content_type="video/mp4",
        size_bytes=len(PAYLOAD),
        sha256=SHA,
        original_key=f"learn/{media_id}/original.mp4",
        cover_key=None,  # 还没处理出封面
        status=MEDIA_UNTRANSCODED,
    )
    db_session.add(media)
    await db_session.flush()

    res = await db_client.get(f"/api/v1/safety/learn/media/{media_id}/cover")
    assert res.status_code == 404

    res = await db_client.get(f"/api/v1/safety/learn/media/{media_id}/video")
    assert res.status_code == 404  # 记录在、对象不在：按不存在处理


async def test_stream_requires_read_permission(
    db_client: AsyncClient, db_session: AsyncSession, storage_root: Path, read_only_permissions: None
) -> None:
    media = await _seed_ready_video(db_session, storage_root)
    res = await db_client.get(f"/api/v1/safety/learn/media/{media.id}/video")
    assert res.status_code == 403


# ── MinIO 分支（假件）＋连接释放 ──


class _FakeRangeResponse:
    def __init__(self, payload: bytes, content_range: str) -> None:
        self._payload = payload
        self._content_range = content_range
        self.closed = False
        self.released = False

    def read(self, amount: int = -1) -> bytes:
        if amount < 0:
            data, self._payload = self._payload, b""
            return data
        data, self._payload = self._payload[:amount], self._payload[amount:]
        return data

    def getheader(self, name: str, default: str | None = None) -> str | None:
        if name == "Content-Type":
            return "video/mp4"
        if name == "Content-Range":
            return self._content_range
        return default

    def close(self) -> None:
        self.closed = True

    def release_conn(self) -> None:
        self.released = True


class _FakeStat:
    size = len(PAYLOAD)
    etag = "minio-etag"
    content_type = "video/mp4"
    last_modified = None


class _FakeMinioStream:
    def __init__(self) -> None:
        self.last_range: tuple[int, int] | None = None
        self.response: _FakeRangeResponse | None = None

    def stat_object(self, bucket_name: str, object_name: str, **_kw: object) -> _FakeStat:
        return _FakeStat()

    def get_object(
        self, bucket_name: str, object_name: str, *, offset: int = 0, length: int = 0, **_kw: object
    ) -> _FakeRangeResponse:
        self.last_range = (offset, length)
        self.response = _FakeRangeResponse(
            PAYLOAD[offset : offset + length], f"bytes {offset}-{offset + length - 1}/{len(PAYLOAD)}"
        )
        return self.response


@pytest.fixture
def fake_minio_stream(monkeypatch: pytest.MonkeyPatch) -> _FakeMinioStream:
    fake = _FakeMinioStream()
    monkeypatch.setattr(object_storage, "is_enabled", lambda: True)
    monkeypatch.setattr(object_storage, "_get_client", lambda: fake)
    return fake


async def test_minio_branch_streams_and_releases(
    db_client: AsyncClient,
    db_session: AsyncSession,
    storage_root: Path,
    fake_minio_stream: _FakeMinioStream,
) -> None:
    media = await _seed_ready_video(db_session, storage_root)

    res = await db_client.get(
        f"/api/v1/safety/learn/media/{media.id}/video",
        headers={"Range": "bytes=10-19"},
    )

    assert res.status_code == 206, res.text
    assert res.content == PAYLOAD[10:20]
    assert res.headers["content-range"] == f"bytes 10-19/{len(PAYLOAD)}"
    assert fake_minio_stream.last_range == (10, 10)  # offset=10, length=10
    assert fake_minio_stream.response is not None
    # 连接必须释放：iOS 频繁中断请求，不释放会把连接耗光
    assert fake_minio_stream.response.closed
    assert fake_minio_stream.response.released


async def test_minio_branch_full_download_releases(
    db_client: AsyncClient,
    db_session: AsyncSession,
    storage_root: Path,
    fake_minio_stream: _FakeMinioStream,
) -> None:
    media = await _seed_ready_video(db_session, storage_root)

    res = await db_client.get(f"/api/v1/safety/learn/media/{media.id}/video")

    assert res.status_code == 200
    assert res.content == PAYLOAD
    assert fake_minio_stream.last_range == (0, len(PAYLOAD))
    assert fake_minio_stream.response is not None
    assert fake_minio_stream.response.released


async def test_client_disconnect_releases_connection(
    db_client: AsyncClient,
    db_session: AsyncSession,
    storage_root: Path,
    fake_minio_stream: _FakeMinioStream,
) -> None:
    """客户端中断：生成器被关闭，finally 里的释放仍然执行。"""
    media = await _seed_ready_video(db_session, storage_root)

    async with db_client.stream(
        "GET", f"/api/v1/safety/learn/media/{media.id}/video"
    ) as response:
        assert response.status_code == 200
        chunk = await response.aiter_bytes().__anext__()  # 只读一块就断开

    assert chunk
    # 中断后 Starlette 会关闭生成器：close 与 release 都要发生
    assert fake_minio_stream.response is not None
    assert fake_minio_stream.response.closed
    assert fake_minio_stream.response.released
