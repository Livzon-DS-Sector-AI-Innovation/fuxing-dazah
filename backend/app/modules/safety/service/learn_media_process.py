"""媒体处理管线：认领（带租约）→ 后台任务处理 → 失败退避重试。

平台调度器是单循环串行且超时会直接取消协程——所以任务协程只负责「认领」，
认领到就 ``asyncio.create_task`` 交给后台任务并立刻返回；后台任务每 30 秒续
一次租约，进程关闭时 ``SafetyExtension.stop`` 取消它并释放租约。租约过期的
「处理中」记录下一轮自动被重新认领（进程被杀的恢复路径）。
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import uuid
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager, suppress
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, cast

from sqlalchemy import ColumnElement, and_, func, or_, select
from sqlalchemy import update as sa_update
from sqlalchemy.engine import CursorResult
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from app.core.database import async_session_factory
from app.core.time import now
from app.modules.safety.constants import (
    LESSON_VIDEO,
    MEDIA_FAILED,
    MEDIA_PENDING,
    MEDIA_PROCESSING,
    MEDIA_READY,
    MEDIA_UNTRANSCODED,
    MEDIA_UPLOADING,
)
from app.modules.safety.models import LearnMedia
from app.modules.safety.service import learn_media_store
from app.modules.safety.service.learn_transcode import (
    LEASE_RENEW_SECONDS,
    LEASE_SECONDS,
    MAX_ATTEMPTS,
    RETRY_BACKOFF_SECONDS,
    FfmpegTranscoder,
    Transcoder,
    needs_reencode,
)

logger = logging.getLogger(__name__)

#: 「上传中」记录停留超过这一天数，由处理轮顺带软删（进程被杀的残留）
UPLOADING_STALE_DAYS = 1.0
#: PDF 封面的目标宽度（像素）；图片封面的长边（像素）
PDF_COVER_WIDTH = 300
IMAGE_COVER_MAX_EDGE = 640


class RoundAlreadyRunningError(Exception):
    """上一轮认领还没结束，本轮跳过。"""


@dataclass(frozen=True, slots=True)
class ClaimedMedia:
    """认领到的媒体快照（脱离 ORM 传给后台任务）。"""

    id: uuid.UUID
    media_type: str
    extension: str
    original_key: str
    sha256: str
    content_type: str
    attempts: int
    claim_token: str


@dataclass(slots=True)
class RoundStats:
    """一轮的结果：是否认领到了活（可累积填充）。"""

    claimed: bool = False
    cleaned_tmp_dirs: int = 0
    cleaned_stale_uploads: int = 0
    cleaned_soft_deleted_media: int = 0
    cleaned_expired_snapshots: int = 0  # 到期抓拍图（L4；结果记录保留，只删对象）

    def as_dict(self) -> dict[str, int | bool]:
        return {
            "claimed": self.claimed,
            "cleaned_tmp_dirs": self.cleaned_tmp_dirs,
            "cleaned_stale_uploads": self.cleaned_stale_uploads,
            "cleaned_soft_deleted_media": self.cleaned_soft_deleted_media,
            "cleaned_expired_snapshots": self.cleaned_expired_snapshots,
        }


class ProcessingError(Exception):
    """处理过程中的业务失败（记进 last_error 摘要）。"""


class MediaProcessor:
    """单进程串行的媒体处理器；transcoder/sessions/clock 可注入（测试）。"""

    def __init__(
        self,
        *,
        transcoder: Transcoder | None = None,
        sessions: Callable[[], AbstractAsyncContextManager[AsyncSession]] | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._transcoder: Transcoder = transcoder or FfmpegTranscoder()
        self._sessions = sessions or async_session_factory
        self._clock = clock or now
        self._tasks: set[asyncio.Task[None]] = set()
        self._active_ids: set[uuid.UUID] = set()  # 本进程正在处理的媒体（认领时排除）
        self._stopped = False
        self._round_lock = asyncio.Lock()

    @property
    def transcoder(self) -> Transcoder:
        return self._transcoder

    @property
    def busy_count(self) -> int:
        """正在后台跑的处理任务数（页面状态接口用它）。"""
        return len([task for task in self._tasks if not task.done()])

    async def wait_idle(self) -> None:
        """等所有后台任务结束（测试收尾用，不留挂起任务）。"""
        pending = [task for task in self._tasks if not task.done()]
        if pending:
            await asyncio.gather(*pending)

    async def stop(self) -> None:
        """进程关闭：取消后台任务并释放它们持有的租约（回到待处理）。"""
        self._stopped = True
        tasks = [task for task in self._tasks if not task.done()]
        for task in tasks:
            task.cancel()
        for task in tasks:
            with suppress(asyncio.CancelledError, Exception):
                await task

    async def run_round(self) -> RoundStats:
        """定时一轮：清理残留 → （串行）认领一个 → 交后台任务立刻返回。

        串行（拍板 Q2A）：后台还有任务在跑时，本轮只做清理、不认领——
        安环科一次传多个视频也只能一个一个转，转码期间接口不抢 CPU。
        """
        if self._round_lock.locked():
            raise RoundAlreadyRunningError
        async with self._round_lock:
            stats = RoundStats()
            if self._stopped:
                return stats
            async with self._sessions() as db:
                stats.cleaned_tmp_dirs = await run_in_threadpool(
                    learn_media_store.cleanup_tmp_dirs, UPLOADING_STALE_DAYS
                )
                stats.cleaned_stale_uploads = await _expire_stale_uploads(db, self._clock())
                stats.cleaned_soft_deleted_media = await cleanup_soft_deleted_media(db)
                from app.modules.safety.service import (  # noqa: PLC0415
                    learn_snapshots,
                )
                from app.modules.safety.service.config import (
                    load_settings,  # noqa: PLC0415
                )

                settings = await load_settings(db)
                stats.cleaned_expired_snapshots = await learn_snapshots.cleanup_expired(
                    db,
                    retention_days=settings.learn_snapshot_retention_days,
                    moment=self._clock(),
                )
                claimed = None if self.busy_count > 0 else await self._claim(db)
                await db.commit()
            if claimed is None:
                return stats
            stats.claimed = True
            self._active_ids.add(claimed.id)
            task = asyncio.create_task(
                self._process_claimed(claimed), name=f"safety.learn.media.{claimed.id.hex}"
            )
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)
            task.add_done_callback(lambda _task: self._active_ids.discard(claimed.id))
            return stats

    # ── 认领 ──

    async def _claim(self, db: AsyncSession) -> ClaimedMedia | None:
        """一条带条件的 UPDATE 认领**一个**媒体；不先查后改。

        子查询按退避时间挑一条并 FOR UPDATE SKIP LOCKED，限制只更新一行——
        否则一轮会把所有待处理行都写上租约，多余行空持租约到期后被误标失败。
        """
        moment = self._clock()
        # 租约过期且重试用尽的「处理中」：直接标失败（等它的进程已经没了）
        await db.execute(
            sa_update(LearnMedia)
            .where(
                LearnMedia.is_deleted.is_(False),
                LearnMedia.status == MEDIA_PROCESSING,
                LearnMedia.lease_expires_at.is_not(None),
                LearnMedia.lease_expires_at < moment,
                LearnMedia.attempts >= MAX_ATTEMPTS,
            )
            .values(
                status=MEDIA_FAILED,
                last_error=f"租约过期且重试用尽（{MAX_ATTEMPTS} 次）",
                claim_token=None,
                lease_expires_at=None,
            )
        )
        token = uuid.uuid4().hex
        conditions = [
            LearnMedia.is_deleted.is_(False),
            or_(
                # 待处理：到点了（或从未设过退避时间）
                _pending_condition(moment),
                # 处理中但租约已过期（进程被杀）：重新认领
                _expired_lease_condition(moment),
            ),
        ]
        if self._active_ids:
            # 本进程正在处理的媒体不重复认领（租约续期出问题时双跑的保险）
            conditions.append(LearnMedia.id.not_in(list(self._active_ids)))
        claim_subquery = (
            select(LearnMedia.id)
            .where(*conditions)
            .order_by(func.coalesce(LearnMedia.next_attempt_at, LearnMedia.created_at))
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        stmt = (
            sa_update(LearnMedia)
            .where(LearnMedia.id.in_(claim_subquery))
            .values(
                status=MEDIA_PROCESSING,
                claim_token=token,
                lease_expires_at=moment + timedelta(seconds=LEASE_SECONDS),
                attempts=LearnMedia.attempts + 1,
            )
            # RETURNING 显式列：不用 ORM 实体，绕开身份映射里的旧值
            .returning(
                LearnMedia.id,
                LearnMedia.media_type,
                LearnMedia.extension,
                LearnMedia.original_key,
                LearnMedia.sha256,
                LearnMedia.content_type,
                LearnMedia.attempts,
            )
            .execution_options(synchronize_session=False)
        )
        row = (await db.execute(stmt)).first()
        if row is None:
            return None
        return ClaimedMedia(
            id=row.id,
            media_type=row.media_type,
            extension=row.extension,
            original_key=row.original_key,
            sha256=row.sha256,
            content_type=row.content_type,
            attempts=int(row.attempts),
            claim_token=token,
        )

    # ── 后台处理 ──

    async def _process_claimed(self, claimed: ClaimedMedia) -> None:
        """后台任务：真正干活的地方；结束时落终态。"""
        learn_media_store.remove_tmp_dir(claimed.id)
        tmp = learn_media_store.tmp_dir(claimed.id)
        processing_task = asyncio.current_task()
        if processing_task is None:  # pragma: no cover - 由 create_task 启动，必有
            raise RuntimeError("处理任务必须由 asyncio.create_task 启动")
        renewal = asyncio.create_task(
            self._renew_loop(claimed, processing_task),
            name=f"safety.learn.media.lease.{claimed.id.hex}",
        )
        try:
            if claimed.media_type == LESSON_VIDEO:
                await self._process_video(claimed, tmp)
            else:
                await self._process_doc(claimed, tmp)
        except asyncio.CancelledError:
            await self._release(claimed)
            raise
        except Exception as exc:
            logger.exception("safety 媒体处理失败：%s", claimed.id)
            await self._mark_failed(claimed, exc)
        finally:
            renewal.cancel()
            with suppress(asyncio.CancelledError):
                await renewal
            learn_media_store.remove_tmp_dir(claimed.id)

    async def _renew_loop(self, claimed: ClaimedMedia, processing_task: asyncio.Task[None]) -> None:
        """每 30 秒续一次租约，直到任务被取消。

        续租失败接住重试（短暂退避）；连续失败超过一个租约时长就取消处理
        任务——租约已经保不住，别的进程可能接手，本进程继续跑会双写。
        """
        failure_since: datetime | None = None
        while True:
            await asyncio.sleep(LEASE_RENEW_SECONDS)
            try:
                await self._renew_lease(claimed)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("safety 媒体租约续期失败：%s", claimed.id)
                moment = self._clock()
                if failure_since is None:
                    failure_since = moment
                elif moment - failure_since >= timedelta(seconds=LEASE_SECONDS):
                    logger.error(
                        "safety 媒体 %s 租约续期持续失败超过租约时长，取消本次处理", claimed.id
                    )
                    processing_task.cancel()
                    return
                await asyncio.sleep(min(5.0, LEASE_RENEW_SECONDS))
            else:
                failure_since = None

    async def _renew_lease(self, claimed: ClaimedMedia) -> None:
        moment = self._clock()
        async with self._sessions() as db:
            await db.execute(
                sa_update(LearnMedia)
                .where(
                    LearnMedia.id == claimed.id,
                    LearnMedia.claim_token == claimed.claim_token,
                    LearnMedia.status == MEDIA_PROCESSING,
                )
                .values(lease_expires_at=moment + timedelta(seconds=LEASE_SECONDS))
            )
            await db.commit()

    async def _release(self, claimed: ClaimedMedia) -> None:
        """进程关闭/取消：释放租约，回到待处理（次数已计入，不回退）。"""
        with suppress(Exception):
            async with self._sessions() as db:
                await db.execute(
                    sa_update(LearnMedia)
                    .where(
                        LearnMedia.id == claimed.id,
                        LearnMedia.claim_token == claimed.claim_token,
                        LearnMedia.status == MEDIA_PROCESSING,
                    )
                    .values(status=MEDIA_PENDING, claim_token=None, lease_expires_at=None)
                )
                await db.commit()

    async def _mark_failed(self, claimed: ClaimedMedia, exc: Exception) -> None:
        """失败：次数没用尽退避重试（回到待处理），用尽标失败。"""
        summary = _error_summary(exc)
        moment = self._clock()
        async with self._sessions() as db:
            await db.execute(
                sa_update(LearnMedia)
                .where(
                    LearnMedia.id == claimed.id,
                    LearnMedia.claim_token == claimed.claim_token,
                    LearnMedia.status == MEDIA_PROCESSING,
                )
                .values(
                    status=MEDIA_PENDING
                    if claimed.attempts < MAX_ATTEMPTS
                    else MEDIA_FAILED,
                    last_error=summary if claimed.attempts >= MAX_ATTEMPTS else None,
                    next_attempt_at=(
                        moment + timedelta(seconds=RETRY_BACKOFF_SECONDS)
                        if claimed.attempts < MAX_ATTEMPTS
                        else None
                    ),
                    claim_token=None,
                    lease_expires_at=None,
                )
            )
            await db.commit()

    async def _finalize(
        self,
        claimed: ClaimedMedia,
        *,
        status: str,
        processed_key: str | None,
        processed_sha256: str | None,
        cover_key: str | None,
        cover_sha256: str | None,
        duration_seconds: float | None,
        width: int | None,
        height: int | None,
        page_count: int | None,
    ) -> None:
        """落终态（ready/untranscoded）；认领号对不上说明被别人接手，不覆盖。"""
        async with self._sessions() as db:
            await db.execute(
                sa_update(LearnMedia)
                .where(
                    LearnMedia.id == claimed.id,
                    LearnMedia.claim_token == claimed.claim_token,
                    LearnMedia.status == MEDIA_PROCESSING,
                )
                .values(
                    status=status,
                    processed_key=processed_key,
                    processed_sha256=processed_sha256,
                    cover_key=cover_key,
                    cover_sha256=cover_sha256,
                    duration_seconds=duration_seconds,
                    width=width,
                    height=height,
                    page_count=page_count,
                    processed_at=self._clock(),
                    claim_token=None,
                    lease_expires_at=None,
                )
            )
            await db.commit()

    # ── 视频 ──

    async def _process_video(self, claimed: ClaimedMedia, tmp: Path) -> None:
        source = tmp / f"source.{claimed.extension}"
        if not await learn_media_store.download_to_tmp(claimed.original_key, source):
            raise ProcessingError("原片不可读（存储对象缺失）")

        if not await self._transcoder.available():
            # 没有转码工具：不处理，原片照常能播
            await self._finalize(
                claimed,
                status=MEDIA_UNTRANSCODED,
                processed_key=claimed.original_key,
                processed_sha256=claimed.sha256,
                cover_key=None,
                cover_sha256=None,
                duration_seconds=None,
                width=None,
                height=None,
                page_count=None,
            )
            return

        probe = await self._transcoder.probe(source)
        if probe is None:
            raise ProcessingError("ffprobe 无法读取视频（文件损坏或不是视频）")

        target = tmp / "video.mp4"
        if needs_reencode(probe):
            # 传显示宽高：手机竖拍的片子编码是 1920×1080 加旋转标记，
            # ffmpeg 自动旋转发生在滤镜之前，滤镜按显示方向封短边 720
            await self._transcoder.reencode(
                source,
                target,
                width=probe.display_width,
                height=probe.display_height,
            )
        else:
            await self._transcoder.faststart(source, target)

        final = await self._transcoder.probe(target)
        if final is None:
            final = probe  # 成品 probe 失败时按源片信息落库（极少见）

        cover = tmp / "cover.jpg"
        await self._transcoder.extract_cover(target, cover, _cover_at(final.duration_seconds))

        # 先算 SHA 再入库：本地分支的入库是移动文件，入库后原路径就没了
        processed_sha = await _file_sha256(target)
        cover_sha = await _file_sha256(cover)
        await learn_media_store.store_from_file(
            learn_media_store.processed_key(claimed.id), target, "video/mp4"
        )
        await learn_media_store.store_from_file(
            learn_media_store.cover_key(claimed.id), cover, "image/jpeg"
        )
        await self._finalize(
            claimed,
            status=MEDIA_READY,
            processed_key=learn_media_store.processed_key(claimed.id),
            processed_sha256=processed_sha,
            cover_key=learn_media_store.cover_key(claimed.id),
            cover_sha256=cover_sha,
            duration_seconds=final.duration_seconds,
            width=final.width,
            height=final.height,
            page_count=None,
        )

    # ── 教材（PDF／图片）──

    async def _process_doc(self, claimed: ClaimedMedia, tmp: Path) -> None:
        source = tmp / f"source.{claimed.extension}"
        if not await learn_media_store.download_to_tmp(claimed.original_key, source):
            raise ProcessingError("教材不可读（存储对象缺失）")

        if claimed.extension == "pdf":  # 库里的扩展名不带点
            page_count = await run_in_threadpool(_pdf_page_count, source)
            cover = tmp / "cover.jpg"
            await run_in_threadpool(_render_pdf_cover, source, cover, PDF_COVER_WIDTH)
            width = height = None
        else:
            width, height = await run_in_threadpool(_image_size, source)
            page_count = None
            cover = tmp / "cover.jpg"
            await run_in_threadpool(_make_image_cover, source, cover, IMAGE_COVER_MAX_EDGE)

        cover_sha = await _file_sha256(cover)
        await learn_media_store.store_from_file(
            learn_media_store.cover_key(claimed.id), cover, "image/jpeg"
        )
        await self._finalize(
            claimed,
            status=MEDIA_READY,
            processed_key=None,  # 教材取流给原文件，无成品
            processed_sha256=None,
            cover_key=learn_media_store.cover_key(claimed.id),
            cover_sha256=cover_sha,
            duration_seconds=None,
            width=width,
            height=height,
            page_count=page_count,
        )


# ── 模块级单例（lifecycle 的 stop 与路由共用）──
media_processor = MediaProcessor()


# ── 辅助 ──


def _pending_condition(moment: datetime) -> ColumnElement[bool]:
    return and_(
        LearnMedia.status == MEDIA_PENDING,
        or_(LearnMedia.next_attempt_at.is_(None), LearnMedia.next_attempt_at <= moment),
    )


def _expired_lease_condition(moment: datetime) -> ColumnElement[bool]:
    return and_(
        LearnMedia.status == MEDIA_PROCESSING,
        LearnMedia.lease_expires_at.is_not(None),
        LearnMedia.lease_expires_at < moment,
        LearnMedia.attempts < MAX_ATTEMPTS,
    )


async def _expire_stale_uploads(db: AsyncSession, moment: datetime) -> int:
    """上传中超过一天：软删（进程被杀的残留；文件由 tmp 清理与软删对象清理兜底）。"""
    cutoff = moment - timedelta(days=UPLOADING_STALE_DAYS)
    result = cast(
        CursorResult[Any],
        await db.execute(
            sa_update(LearnMedia)
            .where(
                LearnMedia.is_deleted.is_(False),
                LearnMedia.status == MEDIA_UPLOADING,
                LearnMedia.updated_at < cutoff,
            )
            .values(is_deleted=True)
        ),
    )
    return int(result.rowcount or 0)


def _error_summary(exc: Exception) -> str:
    return str(exc)[:512] or exc.__class__.__name__


def _cover_at(duration_seconds: float) -> float:
    """截帧时刻：取 10% 处、0.5–3 秒之间（避开可能的全黑首帧）。"""
    return min(3.0, max(0.5, duration_seconds * 0.1))


async def _file_sha256(path: Path) -> str:
    def _digest() -> str:
        hasher = hashlib.sha256()
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                hasher.update(chunk)
        return hasher.hexdigest()

    return await run_in_threadpool(_digest)


# ── PDF／图片的同步处理（线程池里跑）──


def _pdf_page_count(source: Path) -> int:
    import pymupdf  # noqa: PLC0415

    doc = pymupdf.open(source)  # type: ignore[no-untyped-call]
    try:
        if doc.needs_pass:
            raise ProcessingError("PDF 已加密，无法处理")
        return int(doc.page_count)
    finally:
        doc.close()  # type: ignore[no-untyped-call]


def _render_pdf_cover(source: Path, target: Path, width: int) -> None:
    import pymupdf  # noqa: PLC0415

    doc = pymupdf.open(source)  # type: ignore[no-untyped-call]
    try:
        if doc.needs_pass:
            raise ProcessingError("PDF 已加密，无法处理")
        page = doc[0]
        rect = page.rect
        scale = width / rect.width if rect.width else 1.0
        pixmap = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale))  # type: ignore[no-untyped-call]
        target.write_bytes(pixmap.tobytes("jpeg"))  # type: ignore[no-untyped-call]
    finally:
        doc.close()  # type: ignore[no-untyped-call]


def _image_size(source: Path) -> tuple[int, int]:
    from PIL import Image  # noqa: PLC0415

    with Image.open(source) as image:
        return int(image.width), int(image.height)


def _make_image_cover(source: Path, target: Path, max_edge: int) -> None:
    from PIL import Image  # noqa: PLC0415

    with Image.open(source) as image:
        converted = image.convert("RGB") if image.mode not in ("RGB", "L") else image
        converted.thumbnail((max_edge, max_edge))
        converted.save(target, "JPEG", quality=85)


async def reprocess_media(db: AsyncSession, media_id: uuid.UUID) -> LearnMedia:
    """重新处理：失败/未转码/就绪 → 待处理，次数清零。

    旧成品与封面的存储对象不在这里删（Q7B：文件删除必须在 DB 提交成功之后）
    ——记录重置后，旧对象由处理轮的「软删媒体对象清理」兜底删除（幂等）。
    处理中或待处理中的媒体不用重新处理（409）。
    """
    stmt = select(LearnMedia).where(
        LearnMedia.id == media_id,
        LearnMedia.is_deleted.is_(False),
    )
    media = (await db.execute(stmt)).scalar_one_or_none()
    if media is None:
        from app.core.exceptions import NotFoundException  # noqa: PLC0415

        raise NotFoundException("媒体", str(media_id))
    if media.status not in (MEDIA_FAILED, MEDIA_UNTRANSCODED, MEDIA_READY):
        from fastapi import status as http_status  # noqa: PLC0415

        from app.core.exceptions import AppException  # noqa: PLC0415

        raise AppException(
            status_code=http_status.HTTP_409_CONFLICT,
            message="该媒体正在处理或已排队，无需重新处理",
        )

    # Q7B：先采集要删的旧成品/封面键（原片键除外——它是源文件），再清字段
    stale_keys = [
        key
        for key in (media.processed_key, media.cover_key)
        if key and key != media.original_key
    ]
    media.status = MEDIA_PENDING
    media.attempts = 0
    media.next_attempt_at = None
    media.last_error = None
    media.claim_token = None
    media.lease_expires_at = None
    media.processed_key = None
    media.processed_sha256 = None
    media.cover_key = None
    media.cover_sha256 = None
    media.processed_at = None
    await db.flush()
    refreshed = (
        await db.execute(
            select(LearnMedia)
            .where(LearnMedia.id == media_id)
            .execution_options(populate_existing=True)
        )
    ).scalar_one()
    # 提交成功之后才删文件
    await db.commit()
    if stale_keys:
        await learn_media_store.delete_keys(stale_keys)
    return refreshed


async def cleanup_soft_deleted_media(db: AsyncSession, *, limit: int = 20) -> int:
    """软删媒体的残留对象（换媒体/重新处理/删课程留下的），每轮清一批。

    Q7B 的兜底路径：记录软删时不删文件（文件删除必须发生在 DB 提交之后），
    处理轮在这里补上——存储删除幂等，重复删不存在的对象是安全空操作。
    只扫「还没清理过」的记录（``objects_cleaned_at`` 为空）：全部键删除成功
    就打标记，本轮之后不再占用名额；删除失败的留在下一轮重试。
    """
    stmt = (
        select(LearnMedia)
        .where(
            LearnMedia.is_deleted.is_(True),
            LearnMedia.objects_cleaned_at.is_(None),
        )
        .order_by(LearnMedia.updated_at)
        .limit(limit)
    )
    rows = (await db.execute(stmt)).scalars().all()
    if not rows:
        return 0
    keys: list[str] = []
    for media in rows:
        for key in (media.original_key, media.processed_key, media.cover_key):
            if key and key not in keys:
                keys.append(key)
    failed = set(await learn_media_store.delete_keys(keys))
    moment = now()
    cleaned = 0
    for media in rows:
        media_keys = [
            key for key in (media.original_key, media.processed_key, media.cover_key) if key
        ]
        if any(key in failed for key in media_keys):
            continue  # 有键没删掉：不打标记，下一轮再试
        media.objects_cleaned_at = moment
        cleaned += 1
    await db.flush()
    return cleaned


# ── 状态汇总（课程库页面与 L4 设置页用）──


async def media_status_counts(db: AsyncSession) -> dict[str, int]:
    """六种处理状态各多少条（不含软删；空状态补 0）。"""
    stmt = (
        select(LearnMedia.status, func.count())
        .where(LearnMedia.is_deleted.is_(False))
        .group_by(LearnMedia.status)
    )
    counts = {status: 0 for status in (
        MEDIA_UPLOADING, MEDIA_PENDING, MEDIA_PROCESSING, MEDIA_READY, MEDIA_UNTRANSCODED, MEDIA_FAILED,
    )}
    for status_code, count in (await db.execute(stmt)).all():
        counts[status_code] = int(count)
    return counts
