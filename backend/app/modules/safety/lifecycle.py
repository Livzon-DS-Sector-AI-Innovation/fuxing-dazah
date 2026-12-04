"""安全模块后台服务声明：自动建档扫描定时任务。

main.py 只认 SAFETY_EXTENSION 实例，不再感知本模块内部细节。
"""

from __future__ import annotations

from app.modules.safety.scheduled import ARCHIVE_SCAN_TASK
from app.platform.module_lifecycle import ModuleExtension, ModuleHost


class SafetyExtension(ModuleExtension):
    """安全模块对进程生命周期的声明。"""

    code = "safety"

    def register(self, host: ModuleHost) -> None:
        host.scheduler.register_task(ARCHIVE_SCAN_TASK)


SAFETY_EXTENSION = SafetyExtension()
