"""L1-05：媒体处理管线——认领、租约、重试、无 ffmpeg 降级、PDF/图片、清理。

关键约定：调度协程只认领（超时不会取消转码）；后台任务续租；租约过期重领
（进程被杀恢复）；同一条最多试 3 次。假转码器来自 ``fakes_learn``；存储走
``storage_root`` 本地分支；会话用共享回滚事务。
"""

from __future__ import annotations

import asyncio
import hashlib
import shutil
import uuid
from collections.abc import AsyncIterator
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select
from sqlalchemy import update as sa_update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppException
from app.core.time import now
from app.modules.safety.constants import (
    MEDIA_FAILED,
    MEDIA_PENDING,
    MEDIA_PROCESSING,
    MEDIA_READY,
    MEDIA_UNTRANSCODED,
    MEDIA_UPLOADING,
)
from app.modules.safety.models import LearnMedia
from app.modules.safety.service import learn_media_process
from app.modules.safety.service.fakes_learn import (
    FAKE_COVER_BYTES,
    FAKE_FASTSTART_BYTES,
    FAKE_VIDEO_BYTES,
    FakeTranscoder,
)
from app.modules.safety.service.learn_media_process import MediaProcessor
from app.modules.safety.service.learn_transcode import (
    LANDSCAPE_MAX_LONG_EDGE,
    PORTRAIT_MAX_SHORT_EDGE,
    FfmpegTranscoder,
    ProbeResult,
    needs_reencode,
    over_size_limit,
    scale_filter,
)
from tests.modules.safety.conftest import SessionFactory

HD_PROBE = ProbeResult(codec_name="h264", audio_codec="aac", width=1920, height=1080, duration_seconds=600.0)
OK_PROBE = ProbeResult(codec_name="h264", audio_codec="aac", width=1280, height=720, duration_seconds=600.0)

FAKE_SOURCE_BYTES = b"\x00\x00\x00\x18ftypisom" + b"\x00" * 56


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


async def _seed(
    db: AsyncSession,
    storage_root: Path,
    *,
    media_type: str = "video",
    extension: str = "mp4",
    content_type: str = "video/mp4",
    status: str = MEDIA_PENDING,
    **overrides: object,
) -> LearnMedia:
    """造一条媒体记录＋本地分支上的源文件。"""
    media_id = uuid.uuid4()
    original_key = f"learn/{media_id}/original.{extension}"
    media = LearnMedia(
        id=media_id,
        media_type=media_type,
        original_filename=f"L1TEST-{media_id.hex[:8]}.{extension}",
        extension=extension,
        content_type=content_type,
        size_bytes=len(FAKE_SOURCE_BYTES),
        sha256=_sha(FAKE_SOURCE_BYTES),
        original_key=original_key,
        status=status,
        **overrides,
    )
    db.add(media)
    await db.flush()
    source = storage_root / "safety" / original_key
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_bytes(FAKE_SOURCE_BYTES)
    return media


async def _fetch(db: AsyncSession, media_id: uuid.UUID) -> LearnMedia:
    """重读最新行：共享会话里有裸 UPDATE，必须 populate_existing 绕开身份映射（M5 教训）。"""
    return (
        await db.execute(
            select(LearnMedia)
            .where(LearnMedia.id == media_id)
            .execution_options(populate_existing=True)
        )
    ).scalar_one()


@pytest.fixture
def fake_transcoder() -> FakeTranscoder:
    return FakeTranscoder(probe_result=HD_PROBE)


@pytest.fixture
async def processor(
    fake_transcoder: FakeTranscoder,
    shared_session_factory: SessionFactory,
    storage_root: Path,
) -> AsyncIterator[MediaProcessor]:
    proc = MediaProcessor(transcoder=fake_transcoder, sessions=shared_session_factory)
    yield proc
    await proc.stop()  # 收尾：不留挂起的后台任务


# ── 判定纯函数 ──


@pytest.mark.parametrize(
    ("probe", "expected"),
    [
        (HD_PROBE, True),  # 1080p 横屏超长边 → 重编码
        (OK_PROBE, False),  # 1280x720 恰好合规 → 只挪文件头
        (ProbeResult("hevc", "aac", 1280, 720, 10.0), True),  # HEVC 要转
        (ProbeResult("h264", "mp3", 1280, 720, 10.0), True),  # 音轨不是 AAC
        (ProbeResult("h264", None, 1280, 720, 10.0), False),  # 无音轨不重编码
        (ProbeResult("h264", "aac", 1080, 1920, 10.0), True),  # 竖屏短边 1080 超 720
        (ProbeResult("h264", "aac", 600, 1920, 10.0), False),  # 竖屏短边 600 合规
    ],
)
def test_needs_reencode_cases(probe: ProbeResult, expected: bool) -> None:
    assert needs_reencode(probe) is expected


