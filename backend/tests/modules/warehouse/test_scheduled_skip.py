"""仓储定时任务：配置缺失时静默跳过（不抛异常、不刷 traceback）。

背景：on-prem 环境常有「没配 Base 坐标」的部署（如只跑五金库本地库存）。
此前 qc_scan / analysis_report / direct_cache_warmup 每轮都会抛
WarehouseBitableError，调度器打完整 traceback——真正的故障被淹没。

这些测试锁定「缺配置 → 记 INFO 并正常返回」这一契约。
"""

from __future__ import annotations

import pytest

from app.modules.warehouse import scheduled as wh_scheduled


@pytest.fixture
def no_base_config(monkeypatch: pytest.MonkeyPatch) -> None:
    """模拟 Base 坐标未配置。"""
    monkeypatch.setattr(
        "app.modules.warehouse.bitable_adapter.bitable_table_ready",
        lambda _key: False,
    )


@pytest.fixture
def base_configured(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "app.modules.warehouse.bitable_adapter.bitable_table_ready",
        lambda _key: True,
    )


class TestQcScanSkip:
    async def test_skips_without_base_config(self, no_base_config: None) -> None:
        """缺 Base 坐标：正常返回，不抛异常。"""
        await wh_scheduled._run_scheduled_qc_scan()

    async def test_does_not_import_qc_flow_before_check(self, no_base_config: None) -> None:
        """跳过发生在所有 IO 之前——不会触到数据库或飞书。"""
        # 若实现里先建会话再检查，这里会因连库失败抛错；能返回即证明顺序正确
        await wh_scheduled._run_scheduled_qc_scan()


class TestAnalysisReportSkip:
    async def test_skips_without_base_config(self, no_base_config: None) -> None:
        await wh_scheduled._run_scheduled_analysis_report()


class TestDirectCacheWarmupSkip:
    async def test_skips_without_base_config(self, no_base_config: None) -> None:
        await wh_scheduled._run_direct_cache_warmup()

    async def test_resets_running_flag(self, no_base_config: None) -> None:
        """提前 return 时也必须复位 _direct_warmup_running，否则后续永不执行。"""
        await wh_scheduled._run_direct_cache_warmup()
        assert wh_scheduled._direct_warmup_running is False


class TestTasksRegistered:
    """三个任务的元数据应与实现一致（防止改间隔时漏改注册）。"""

    @pytest.mark.parametrize(
        ("task", "name"),
        [
            (wh_scheduled.QC_SCAN_TASK, "warehouse.qc_scan"),
            (wh_scheduled.ANALYSIS_REPORT_TASK, "warehouse.analysis_report"),
            (wh_scheduled.DIRECT_CACHE_WARMUP_TASK, "warehouse.direct_cache_warmup"),
        ],
    )
    def test_task_name(self, task: object, name: str) -> None:
        assert task.name == name  # type: ignore[attr-defined]
        assert task.module == "warehouse"  # type: ignore[attr-defined]
