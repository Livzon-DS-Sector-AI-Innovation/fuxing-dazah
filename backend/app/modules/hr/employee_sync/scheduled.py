"""员工档案同步定时任务：每天 16:00 全量对账一次（手动同步可随时触发）。

员工档案源表、定编数表、离职人员管理表在同一轮里一起对账。任务无条件注册，
运行时读 DB 配置：未启用时跳过对账，无需 env 开关。

调度器的 last_run 不跨重启：启动晚于 16:00 会立即触发一次，
由 _synced_today 守卫按 last_sync_at 去重——今天 16:00 之后已同步过
（含手动）就跳过，服务停机错过 16:00 则下次启动补跑一轮，始终每天至多
一轮。对账本身幂等（按 feishu_record_id upsert），且带同步锁防并发，
重复触发无害。

对账之后顺带把离职证明签署情况的变化抄到台账行：签没签平时由签字服务回调落库，
这一步只读本库的签字记录、不向签字服务查询，主要补上到期（过期没有回调）；手动
「立即同步」也会跑。飞书同步没启用时对账跳过，但这一步照常跑——补开证明不依赖飞书配置。
"""

import logging
from datetime import datetime, time

from app.core.database import async_session_factory
from app.modules.hr.employee_sync.config import EmployeeSyncConfig, load_config
from app.modules.hr.employee_sync.service import EmployeeSyncService
from app.modules.hr.offboarding import receipt
from app.platform.scheduler import ScheduleConfig, ScheduleStrategy, TaskDefinition

logger = logging.getLogger(__name__)

SYNC_TIME_OF_DAY = "16:00"


def _synced_today(cfg: EmployeeSyncConfig, now: datetime) -> bool:
    """今天 16:00 之后已同步过（含手动同步）→ 本轮跳过。

    上午的手动同步不算数：16:00 这一轮照常跑，保证每天对一次下班前最新的源表。
    """
    if not cfg.last_sync_at:
        return False
    try:
        last = datetime.fromisoformat(cfg.last_sync_at)
    except ValueError:
        return False
    window_start = datetime.combine(now.date(), time.fromisoformat(SYNC_TIME_OF_DAY))
    return last >= window_start


async def run_employee_sync() -> None:
    """全量对账（源表 → 本地 → 脱敏名单），随后把离职证明签署情况的变化回写到台账行。同步进行中时静默跳过对账。"""
    async with async_session_factory() as db:
        cfg = await load_config(db)
        if _synced_today(cfg, datetime.now()):
            return
        if cfg.is_ready:
            service = EmployeeSyncService(db)
            try:
                stats = await service.reconcile(cfg)
                if any(stats.get(k) for k in ("created", "updated", "deleted", "errors")):
                    logger.info("员工档案对账完成: %s", stats)
                await db.commit()
            except Exception:
                await db.rollback()
                logger.exception("员工档案对账失败")
        # 放在对账提交之后：这里的回写最后会提交，会把同一会话里还没提交的对账结果一并提交
        await receipt.refresh_open_records_best_effort(db)


EMPLOYEE_SYNC_TASK = TaskDefinition(
    name="hr.employee_sync.reconcile",
    schedule=ScheduleConfig(strategy=ScheduleStrategy.FIXED_TIME, time_of_day=SYNC_TIME_OF_DAY),
    coro=run_employee_sync,
    timeout_seconds=900,
    module="hr",
)