def test_scale_filter_by_orientation() -> None:
    assert scale_filter(1920, 1080) == f"scale='min({LANDSCAPE_MAX_LONG_EDGE},iw)':-2"
    assert scale_filter(1080, 1920) == f"scale='min({PORTRAIT_MAX_SHORT_EDGE},iw)':-2"
    assert over_size_limit(1280, 720) is False
    assert over_size_limit(1281, 720) is True


# ── 认领与租约 ──


async def test_claim_moves_pending_to_processing(db_session: AsyncSession, storage_root: Path) -> None:
    proc = MediaProcessor(sessions=None)  # 只用 _claim，不起后台任务
    media = await _seed(db_session, storage_root)

    claimed = await proc._claim(db_session)

    assert claimed is not None
    assert claimed.id == media.id and claimed.attempts == 1
    row = await _fetch(db_session, media.id)
    assert row.status == MEDIA_PROCESSING
    assert row.claim_token == claimed.claim_token
    assert row.lease_expires_at is not None
    # 并发认领两次只成一个：第二次拿不到（已是 processing 且租约未过期）
    assert await proc._claim(db_session) is None


async def test_expired_lease_reclaimed(
    db_session: AsyncSession,
    storage_root: Path,
    fake_transcoder: FakeTranscoder,
    shared_session_factory: SessionFactory,
) -> None:
    """租约过期的「处理中」被重新认领（进程被杀的恢复路径）。"""
    proc = MediaProcessor(transcoder=fake_transcoder, sessions=shared_session_factory)
    media = await _seed(
        db_session,
        storage_root,
        status=MEDIA_PROCESSING,
        attempts=1,
        claim_token="dead-process-token",
    )
    await db_session.execute(
        sa_update(LearnMedia)
        .where(LearnMedia.id == media.id)
        .values(lease_expires_at=now() - timedelta(seconds=60))
    )
    await db_session.flush()

    stats = await proc.run_round()
    await proc.wait_idle()

    assert stats.claimed is True
    row = await _fetch(db_session, media.id)
    assert row.status == MEDIA_READY
    assert row.claim_token is None and row.attempts == 2


async def test_expired_lease_with_exhausted_attempts_marked_failed(
    db_session: AsyncSession, storage_root: Path
) -> None:
    proc = MediaProcessor(sessions=None)
    media = await _seed(
        db_session,
        storage_root,
        status=MEDIA_PROCESSING,
        attempts=3,
        claim_token="dead-token",
        lease_expires_at=now() - timedelta(seconds=60),
    )

    claimed = await proc._claim(db_session)

    assert claimed is None  # 直接标失败，不再认领
    row = await _fetch(db_session, media.id)
    assert row.status == MEDIA_FAILED
    assert row.last_error is not None and "租约过期" in row.last_error


async def test_backoff_blocks_claim_until_due(db_session: AsyncSession, storage_root: Path) -> None:
    proc = MediaProcessor(sessions=None)
    media = await _seed(
        db_session,
        storage_root,
        next_attempt_at=now() + timedelta(hours=1),
    )

    assert await proc._claim(db_session) is None  # 还没到退避时间
    row = await _fetch(db_session, media.id)
    assert row.status == MEDIA_PENDING


# ── 视频处理 ──


