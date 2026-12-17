"""安全模块后台服务声明：五个定时任务（建档扫描、卡片调度、跟进轮、媒体处理、每日锚定）和一条飞书长连接。

main.py 只认 SAFETY_EXTENSION 实例，不再感知本模块内部细节。
"""

from __future__ import annotations

from app.modules.safety.scheduled import (
    ARCHIVE_SCAN_TASK,
    CARD_DISPATCH_TASK,
    FOLLOWUP_SCAN_TASK,
    FREEZE_ANCHOR_TASK,
    MEDIA_PROCESS_TASK,
)
from app.modules.safety.service.learn_media_process import media_processor
from app.modules.safety.service.ws_runtime import run_ws, stop_ws
from app.platform.module_lifecycle import ModuleExtension, ModuleHost

#: 后台长循环（飞书长连接）的名字，宿主按它给任务命名
WS_LOOP_NAME = "safety.feishu.ws"


class SafetyExtension(ModuleExtension):
    """安全模块对进程生命周期的声明。"""

    code = "safety"

    def register(self, host: ModuleHost) -> None:
        host.scheduler.register_task(ARCHIVE_SCAN_TASK)
        host.scheduler.register_task(CARD_DISPATCH_TASK)
        host.scheduler.register_task(FOLLOWUP_SCAN_TASK)
        host.scheduler.register_task(MEDIA_PROCESS_TASK)
        host.scheduler.register_task(FREEZE_ANCHOR_TASK)
        # 没配飞书应用凭证时这个循环直接返回，不建连接
        host.add_background_loop(WS_LOOP_NAME, run_ws)

    async def stop(self) -> None:
        await stop_ws()
        # 取消在跑的转码后台任务并释放租约（回到待处理，下一轮重新认领）
        await media_processor.stop()


SAFETY_EXTENSION = SafetyExtension()
