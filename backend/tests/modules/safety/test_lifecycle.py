"""safety 模块后台服务声明（safety/lifecycle.py）的接线回归。

只验证向宿主声明的内容：定时任务登记且不重复（SchedulerRegistry 遇重名直接抛错，
服务会启动即崩），不让任务在测试里真的跑起来。
"""

from __future__ import annotations

from app.modules.safety import lifecycle
from app.platform.module_lifecycle import ModuleExtension, ModuleHost
from app.platform.scheduler import SchedulerRegistry, ScheduleStrategy

TASK_NAME = "safety.archive.auto_scan"


def test_register_declares_scan_task_exactly_once() -> None:
    host = ModuleHost(scheduler=SchedulerRegistry())

    lifecycle.SAFETY_EXTENSION.register(host)

    assert sorted(host.scheduler.tasks) == [TASK_NAME]
    task = host.scheduler.tasks[TASK_NAME]
    assert task.module == "safety"
    assert task.schedule.strategy is ScheduleStrategy.INTERVAL
    assert task.schedule.interval_seconds == 900


def test_extension_is_a_stateless_module_extension() -> None:
    assert isinstance(lifecycle.SAFETY_EXTENSION, ModuleExtension)
    assert lifecycle.SAFETY_EXTENSION.code == "safety"