async def test_video_full_flow_reencode(
    processor: MediaProcessor,
    fake_transcoder: FakeTranscoder,
    db_session: AsyncSession,
    storage_root: Path,
    app_logs: pytest.LogCaptureFixture,
) -> None:
    media = await _seed(db_session, storage_root)

    stats = await processor.run_round()
    await processor.wait_idle()

    assert stats.claimed is True
    row = await _fetch(db_session, media.id)
    assert row.status == MEDIA_READY
    assert row.processed_key == f"learn/{media.id}/video.mp4"
    assert row.processed_sha256 == _sha(FAKE_VIDEO_BYTES)
    assert row.cover_key == f"learn/{media.id}/cover.jpg"
    assert row.cover_sha256 == _sha(FAKE_COVER_BYTES)
    assert row.duration_seconds == pytest.approx(600.0)
    assert (row.width, row.height) == (1920, 1080)
    assert row.processed_at is not None
    assert row.claim_token is None
    # 成品与封面真的在存储里；临时目录已清
    assert (storage_root / "safety" / row.processed_key).read_bytes() == FAKE_VIDEO_BYTES
    assert (storage_root / "safety" / row.cover_key).read_bytes() == FAKE_COVER_BYTES
    assert not (storage_root / "safety" / "tmp" / str(media.id)).exists()
    # 1080p 超标 → 走重编码
    assert any(call.startswith("reencode:") for call in fake_transcoder.calls)


async def test_video_faststart_when_compliant(
    processor: MediaProcessor,
    fake_transcoder: FakeTranscoder,
    db_session: AsyncSession,
    storage_root: Path,
) -> None:
    fake_transcoder.probe_result = OK_PROBE
    media = await _seed(db_session, storage_root)

    await processor.run_round()
    await processor.wait_idle()

    row = await _fetch(db_session, media.id)
    assert row.status == MEDIA_READY
    assert row.processed_key is not None
    assert (storage_root / "safety" / row.processed_key).read_bytes() == FAKE_FASTSTART_BYTES
    assert any(call.startswith("faststart:") for call in fake_transcoder.calls)
    assert not any(call.startswith("reencode:") for call in fake_transcoder.calls)


async def test_no_ffmpeg_marks_untranscoded(
    db_session: AsyncSession, storage_root: Path, shared_session_factory: SessionFactory
) -> None:
    proc = MediaProcessor(transcoder=FakeTranscoder(is_available=False), sessions=shared_session_factory)
    media = await _seed(db_session, storage_root)

    await proc.run_round()
    await proc.wait_idle()

    row = await _fetch(db_session, media.id)
    assert row.status == MEDIA_UNTRANSCODED
    assert row.processed_key == row.original_key  # 成品键指向原片
    assert row.processed_sha256 == _sha(FAKE_SOURCE_BYTES)
    await proc.stop()


async def test_corrupt_video_fails_with_summary(
    db_session: AsyncSession, storage_root: Path, shared_session_factory: SessionFactory
) -> None:
    """ffprobe 读不了（假件返回 None）→ 失败摘要，不落整段输出。"""
    proc = MediaProcessor(transcoder=FakeTranscoder(probe_result=None), sessions=shared_session_factory)
    media = await _seed(db_session, storage_root)

    await proc.run_round()
    await proc.wait_idle()

    row = await _fetch(db_session, media.id)
    assert row.status == MEDIA_PENDING  # 第 1 次失败 → 退避重试
    assert row.next_attempt_at is not None
    await proc.stop()


async def test_three_failures_then_failed(
    db_session: AsyncSession, storage_root: Path, shared_session_factory: SessionFactory
) -> None:
    proc = MediaProcessor(
        transcoder=FakeTranscoder(probe_result=HD_PROBE, fail_times=3), sessions=shared_session_factory
    )
    media = await _seed(db_session, storage_root)

    for attempt in (1, 2, 3):
        await proc.run_round()
        await proc.wait_idle()
        row = await _fetch(db_session, media.id)
        if attempt < 3:
            assert row.status == MEDIA_PENDING
            assert row.attempts == attempt
            assert row.next_attempt_at is not None
            # 清掉退避时间，模拟时间流逝
            await db_session.execute(
                sa_update(LearnMedia)
                .where(LearnMedia.id == media.id)
                .values(next_attempt_at=None)
            )
            await db_session.flush()
    row = await _fetch(db_session, media.id)
    assert row.status == MEDIA_FAILED
    assert row.attempts == 3
    assert row.last_error is not None and "fake 转码失败" in row.last_error
    await proc.stop()


# ── 教材 ──


