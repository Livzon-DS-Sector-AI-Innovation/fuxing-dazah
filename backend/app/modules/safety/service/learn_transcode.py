"""转码器接口与 ffmpeg 实现；重编码/挪文件头的判定纯函数。

规格是代码固定值（2026-12-14 拍板 Q2A，不做设置项）：输出 H.264+AAC、
``yuv420p``、``faststart``；横屏长边≤1280、竖屏短边≤720，只在超出时缩小、
不放大；CRF 23、preset veryfast、限 2 线程（解码/编码两侧都限）。源片已
合规时只挪文件头。手机竖拍的片子编码尺寸是 1920×1080 加旋转标记，ffmpeg
在滤镜**之前**自动旋转——尺寸判定与缩放滤镜一律按**播放方向**（显示宽高）。
子进程：``asyncio.create_subprocess_exec``、``-nostdin``、低优先级（Windows
低于正常优先级 / POSIX nice）、输出不走管道（stderr 丢弃，错误只记退出码）、
超时与被取消时终止子进程。
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import subprocess
import sys
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

logger = logging.getLogger(__name__)

# ── 转码规格（固定值）──
LANDSCAPE_MAX_LONG_EDGE = 1280
PORTRAIT_MAX_SHORT_EDGE = 720
CRF = "23"
PRESET = "veryfast"
FFMPEG_THREADS = "2"

#: 重试上限与退避（处理状态机的固定值）
MAX_ATTEMPTS = 3
RETRY_BACKOFF_SECONDS = 300
#: 认领租约与续租间隔
LEASE_SECONDS = 120
LEASE_RENEW_SECONDS = 30
#: 单个 ffmpeg 子进程的超时（秒）；超时按失败处理并终止子进程
SUBPROCESS_TIMEOUT_SECONDS = 3600


class TranscodeError(Exception):
    """转码子进程失败（错误摘要只带退出码，不带整段输出）。"""


@dataclass(frozen=True, slots=True)
class ProbeResult:
    """ffprobe 的关键信息。"""

    codec_name: str  # 视频编码（h264/hevc/…）
    audio_codec: str | None  # 无音轨为 None
    width: int  # 编码宽（旋转标记之前）
    height: int  # 编码高
    duration_seconds: float
    rotation: int = 0  # 显示旋转标记（度；±90/270 时播放宽高对调）

    @property
    def display_width(self) -> int:
        """播放时的宽（显示方向）。"""
        return self.height if abs(self.rotation) % 180 == 90 else self.width

    @property
    def display_height(self) -> int:
        """播放时的高（显示方向）。"""
        return self.width if abs(self.rotation) % 180 == 90 else self.height


def is_landscape(width: int, height: int) -> bool:
    """按**显示宽高**判断播放方向（宽≥高为横屏）。"""
    return width >= height


def over_size_limit(width: int, height: int) -> bool:
    """横屏看长边（≤1280），竖屏看短边（＝宽，≤720）；宽高传**显示**尺寸。"""
    if is_landscape(width, height):
        return width > LANDSCAPE_MAX_LONG_EDGE
    return width > PORTRAIT_MAX_SHORT_EDGE


def scale_filter(width: int, height: int) -> str:
    """超出限制时的缩放滤镜（只缩不放）；宽高传**显示**尺寸。

    ffmpeg 的自动旋转发生在滤镜之前，滤镜里的 ``iw`` 已经是显示宽：
    横屏封长边 1280、竖屏封短边（＝显示宽）720，同一个滤镜形式都能表达。
    """
    cap = LANDSCAPE_MAX_LONG_EDGE if is_landscape(width, height) else PORTRAIT_MAX_SHORT_EDGE
    return f"scale='min({cap},iw)':-2"


def needs_reencode(probe: ProbeResult) -> bool:
    """已是 H.264+AAC 且**显示**分辨率不超标 → 只挪文件头（faststart），不重编码。"""
    if probe.codec_name != "h264":
        return True
    if probe.audio_codec not in (None, "aac"):
        return True
    return over_size_limit(probe.display_width, probe.display_height)


@runtime_checkable
class Transcoder(Protocol):
    """转码器接口：测试注入假实现（返回预设结果并写假成品文件）。"""

    async def available(self) -> bool:
        """ffmpeg/ffprobe 是否可用。"""
        ...

    async def probe(self, source: Path) -> ProbeResult | None:
        """取编码、宽高、时长、有无音轨、旋转标记；读不了返回 None。"""
        ...
    async def reencode(self, source: Path, target: Path, *, width: int, height: int) -> None:
        """按规格重编码（宽高传**显示**尺寸，滤镜只缩不放）。"""
        ...

    async def faststart(self, source: Path, target: Path) -> None:
        """已合规格的源片：只把文件头挪到文件前面。"""
        ...

    async def extract_cover(self, source: Path, target: Path, at_seconds: float) -> None:
        """从成品里截一帧当封面（JPEG）。"""
        ...


class FfmpegTranscoder:
    """调子进程的转码器；二进制可注入（便携目录/容器路径不同时用）。"""

    def __init__(self, *, ffmpeg: str = "ffmpeg", ffprobe: str = "ffprobe") -> None:
        self._ffmpeg = ffmpeg
        self._ffprobe = ffprobe

    async def available(self) -> bool:
        return shutil.which(self._ffmpeg) is not None and shutil.which(self._ffprobe) is not None

    async def probe(self, source: Path) -> ProbeResult | None:
        proc = await asyncio.create_subprocess_exec(
            self._ffprobe,
            "-v", "quiet",
            "-print_format", "json",
            "-show_format", "-show_streams",
            str(source),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        stdout, _ = await proc.communicate()
        if proc.returncode != 0:
            return None
        try:
            info = json.loads(stdout)
            video = next(s for s in info["streams"] if s.get("codec_type") == "video")
            audio = next((s for s in info["streams"] if s.get("codec_type") == "audio"), None)
            return ProbeResult(
                codec_name=str(video["codec_name"]),
                audio_codec=str(audio["codec_name"]) if audio else None,
                width=int(video["width"]),
                height=int(video["height"]),
                duration_seconds=float(info["format"]["duration"]),
                rotation=_probe_rotation(video),
            )
        except (KeyError, StopIteration, TypeError, ValueError):
            logger.warning("safety 媒体 ffprobe 输出解析失败：%s", source.name)
            return None

    async def reencode(self, source: Path, target: Path, *, width: int, height: int) -> None:
        await self._run([
            self._ffmpeg, "-y", "-nostdin",
            # 输入侧限解码线程：HEVC 的解码线程数只认 -i 之前的 -threads
            "-threads", FFMPEG_THREADS,
            "-i", str(source),
            "-c:v", "libx264", "-preset", PRESET, "-crf", CRF,
            "-vf", scale_filter(width, height),
            "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-threads", FFMPEG_THREADS,
            "-movflags", "+faststart",
            str(target),
        ])

    async def faststart(self, source: Path, target: Path) -> None:
        await self._run([
            self._ffmpeg, "-y", "-nostdin",
            "-i", str(source),
            "-c", "copy",
            "-movflags", "+faststart",
            str(target),
        ])

    async def extract_cover(self, source: Path, target: Path, at_seconds: float) -> None:
        await self._run([
            self._ffmpeg, "-y", "-nostdin",
            "-ss", f"{max(at_seconds, 0.0):.2f}",
            "-i", str(source),
            "-frames:v", "1", "-q:v", "2",
            str(target),
        ])

    async def _run(self, args: list[str]) -> None:
        kwargs: dict[str, object] = {
            "stdout": asyncio.subprocess.DEVNULL,
            "stderr": asyncio.subprocess.DEVNULL,
        }
        if sys.platform == "win32":
            below_normal = getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", None)
            if below_normal is not None:
                kwargs["creationflags"] = below_normal
        else:
            kwargs["preexec_fn"] = lambda: os.nice(10)  # noqa: PLW1509 低优先级转码不抢接口的 CPU

        binary = Path(args[0]).name
        proc = await asyncio.create_subprocess_exec(*args, **kwargs)  # type: ignore[arg-type]
        try:
            returncode = await asyncio.wait_for(proc.wait(), timeout=SUBPROCESS_TIMEOUT_SECONDS)
        except TimeoutError:  # asyncio.TimeoutError 是内建 TimeoutError 的别名（3.11+）
            await _terminate(proc)
            raise TranscodeError(
                f"{binary} 超时（超过 {SUBPROCESS_TIMEOUT_SECONDS} 秒未完成）"
            ) from None
        except asyncio.CancelledError:
            # 任务被取消（关停/租约丢失）时不留孤儿 ffmpeg 进程
            await _terminate(proc)
            raise
        if returncode != 0:
            raise TranscodeError(f"{binary} 失败（退出码 {returncode}）")


async def _terminate(proc: asyncio.subprocess.Process) -> None:
    """终止子进程并收尸；重复 kill / 已退出都安全。"""
    with suppress(ProcessLookupError):
        proc.kill()
    with suppress(Exception):
        await proc.wait()


def _probe_rotation(video: dict[str, Any]) -> int:
    """读视频流的旋转标记（度）。新版 ffprobe 在 side_data_list 的 Display
    Matrix 里，老版在 tags.rotate；没有标记返回 0。"""
    for entry in video.get("side_data_list") or []:
        if isinstance(entry, dict) and entry.get("rotation") is not None:
            try:
                return int(float(entry["rotation"]))
            except (TypeError, ValueError):
                break
    tags = video.get("tags")
    raw = tags.get("rotate") if isinstance(tags, dict) else None
    if raw is not None:
        try:
            return int(float(str(raw)))
        except (TypeError, ValueError):
            return 0
    return 0
