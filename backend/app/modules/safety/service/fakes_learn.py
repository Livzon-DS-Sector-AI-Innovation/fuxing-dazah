"""L1 的测试假件：假转码器（预设结果＋写假成品文件＋记录调用）。

假存储不在这里——存储打桩是按用例 monkeypatch ``file_storage`` 的函数；
假时钟走注入的 ``clock`` 可调用。
"""

from __future__ import annotations

import asyncio
from pathlib import Path

from app.modules.safety.service.learn_transcode import (
    ProbeResult,
    TranscodeError,
)

FAKE_VIDEO_BYTES = b"FAKE-VIDEO-MP4"
FAKE_FASTSTART_BYTES = b"FAKE-FASTSTART-MP4"
FAKE_COVER_BYTES = b"FAKE-COVER-JPEG"


class FakeTranscoder:
    """转码器的假实现：返回预设 ProbeResult，写出假成品，按需注入失败与延迟。"""

    def __init__(
        self,
        *,
        probe_result: ProbeResult | None = None,
        fail_times: int = 0,
        is_available: bool = True,
        delay_seconds: float = 0.0,
    ) -> None:
        self.probe_result = probe_result
        self.fail_times = fail_times
        self.is_available = is_available
        self.delay_seconds = delay_seconds
        self.calls: list[str] = []

    async def _pause(self) -> None:
        if self.delay_seconds:
            await asyncio.sleep(self.delay_seconds)

    async def available(self) -> bool:
        self.calls.append("available")
        return self.is_available

    async def probe(self, source: Path) -> ProbeResult | None:
        self.calls.append(f"probe:{source.name}")
        return self.probe_result

    async def reencode(self, source: Path, target: Path, *, width: int, height: int) -> None:
        self.calls.append(f"reencode:{source.name}->{target.name}")
        await self._pause()
        if self.fail_times > 0:
            self.fail_times -= 1
            raise TranscodeError("fake 转码失败")
        target.write_bytes(FAKE_VIDEO_BYTES)

    async def faststart(self, source: Path, target: Path) -> None:
        self.calls.append(f"faststart:{source.name}->{target.name}")
        await self._pause()
        if self.fail_times > 0:
            self.fail_times -= 1
            raise TranscodeError("fake faststart 失败")
        target.write_bytes(FAKE_FASTSTART_BYTES)

    async def extract_cover(self, source: Path, target: Path, at_seconds: float) -> None:
        self.calls.append(f"cover:{source.name}@{at_seconds:.2f}")
        await self._pause()
        target.write_bytes(FAKE_COVER_BYTES)