async def test_pdf_processing_pages_and_cover(
    processor: MediaProcessor, db_session: AsyncSession, storage_root: Path, tmp_path: Path
) -> None:
    import pymupdf

    media = await _seed(
        db_session, storage_root, media_type="doc", extension="pdf", content_type="application/pdf"
    )
    pdf_path = storage_root / "safety" / media.original_key
    doc = pymupdf.open()  # type: ignore[no-untyped-call]
    for text in ("第一页", "第二页"):
        page = doc.new_page()
        page.insert_text((72, 72), text)
    doc.save(str(pdf_path))  # type: ignore[no-untyped-call]
    doc.close()  # type: ignore[no-untyped-call]

    await processor.run_round()
    await processor.wait_idle()

    row = await _fetch(db_session, media.id)
    assert row.status == MEDIA_READY
    assert row.page_count == 2
    assert row.processed_key is None  # 教材取流给原文件
    assert row.cover_key is not None
    cover = storage_root / "safety" / row.cover_key
    assert cover.read_bytes()[:3] == b"\xff\xd8\xff"  # JPEG


async def test_image_processing_size_and_cover(
    processor: MediaProcessor, db_session: AsyncSession, storage_root: Path
) -> None:
    from PIL import Image

    media = await _seed(
        db_session, storage_root, media_type="doc", extension="png", content_type="image/png"
    )
    image_path = storage_root / "safety" / media.original_key
    Image.new("RGB", (800, 600), (200, 30, 30)).save(image_path, "PNG")

    await processor.run_round()
    await processor.wait_idle()

    row = await _fetch(db_session, media.id)
    assert row.status == MEDIA_READY
    assert (row.width, row.height) == (800, 600)
    assert row.cover_key is not None
    cover = storage_root / "safety" / row.cover_key
    with Image.open(cover) as thumb:
        assert max(thumb.size) <= 640


# ── 清理与后台任务语义 ──


async def test_stale_uploading_records_soft_deleted(
    processor: MediaProcessor, db_session: AsyncSession, storage_root: Path
) -> None:
    stale = await _seed(db_session, storage_root, status=MEDIA_UPLOADING)
    await db_session.execute(
        sa_update(LearnMedia)
        .where(LearnMedia.id == stale.id)
        .values(updated_at=now() - timedelta(days=2))
    )
    fresh = await _seed(db_session, storage_root, status=MEDIA_UPLOADING)

    stats = await processor.run_round()

    assert stats.cleaned_stale_uploads == 1
    stale_row = (await db_session.execute(select(LearnMedia).where(LearnMedia.id == stale.id))).scalar_one()
    assert stale_row.is_deleted is True
    fresh_row = (await db_session.execute(select(LearnMedia).where(LearnMedia.id == fresh.id))).scalar_one()
    assert fresh_row.is_deleted is False


async def test_tmp_residue_cleanup(
    processor: MediaProcessor, db_session: AsyncSession, storage_root: Path
) -> None:
    import os

    tmp_root = storage_root / "safety" / "tmp"
    tmp_root.mkdir(parents=True, exist_ok=True)
    old_dir = tmp_root / str(uuid.uuid4())
    old_dir.mkdir()
    (old_dir / "upload.bin").write_bytes(b"x")
    old_stamp = now().timestamp() - 2 * 86400
    os.utime(old_dir, (old_stamp, old_stamp))
    fresh_dir = tmp_root / str(uuid.uuid4())
    fresh_dir.mkdir()

    stats = await processor.run_round()

    assert stats.cleaned_tmp_dirs >= 1
    assert not old_dir.exists()
    assert fresh_dir.exists()


async def test_round_returns_before_background_finishes(
    processor: MediaProcessor,
    fake_transcoder: FakeTranscoder,
    db_session: AsyncSession,
    storage_root: Path,
) -> None:
    """任务协程只认领：run_round 返回时后台还在跑（调度超时不会取消转码）。"""
    fake_transcoder.delay_seconds = 0.05
    media = await _seed(db_session, storage_root)

    stats = await processor.run_round()

    assert stats.claimed is True
    assert processor.busy_count == 1  # 后台任务还没跑完，协程已经返回
    row = await _fetch(db_session, media.id)
    assert row.status == MEDIA_PROCESSING  # 已被认领
    await processor.wait_idle()
    assert processor.busy_count == 0


async def test_release_returns_to_pending(
    db_session: AsyncSession, storage_root: Path, shared_session_factory: SessionFactory
) -> None:
    """进程关闭的释放语义：租约清掉、回到待处理。"""
    proc = MediaProcessor(sessions=shared_session_factory)
    media = await _seed(db_session, storage_root)
    claimed = await proc._claim(db_session)
    assert claimed is not None

    await proc._release(claimed)

    row = await _fetch(db_session, media.id)
    assert row.status == MEDIA_PENDING
    assert row.claim_token is None and row.lease_expires_at is None


