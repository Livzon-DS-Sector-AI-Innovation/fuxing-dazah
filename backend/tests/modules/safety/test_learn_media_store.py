"""L1-03：存储流式原语（本地回退＋MinIO 假件）与媒体存储封装。

core 层新增的都是「只加不改」的同步函数；本地分支走 ``local_root``（storage_root
夹具指到临时目录），MinIO 分支用假件打桩不连真库。模块内封装
``learn_media_store`` 负责键格式、线程池与临时目录。
"""

from __future__ import annotations

import uuid
from pathlib import Path

import pytest
from sqlalchemy.ext.asyncio import AsyncSession  # noqa: F401 (db_client 用例的依赖提示)

from app.core import file_storage
from app.core import storage as object_storage
from app.modules.safety.service import learn_media_store

# ── 魔数 ──


def test_magic_matches_mp4_mov_ftyp() -> None:
    mp4 = b"\x00\x00\x00\x20ftypisom\x00\x00\x02\x00isomiso2" + b"\x00" * 16
    mov = b"\x00\x00\x00\x14ftypqt  \x00\x00\x00\x00qt  " + b"\x00" * 8
    assert file_storage.magic_matches(".mp4", mp4)
    assert file_storage.magic_matches(".mov", mov)
    # HEVC 的 iPhone 视频也是 ftyp 家族
    assert file_storage.magic_matches(".mov", b"\x00\x00\x00\x18ftypheic" + b"\x00" * 16)


@pytest.mark.parametrize(
    "data",
    [
        b"",  # 空
        b"\x00\x00\x00\x20Xtypisom\x00\x00\x02\x00",  # 非 ftyp brand
        b"%PDF-1.4 fake",  # 别的类型冒充
    ],
)
def test_magic_rejects_non_mp4(data: bytes) -> None:
    assert not file_storage.magic_matches(".mp4", data)
    assert not file_storage.magic_matches(".mov", data)


# ── 本地目录回退分支（storage_root 夹具）──


def _sample_file(tmp_path: Path, name: str = "clip.mp4", size: int = 100) -> Path:
    source = tmp_path / name
    source.write_bytes(bytes(range(size)) if size <= 256 else b"x" * size)
    return source


def test_store_read_stat_roundtrip(storage_root: Path, tmp_path: Path) -> None:
    source = _sample_file(tmp_path)
    key = "learn/11111111-1111-1111-1111-111111111111/original.mp4"

    stored = file_storage.store_object_from_file(
        "safety", key, source, "video/mp4"
    )

    assert stored == key
    assert (storage_root / "safety" / key).is_file()  # 落在 local_root 内
    assert not source.exists()  # 本地分支「直接改名到位」
    loaded = file_storage.read_object("safety", key)
    assert loaded is not None
    data, content_type = loaded
    assert data == bytes(range(100))
    assert content_type == "video/mp4"

    stat = file_storage.stat_object("safety", key)
    assert stat is not None
    assert stat.size == 100
    assert stat.content_type == "video/mp4"


def test_read_object_range_local(storage_root: Path, tmp_path: Path) -> None:
    source = _sample_file(tmp_path)
    key = "learn/22222222-2222-2222-2222-222222222222/original.mp4"
    file_storage.store_object_from_file("safety", key, source, "video/mp4")

    stream, content_type, total = file_storage.read_object_range(
        "safety", key, offset=4, length=8
    )  # type: ignore[misc]
    try:
        assert stream.read(8) == bytes(range(4, 12))
        assert content_type == "video/mp4"
        assert total == 100
    finally:
        stream.close()

    # 中段越尾：只剩 3 字节
    stream, _ct, total = file_storage.read_object_range(
        "safety", key, offset=97, length=100
    )  # type: ignore[misc]
    try:
        assert stream.read() == bytes(range(97, 100))
        assert total == 100
    finally:
        stream.close()

    # offset 在 EOF 处：读到空
    stream, _ct, total = file_storage.read_object_range(
        "safety", key, offset=100, length=10
    )  # type: ignore[misc]
    try:
        assert stream.read() == b""
        assert total == 100
    finally:
        stream.close()


def test_store_object_from_file_rejects_unsafe_key(storage_root: Path, tmp_path: Path) -> None:
    source = _sample_file(tmp_path)
    with pytest.raises(ValueError):
        file_storage.store_object_from_file("safety", "learn/../escape.mp4", source, "video/mp4")
    assert source.exists()  # 没动源文件


def test_download_object_local(storage_root: Path, tmp_path: Path) -> None:
    source = _sample_file(tmp_path)
    key = "learn/33333333-3333-3333-3333-333333333333/original.mp4"
    file_storage.store_object_from_file("safety", key, source, "video/mp4")

    dest = tmp_path / "workdir" / "probe.mp4"
    assert file_storage.download_object("safety", key, dest) is True
    assert dest.read_bytes() == bytes(range(100))
    assert file_storage.download_object("safety", "learn/none.mp4", dest) is False


# ── MinIO 分支（假件，不连真 MinIO）──


class _FakeResponse:
    """仿 urllib3 响应：range 读用。"""

    def __init__(self, payload: bytes, content_range: str | None) -> None:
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
    size = 100
    etag = "etag-1"
    content_type = "video/mp4"
    last_modified = None


