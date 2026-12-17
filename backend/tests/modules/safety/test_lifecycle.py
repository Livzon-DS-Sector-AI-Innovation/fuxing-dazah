"""safety 模块后台服务声明（safety/lifecycle.py）的接线回归。

只验证向宿主声明的内容：定时任务登记且不重复（SchedulerRegistry 遇重名直接抛错，
服务会启动即崩），长循环声明了一条且就是长连接运行时，停止阶段会停长连接；
不让任务在测试里真的跑起来。
"""

from __future__ import annotations

import pytest

from app.modules.safety import lifecycle
from app.platform.module_lifecycle import LoopFactory, ModuleExtension, ModuleHost
from app.platform.scheduler import SchedulerRegistry, ScheduleStrategy

SCAN_TASK_NAME = "safety.archive.auto_scan"
DISPATCH_TASK_NAME = "safety.cards.dispatch"
FOLLOWUP_TASK_NAME = "safety.followup.scan"
MEDIA_PROCESS_TASK_NAME = "safety.learn.media.process"
FREEZE_ANCHOR_TASK_NAME = "safety.sign.freeze_anchor"
WS_LOOP_NAME = "safety.feishu.ws"


def register() -> ModuleHost:
    host = ModuleHost(scheduler=SchedulerRegistry())
    lifecycle.SAFETY_EXTENSION.register(host)
    return host


def test_register_declares_both_tasks_exactly_once() -> None:
    host = register()

    assert sorted(host.scheduler.tasks) == [
        SCAN_TASK_NAME,
        DISPATCH_TASK_NAME,
        FOLLOWUP_TASK_NAME,
        MEDIA_PROCESS_TASK_NAME,
        FREEZE_ANCHOR_TASK_NAME,
    ]


def test_scan_task_runs_every_fifteen_minutes() -> None:
    task = register().scheduler.tasks[SCAN_TASK_NAME]

    assert task.module == "safety"
    assert task.schedule.strategy is ScheduleStrategy.INTERVAL
    assert task.schedule.interval_seconds == 900


def test_dispatch_task_runs_every_two_minutes() -> None:
    task = register().scheduler.tasks[DISPATCH_TASK_NAME]

    assert task.module == "safety"
    assert task.schedule.strategy is ScheduleStrategy.INTERVAL
    assert task.schedule.interval_seconds == 120
    assert task.timeout_seconds == 300


def test_register_declares_one_long_running_loop_for_the_websocket() -> None:
    host = register()

    # 宿主没有公开长循环清单，只能看它的私有字段
    assert [name for name, _factory in host._loops] == [WS_LOOP_NAME]


async def test_declared_loop_is_the_websocket_runtime(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ran: list[int] = []

    async def _run_ws() -> None:
        ran.append(1)

    monkeypatch.setattr(lifecycle, "run_ws", _run_ws)
    factory: LoopFactory = dict(register()._loops)[WS_LOOP_NAME]

    await factory()

    assert ran == [1]


async def test_stop_stops_the_websocket_runtime(monkeypatch: pytest.MonkeyPatch) -> None:
    stopped: list[int] = []

    async def _stop_ws() -> None:
        stopped.append(1)

    monkeypatch.setattr(lifecycle, "stop_ws", _stop_ws)

    await lifecycle.SAFETY_EXTENSION.stop()

    assert stopped == [1]


def test_extension_is_a_stateless_module_extension() -> None:
    assert isinstance(lifecycle.SAFETY_EXTENSION, ModuleExtension)
    assert lifecycle.SAFETY_EXTENSION.code == "safety"