async def test_renew_lease_extends_expiry(
    db_session: AsyncSession, storage_root: Path, shared_session_factory: SessionFactory
) -> None:
    proc = MediaProcessor(sessions=shared_session_factory)
    media = await _seed(db_session, storage_root)
    claimed = await proc._claim(db_session)
    first_expiry = (await _fetch(db_session, media.id)).lease_expires_at

    await proc._renew_lease(claimed)  # type: ignore[arg-type]

    second_expiry = (await _fetch(db_session, media.id)).lease_expires_at
    assert second_expiry is not None and first_expiry is not None
    assert second_expiry > first_expiry


# ── 重新处理与状态汇总 ──


async def test_reprocess_resets_and_deletes_old_objects(
    processor: MediaProcessor,
    fake_transcoder: FakeTranscoder,
    db_session: AsyncSession,
    storage_root: Path,
) -> None:
    media = await _seed(db_session, storage_root)
    await processor.run_round()
    await processor.wait_idle()
    ready = await _fetch(db_session, media.id)
    assert ready.status == MEDIA_READY
    assert ready.processed_key is not None and ready.cover_key is not None
    processed_path = storage_root / "safety" / ready.processed_key
    cover_path = storage_root / "safety" / ready.cover_key
    assert processed_path.exists() and cover_path.exists()

    reset = await learn_media_process.reprocess_media(db_session, media.id)

    assert reset.status == MEDIA_PENDING
    assert reset.attempts == 0
    assert reset.processed_key is None and reset.cover_key is None
    # Q7B：旧成品与封面已删，原片还在
    assert not processed_path.exists()
    assert not cover_path.exists()
    assert (storage_root / "safety" / media.original_key).exists()

    # 重新处理走完整管线回到就绪
    await processor.run_round()
    await processor.wait_idle()
    again = await _fetch(db_session, media.id)
    assert again.status == MEDIA_READY


async def test_reprocess_rejects_active_media(db_session: AsyncSession, storage_root: Path) -> None:
    media = await _seed(db_session, storage_root, status=MEDIA_PROCESSING)
    with pytest.raises(AppException) as exc_info:
        await learn_media_process.reprocess_media(db_session, media.id)
    assert exc_info.value.status_code == 409


async def test_media_status_counts(db_session: AsyncSession, storage_root: Path) -> None:
    await _seed(db_session, storage_root, status=MEDIA_PENDING)
    await _seed(db_session, storage_root, status=MEDIA_READY)
    await _seed(db_session, storage_root, status=MEDIA_READY)

    counts = await learn_media_process.media_status_counts(db_session)

    assert counts["pending"] == 1
    assert counts["ready"] == 2
    assert counts["failed"] == 0  # 空状态补 0


async def test_media_status_endpoint(db_client: AsyncClient, db_session: AsyncSession, storage_root: Path) -> None:
    await _seed(db_session, storage_root, status=MEDIA_PENDING)

    res = await db_client.get("/api/v1/safety/learn/media/status")

    assert res.status_code == 200, res.text
    data = res.json()["data"]
    assert isinstance(data["ffmpeg_available"], bool)
    assert data["counts"]["pending"] == 1
    assert data["busy"] == 0


async def test_reprocess_endpoint_triggers_round(
    db_client: AsyncClient,
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    storage_root: Path,
) -> None:
    """reprocess 接口马上认领：不用等 30 秒一轮。"""
    from app.modules.safety.service.learn_media_process import MediaProcessor as Proc

    proc = Proc(transcoder=FakeTranscoder(probe_result=HD_PROBE), sessions=shared_session_factory)
    media = await _seed(db_session, storage_root, status=MEDIA_FAILED, attempts=3, last_error="旧错误")
    # API 里的单例是模块级 media_processor，这里直接替换它来观察行为
    from app.modules.safety.service import learn_media_process as lmp

    original = lmp.media_processor
    lmp.media_processor = proc
    try:
        res = await db_client.post(f"/api/v1/safety/learn/media/{media.id}/reprocess")
        assert res.status_code == 200, res.text
        await proc.wait_idle()
        row = await _fetch(db_session, media.id)
        assert row.status == MEDIA_READY
        assert row.last_error is None
    finally:
        lmp.media_processor = original
        await proc.stop()