class _FakeMinio:
    """记录调用的假 minio 客户端。"""

    def __init__(self, payload: bytes = bytes(range(100))) -> None:
        self.payload = payload
        self.fput_calls: list[tuple[str, str, str]] = []
        self.get_calls: list[tuple[str, str, int, int]] = []
        self.stat_calls: list[str] = []
        self.fget_calls: list[tuple[str, str, str]] = []
        self.content_range: str | None = "bytes 10-19/100"

    def fput_object(
        self, bucket_name: str, object_name: str, file_path: str, content_type: str | None = None, **_kw: object
    ) -> str:
        self.fput_calls.append((bucket_name, object_name, content_type or ""))
        return object_name

    def get_object(
        self, bucket_name: str, object_name: str, *, offset: int = 0, length: int = 0, **_kw: object
    ) -> _FakeResponse:
        self.get_calls.append((bucket_name, object_name, offset, length))
        end = offset + length if length else len(self.payload)
        return _FakeResponse(self.payload[offset:end], self.content_range)

    def stat_object(self, bucket_name: str, object_name: str, **_kw: object) -> _FakeStat:
        self.stat_calls.append(object_name)
        return _FakeStat()

    def fget_object(
        self, bucket_name: str, object_name: str, file_path: str, **_kw: object
    ) -> str:
        self.fget_calls.append((bucket_name, object_name, str(file_path)))
        Path(file_path).write_bytes(self.payload)
        return object_name


@pytest.fixture
def fake_minio(monkeypatch: pytest.MonkeyPatch) -> _FakeMinio:
    client = _FakeMinio()
    monkeypatch.setattr(object_storage, "is_enabled", lambda: True)
    monkeypatch.setattr(object_storage, "_get_client", lambda: client)
    return client


def test_minio_upload_stat_range_download(
    fake_minio: _FakeMinio, tmp_path: Path, storage_root: Path
) -> None:
    source = _sample_file(tmp_path)
    key = "learn/44444444-4444-4444-4444-444444444444/original.mp4"

    assert (
        file_storage.store_object_from_file("safety", key, source, "video/mp4") == key
    )
    assert fake_minio.fput_calls == [("dazah-safety", key, "video/mp4")]

    stat = file_storage.stat_object("safety", key)
    assert stat is not None
    assert stat.size == 100 and stat.etag == "etag-1"

    stream, content_type, total = file_storage.read_object_range(
        "safety", key, offset=10, length=10
    )  # type: ignore[misc]
    try:
        assert stream.read(10) == bytes(range(10, 20))
        assert content_type == "video/mp4"
        assert total == 100  # 从 Content-Range 尾段解析
    finally:
        stream.close()  # 释放由调用方负责（取流路由在 finally 里做，卡 06 另测）

    dest = tmp_path / "probe.mp4"
    assert file_storage.download_object("safety", key, dest) is True
    assert dest.read_bytes() == fake_minio.payload


def test_minio_range_total_falls_back_to_stat(
    fake_minio: _FakeMinio, tmp_path: Path, storage_root: Path
) -> None:
    fake_minio.content_range = None
    key = "learn/55555555-5555-5555-5555-555555555555/original.mp4"
    file_storage.store_object_from_file(
        "safety", key, _sample_file(tmp_path), "video/mp4"
    )

    stream, _ct, total = file_storage.read_object_range("safety", key, 0, 10)  # type: ignore[misc]
    try:
        assert total == 100  # 没有 Content-Range 时回落 stat_object
    finally:
        stream.close()
    assert len(fake_minio.stat_calls) == 1


# ── 模块内封装 ──


async def test_learn_media_store_keys_and_tmp(storage_root: Path) -> None:
    media_id = uuid.uuid4()
    assert learn_media_store.original_key(media_id, "mp4") == f"learn/{media_id}/original.mp4"
    assert learn_media_store.processed_key(media_id) == f"learn/{media_id}/video.mp4"
    assert learn_media_store.cover_key(media_id) == f"learn/{media_id}/cover.jpg"

    tmp = learn_media_store.tmp_dir(media_id)
    assert tmp == storage_root / "safety" / "tmp" / str(media_id)
    (tmp / "upload.bin").write_bytes(b"zzz")
    learn_media_store.remove_tmp_dir(media_id)
    assert not tmp.exists()
    # 重复删安全
    learn_media_store.remove_tmp_dir(media_id)


async def test_learn_media_store_wrappers_use_threadpool(
    storage_root: Path, tmp_path: Path
) -> None:
    media_id = uuid.uuid4()
    source = tmp_path / "clip.mp4"
    source.write_bytes(bytes(range(64)))
    key = learn_media_store.original_key(media_id, "mp4")

    stored = await learn_media_store.store_from_file(key, source, "video/mp4")
    assert stored == key

    fetched = await learn_media_store.read_range(key, 0, 16)
    assert fetched is not None
    stream, content_type, total = fetched
    try:
        assert stream.read(16) == bytes(range(16))
        assert content_type == "video/mp4"
        assert total == 64
    finally:
        stream.close()

    stat = await learn_media_store.stat_key(key)
    assert stat is not None and stat.size == 64

    dest = learn_media_store.tmp_dir(media_id) / "probe.bin"
    assert await learn_media_store.download_to_tmp(key, dest) is True
    assert dest.read_bytes() == bytes(range(64))


async def test_delete_keys_is_best_effort(
    monkeypatch: pytest.MonkeyPatch, storage_root: Path
) -> None:
    calls: list[str] = []

    def _boom(module: str, key: str) -> None:
        calls.append(key)
        raise RuntimeError("minio down")

    monkeypatch.setattr(file_storage, "cleanup_object", _boom)
    # Q7B：删除失败只记日志不抛；失败的键会返回给调用方（清理轮据此决定要不要再试）
    failed = await learn_media_store.delete_keys(["learn/x/original.mp4", "learn/x/cover.jpg"])
    assert calls == ["learn/x/original.mp4", "learn/x/cover.jpg"]
    assert failed == ["learn/x/original.mp4", "learn/x/cover.jpg"]
