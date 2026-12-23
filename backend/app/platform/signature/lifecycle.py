"""平台级在线签字对进程生命周期的声明：每小时刷新待签署记录的定时任务。

main.py 只认本扩展实例；任务定义见 scheduled.py。
"""

from __future__ import annotations

from app.platform.module_lifecycle import ModuleExtension, ModuleHost


class SignaturePlatformExtension(ModuleExtension):
    """平台签字设施：没有长连接，只有定时任务。"""

    code = "signature"

    def register(self, host: ModuleHost) -> None:
        from app.platform.signature.scheduled import REFRESH_PENDING_TASK

        host.scheduler.register_task(REFRESH_PENDING_TASK)


SIGNATURE_PLATFORM_EXTENSION = SignaturePlatformExtension()