async def test_claim_takes_only_one_of_many_pending(
    db_session: AsyncSession, storage_root: Path
) -> None:
    """两条待处理只认领一条（LIMIT 1）；另一条原样待认领，不会空持租约。"""
    proc = MediaProcessor(sessions=None)
    first = await _seed(db_session, storage_root)
    second = await _seed(db_session, storage_root)

    claimed = await proc._claim(db_session)

    assert claimed is not None
    claimed_ids = {first.id, second.id}
    assert claimed.id in claimed_ids
    other_id = (claimed_ids - {claimed.id}).pop()
    other = await _fetch(db_session, other_id)
    assert other.status == MEDIA_PENDING
    assert other.claim_token is None and other.lease_expires_at is None
    assert other.attempts == 0


async def test_claim_excludes_active_media_of_this_process(
    db_session: AsyncSession, storage_root: Path
) -> None:
    """认领排除本进程正在处理的媒体（租约续期出问题时双跑的保险）。"""
    proc = MediaProcessor(sessions=None)
    first = await _seed(db_session, storage_root)
    second = await _seed(db_session, storage_root)
    proc._active_ids.add(first.id)

    claimed = await proc._claim(db_session)

    assert claimed is not None and claimed.id == second.id


# ── L1 整改回归：串行（验收 P1-1）──


async def test_rounds_are_serial(
    processor: MediaProcessor,
    fake_transcoder: FakeTranscoder,
    db_session: AsyncSession,
    storage_root: Path,
) -> None:
    """上一条还在转时，下一轮不认领；第一个结束后下一轮才认领第二条。"""
    fake_transcoder.delay_seconds = 0.05
    first = await _seed(db_session, storage_root)
    second = await _seed(db_session, storage_root)

    stats1 = await processor.run_round()
    assert stats1.claimed is True
    stats2 = await processor.run_round()
    assert stats2.claimed is False  # 上一个还在后台跑，本轮只清理不认领
    assert processor.busy_count == 1
    rows = [await _fetch(db_session, first.id), await _fetch(db_session, second.id)]
    assert sorted(row.status for row in rows) == sorted([MEDIA_PROCESSING, MEDIA_PENDING])

    await processor.wait_idle()
    stats3 = await processor.run_round()
    assert stats3.claimed is True
    await processor.wait_idle()
    rows = [await _fetch(db_session, first.id), await _fetch(db_session, second.id)]
    assert all(row.status == MEDIA_READY for row in rows)


# ── L1 整改回归：清理标记（验收 P1-2）──


async def test_cleanup_soft_deleted_media_marks_and_skips(
    processor: MediaProcessor, db_session: AsyncSession, storage_root: Path
) -> None:
    """25 条软删记录跑两轮，25 个文件全部删掉、全部打标记；下一轮不再被扫到。

    断言以「最终静止」为准（清到没有可清的为止）：Windows 下刚写出的文件可能
    被瞬时锁住导致某轮删除失败，精确的每轮计数在重 IO 的全量跑里会偶发漂移。
    饿死 bug（永远只扫最旧 20 条）在这里表现为 cleaned 永远 >0、清不完。
    """
    # 开发库可能已有别的软删未清行（实跑残留）：先记存量，断言只看本用例的 25 条
    base_unmarked = int(
        (
            await db_session.execute(
                select(func.count())
                .select_from(LearnMedia)
                .where(
                    LearnMedia.is_deleted.is_(True),
                    LearnMedia.objects_cleaned_at.is_(None),
                )
            )
        ).scalar_one()
    )
    media_ids: list[uuid.UUID] = []
    for _ in range(25):
        media = await _seed(db_session, storage_root)
        await db_session.execute(
            sa_update(LearnMedia).where(LearnMedia.id == media.id).values(is_deleted=True)
        )
        media_ids.append(media.id)
    await db_session.flush()

    stats1 = await processor.run_round()
    stats2 = await processor.run_round()
    assert stats1.cleaned_soft_deleted_media + stats2.cleaned_soft_deleted_media >= base_unmarked + 20
    cleaned = 1
    for _ in range(6):  # 最多再补几轮重试瞬时失败的删除（全量跑下 IO 压力大，多几轮）
        stats = await processor.run_round()
        cleaned = stats.cleaned_soft_deleted_media
        if cleaned <= base_unmarked:
            break
    assert cleaned <= base_unmarked  # 静止：本用例的 25 条全清完，没有记录被饿在队列里

    for media_id in media_ids:
        row = await _fetch(db_session, media_id)
        assert row.objects_cleaned_at is not None
        assert not (storage_root / "safety" / row.original_key).exists()


