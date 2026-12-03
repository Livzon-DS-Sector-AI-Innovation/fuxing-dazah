"""镜像全量对账的触发节拍：按墙钟间隔，不按进程内计数。

2026-12-02 修的 bug：原实现用模块级 `_mirror_tick` 累加到 30 才跑全量对账，
**每次进程重启归零**。开发期一天重启十几次，计数器永远到不了 30，全量对账
一次都没跑过 → Bitable 孤儿行一路堆积（实测 394 条平台物资 vs 924 条镜像）。
"""
from __future__ import annotations

import pytest

from app.modules.warehouse.hardware import scheduled as wh_sched


@pytest.fixture(autouse=True)
def _reset_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    """每个用例从「刚启动」状态开始（时间戳 0，首轮即触发）。"""
    monkeypatch.setattr(wh_sched, "_last_full_reconcile_at", 0.0)


class TestFullReconcileTrigger:
    def test_first_tick_triggers(self) -> None:
        """进程启动后首轮就要对账——不能等 30 分钟才有第一次。"""
        assert wh_sched._should_run_full_reconcile() is True

    def test_second_tick_suppressed(self) -> None:
        """首轮触发后，紧接着的一轮不应再触发。"""
        wh_sched._should_run_full_reconcile()
        assert wh_sched._should_run_full_reconcile() is False

    def test_triggers_after_interval(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """距上次对账超过间隔 → 再次触发。"""
        base = 10_000.0
        # 上次对账在 base（此刻距上次 0 秒）
        monkeypatch.setattr(wh_sched, "_last_full_reconcile_at", base)
        monkeypatch.setattr(wh_sched.time, "monotonic", lambda: base)
        assert wh_sched._should_run_full_reconcile() is False   # 刚对过，不触发

        # 间隔内
        monkeypatch.setattr(
            wh_sched.time, "monotonic",
            lambda: base + wh_sched._MIRROR_FULL_RECONCILE_INTERVAL_SECONDS - 1,
        )
        assert wh_sched._should_run_full_reconcile() is False

        # 刚好到达间隔
        monkeypatch.setattr(
            wh_sched.time, "monotonic",
            lambda: base + wh_sched._MIRROR_FULL_RECONCILE_INTERVAL_SECONDS,
        )
        assert wh_sched._should_run_full_reconcile() is True

    def test_restart_does_not_reset_progress(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """核心回归：重启（时间戳不归零）不应让「距上次对账」重新从 0 计。

        场景：20 分钟前刚对过账 → 此刻重启 → 应该还剩 10 分钟才触发，
        而不是「重启归零 → 又要等 30 分钟」。
        """
        now = 5000.0
        twenty_min_ago = now - 1200
        # 模拟「重启后：模块变量保留上次对账时间戳」
        monkeypatch.setattr(wh_sched, "_last_full_reconcile_at", twenty_min_ago)
        monkeypatch.setattr(wh_sched.time, "monotonic", lambda: now)
        # 距今才 20 分钟，不足 30 → 不触发
        assert wh_sched._should_run_full_reconcile() is False

        # 再走 10 分钟（累计 30）→ 触发
        monkeypatch.setattr(wh_sched.time, "monotonic", lambda: now + 600)
        assert wh_sched._should_run_full_reconcile() is True

    def test_interval_is_30_minutes(self) -> None:
        assert wh_sched._MIRROR_FULL_RECONCILE_INTERVAL_SECONDS == 1800
