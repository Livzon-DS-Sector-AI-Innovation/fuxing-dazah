"""签字状态定时刷新：每小时把全部待签署的记录向签字服务刷新一轮。

签字服务没有回调，此前状态只在有人打开列表时才刷新：没人打开的话，员工签了本库
也一直停在待签署，签名图要等服务清理记录后就取不回来。这里兜住——签名证据最多
晚一个小时落库。调度器的 last_run 不跨重启，启动时会先跑一轮；刷新幂等，无害。
"""

import logging

from app.core.database import async_session_factory
from app.platform.scheduler import ScheduleConfig, ScheduleStrategy, TaskDefinition
from app.platform.signature import service

logger = logging.getLogger(__name__)

CRON_EXPRESSION = "0 * * * *"


async def run_refresh_pending() -> None:
    """刷新一轮并提交；签字服务不可达时各条降级为本地快照，下一小时再试。"""
    async with async_session_factory() as db:
        changed = await service.refresh_open_records(db)
        await db.commit()
        if changed:
            logger.info("签署状态定时刷新：%d 条待签署记录有了新状态", changed)


REFRESH_PENDING_TASK = TaskDefinition(
    name="platform.signature.refresh_pending",
    schedule=ScheduleConfig(strategy=ScheduleStrategy.CRON, expression=CRON_EXPRESSION),
    coro=run_refresh_pending,
    timeout_seconds=120,
    module="signature",
)