async def test_cleanup_failed_keys_are_not_marked(
    processor: MediaProcessor,
    db_session: AsyncSession,
    storage_root: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """删除失败的记录不打标记、下一轮重试；成功的正常标记。"""
    from app.core import file_storage

    good = await _seed(db_session, storage_root)
    bad = await _seed(db_session, storage_root)
    for media in (good, bad):
        await db_session.execute(
            sa_update(LearnMedia).where(LearnMedia.id == media.id).values(is_deleted=True)
        )
    await db_session.flush()
    base_unmarked = int(
        (
            await db_session.execute(
                select(func.count())
                .select_from(LearnMedia)
                .where(
                    LearnMedia.is_deleted.is_(True),
                    LearnMedia.objects_cleaned_at.is_(None),
                )
            )
        ).scalar_one()
    )

    real_cleanup = file_storage.cleanup_object

    def _cleanup(module: str, key: str) -> None:
        if str(bad.id) in key:  # 存储键里的 uuid 带连字符
            raise RuntimeError("minio down")
        real_cleanup(module, key)

    monkeypatch.setattr(file_storage, "cleanup_object", _cleanup)
    await processor.run_round()
    bad_row = await _fetch(db_session, bad.id)
    assert bad_row.objects_cleaned_at is None  # 删除失败的不打标记（本用例的核心断言）
    # 只恢复自己打的补丁——monkeypatch.undo() 会连夹具（storage_root）的补丁一起撤掉
    monkeypatch.setattr(file_storage, "cleanup_object", real_cleanup)

    cleaned = 10**9
    for _ in range(6):  # 重试到静止：bad 下一轮删成功并打标记
        stats = await processor.run_round()
        cleaned = stats.cleaned_soft_deleted_media
        if cleaned <= base_unmarked:
            break
    assert cleaned <= base_unmarked
    assert (await _fetch(db_session, good.id)).objects_cleaned_at is not None
    assert (await _fetch(db_session, bad.id)).objects_cleaned_at is not None
    assert not (storage_root / "safety" / bad.original_key).exists()


# ── L1 整改回归：续租容错（验收 P3 小项）──


class _FailingSessions:
    """前 N 次 __aenter__ 抛错的会话工厂。"""

    def __init__(self, fail_left: int, *, inner: SessionFactory | None = None) -> None:
        self._fail_left = fail_left
        self._inner = inner

    def __call__(self) -> _FailingSessions:
        return self

    async def __aenter__(self) -> AsyncSession:
        if self._fail_left > 0:
            self._fail_left -= 1
            raise RuntimeError("db down")
        if self._inner is None:
            raise RuntimeError("db down")
        return await self._inner().__aenter__()

    async def __aexit__(self, *exc_info: object) -> None:
        return None


async def test_renew_loop_survives_transient_failure(
    db_session: AsyncSession,
    storage_root: Path,
    shared_session_factory: SessionFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """续租偶尔失败：重试后恢复，不取消处理。"""
    monkeypatch.setattr(
        "app.modules.safety.service.learn_media_process.LEASE_RENEW_SECONDS", 0.01
    )
    steps = {"v": 0}

    def clock() -> datetime:
        steps["v"] += 10  # 每次只前进 10 秒，永远到不了租约时长 120 秒
        return now() + timedelta(seconds=steps["v"])

    proc = MediaProcessor(
        sessions=_FailingSessions(fail_left=2, inner=shared_session_factory), clock=clock
    )
    await _seed(db_session, storage_root)
    claimed = await proc._claim(db_session)
    assert claimed is not None

    async def _work() -> None:
        await asyncio.sleep(0.5)

    target = asyncio.create_task(_work())
    renewal = asyncio.create_task(proc._renew_loop(claimed, target))
    await asyncio.wait_for(target, timeout=5)  # 正常跑完，没被取消
    renewal.cancel()
    with pytest.raises(asyncio.CancelledError):
        await renewal


async def test_renew_loop_cancels_processing_when_lease_lost(
    db_session: AsyncSession, storage_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """续租连续失败超过租约时长：取消处理任务，续租循环退出。"""
    monkeypatch.setattr(
        "app.modules.safety.service.learn_media_process.LEASE_RENEW_SECONDS", 0.01
    )
    steps = {"v": 0}

    def clock() -> datetime:
        steps["v"] += 60  # 每次失败前进 60 秒：两次失败就超过租约 120 秒
        return now() + timedelta(seconds=steps["v"])

    proc = MediaProcessor(sessions=_FailingSessions(fail_left=10**9), clock=clock)
    await _seed(db_session, storage_root)
    claimed = await proc._claim(db_session)
    assert claimed is not None

    async def _work() -> None:
        await asyncio.sleep(30)

    target = asyncio.create_task(_work())
    renewal = asyncio.create_task(proc._renew_loop(claimed, target))
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(target, timeout=5)  # 被续租循环取消
    await asyncio.wait_for(renewal, timeout=5)  # 循环自己退出了


# ── L1 整改回归：竖屏按显示方向缩放（验收 P2-1）──


def test_display_orientation_from_rotation() -> None:
    """旋转标记决定显示方向：编码 1920×1080 + 90° → 显示 1080×1920（竖屏）。"""
    rotated = ProbeResult("h264", "aac", 1920, 1080, 10.0, rotation=90)
    assert (rotated.display_width, rotated.display_height) == (1080, 1920)
    assert over_size_limit(rotated.display_width, rotated.display_height) is True
    assert scale_filter(rotated.display_width, rotated.display_height) == (
        f"scale='min({PORTRAIT_MAX_SHORT_EDGE},iw)':-2"
    )
    mirrored = ProbeResult("h264", "aac", 1920, 1080, 10.0, rotation=-90)
    assert (mirrored.display_width, mirrored.display_height) == (1080, 1920)
    half_turn = ProbeResult("h264", "aac", 1920, 1080, 10.0, rotation=180)
    assert (half_turn.display_width, half_turn.display_height) == (1920, 1080)
    no_rotation = ProbeResult("h264", "aac", 1920, 1080, 10.0)
    assert (no_rotation.display_width, no_rotation.display_height) == (1920, 1080)
    # 显示 720×1280 的竖屏恰好合规（短边＝720 不超）→ 只挪文件头
    edge = ProbeResult("h264", "aac", 1280, 720, 10.0, rotation=90)
    assert needs_reencode(edge) is False


async def test_portrait_video_scaled_by_display_orientation(
    db_session: AsyncSession, storage_root: Path, shared_session_factory: SessionFactory
) -> None:
    """真 ffmpeg：竖拍片（编码 1920×1080 + 旋转 90°）转出来是 720×1280。

    没装 ffmpeg/ffprobe 时跳过（便携版目录加进 PATH 后可用）。
    """
    ffmpeg = shutil.which("ffmpeg")
    ffprobe = shutil.which("ffprobe")
    if not ffmpeg or not ffprobe:
        pytest.skip("需要真 ffmpeg/ffprobe（便携版目录加进 PATH）")

    media = await _seed(db_session, storage_root)
    source = storage_root / "safety" / media.original_key
    # 造一条「编码 1920×1080 + 旋转 90°」的竖拍片（手机竖拍的存储形态）
    gen = await asyncio.create_subprocess_exec(
        ffmpeg, "-y", "-nostdin",
        "-display_rotation:v", "90",
        "-f", "lavfi", "-i", "testsrc2=size=1920x1080:duration=1:rate=10",
        "-c:v", "libx264", "-preset", "ultrafast",
        str(source),
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
    )
    if await gen.wait() != 0:  # 老 ffmpeg 没有 -display_rotation，退回 rotate 标签
        gen = await asyncio.create_subprocess_exec(
            ffmpeg, "-y", "-nostdin",
            "-f", "lavfi", "-i", "testsrc2=size=1920x1080:duration=1:rate=10",
            "-c:v", "libx264", "-preset", "ultrafast",
            "-metadata:s:v:0", "rotate=90",
            str(source),
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        assert await gen.wait() == 0, "测试竖拍片生成失败"

    proc = MediaProcessor(
        transcoder=FfmpegTranscoder(ffmpeg=ffmpeg, ffprobe=ffprobe),
        sessions=shared_session_factory,
    )
    try:
        await proc.run_round()
        await proc.wait_idle()
    finally:
        await proc.stop()

    row = await _fetch(db_session, media.id)
    assert row.status == MEDIA_READY
    # 成品按显示方向缩：短边 720 → 720×1280（成品无旋转标记，编码即显示）
    assert (row.width, row.height) == (720, 1280)
