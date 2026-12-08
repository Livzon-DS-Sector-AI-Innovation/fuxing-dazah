"""自动建档扫描的编排：发现人事台账里尚无三级档案的新员工，逐人建档。

一轮扫描分两段：
1. 读取阶段——开一个会话读模块设置、HR 员工、身份账号、已有档案，算出要建档的人；
2. 写入阶段——逐人各开一个会话、各自提交事务，一个人失败不影响其他人；
   同工号只靠数据库的部分唯一索引兜底，并发下撞到就回滚并计「重复」。

进程内同一时刻只跑一轮：上一轮没结束时再次触发会抛 ScanAlreadyRunningError。
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import asdict, dataclass

from sqlalchemy.exc import IntegrityError

from app.core.database import async_session_factory
from app.modules.hr import public_api as hr
from app.modules.safety import repository
from app.modules.safety.feishu.bitable_client import BitableClient
from app.modules.safety.service.archive_builder import (
    ArchivePlan,
    create_archive,
    latest_content,
    plan_archive,
)
from app.modules.safety.service.config import SafetySettings, load_settings
from app.modules.safety.service.identity import IdentityResolver
from app.modules.safety.service.transit_sync import SessionFactory, sync_pending

logger = logging.getLogger(__name__)

#: 一轮最多建多少人的档案：首轮大批量时不长时间占用调度器与请求
MAX_BUILDS_PER_ROUND = 50


class ScanAlreadyRunningError(RuntimeError):
    """上一轮扫描尚未结束时又被触发。"""


@dataclass(slots=True)
class ScanStats:
    """一轮扫描的统计。"""

    enabled: bool
    skipped_reason: str = ""
    scanned: int = 0
    built: int = 0
    failed: int = 0
    duplicates: int = 0
    transit_synced: int = 0
    transit_failed: int = 0

    def as_dict(self) -> dict[str, object]:
        return dict(asdict(self))


class ArchiveScanner:
    """建档扫描器：实例内一把锁保证同一时刻只跑一轮。"""

    def __init__(
        self, session_factory: SessionFactory, *, bitable: BitableClient | None = None
    ) -> None:
        self._session_factory = session_factory
        self._bitable = bitable  # 缺省按 Settings 凭证取共享客户端
        self._lock = asyncio.Lock()

    @property
    def running(self) -> bool:
        return self._lock.locked()

    async def run(self) -> ScanStats:
        """跑一轮扫描；上一轮未结束时抛 ScanAlreadyRunningError。"""
        if self._lock.locked():
            raise ScanAlreadyRunningError("扫描进行中")
        async with self._lock:
            return await self._run_once()

    async def _run_once(self) -> ScanStats:
        async with self._session_factory() as db:
            settings = await load_settings(db)

        reason = settings.not_ready_reason
        if reason is not None:
            return ScanStats(enabled=False, skipped_reason=reason)
        return await self._scan_enabled(settings)

    async def _scan_enabled(self, settings: SafetySettings) -> ScanStats:
        stats = ScanStats(enabled=True)
        plans = await self._collect_plans(settings, stats)

        for plan in plans:
            try:
                async with self._session_factory() as db:
                    try:
                        await create_archive(db, plan)
                        await db.commit()
                    except Exception:
                        await db.rollback()
                        raise
            except IntegrityError:
                # 并发下同工号已被另一事务建档：部分唯一索引兜底，这里只计数
                stats.duplicates += 1
                logger.info("safety 建档跳过（档案已存在）：%s", plan.employee_number)
            except Exception:
                stats.failed += 1
                logger.exception("safety 建档失败：%s", plan.employee_number)
            else:
                stats.built += 1

        # 建档入库并提交之后再写中转表：没建新人也跑，顺便重试以前没同步成功的
        transit = await sync_pending(self._session_factory, client=self._bitable)
        stats.transit_synced = transit.synced
        stats.transit_failed = transit.failed
        return stats

    async def _collect_plans(
        self, settings: SafetySettings, stats: ScanStats
    ) -> list[ArchivePlan]:
        """读取阶段：算出这一轮要建档的人，每人一份档案计划。"""
        if settings.enabled_date is None:  # 调用前已由 not_ready_reason 保证非空
            return []
        async with self._session_factory() as db:
            in_scope = await hr.list_employees(
                db,
                statuses=hr.ACTIVE_STATUSES,
                hire_date_from=settings.enabled_date,
                departments=settings.gray_departments,
            )
            already = await repository.existing_employee_numbers(
                db, [employee.employee_number for employee in in_scope]
            )
            stats.scanned = len(in_scope)  # 范围内人数（含已有档案的）
            waiting = [
                employee
                for employee in in_scope
                if employee.employee_number not in already
            ]
            todo = waiting[:MAX_BUILDS_PER_ROUND]
            if not todo:
                return []

            # 全员里在岗的：算候选、按姓名找培训师／经理（离职的同名者不参与）
            employees = await hr.list_employees(db, statuses=hr.ACTIVE_STATUSES)
            identity_rows = await repository.load_identity_rows(db)
            officers = await repository.load_dept_officer_map(db)
            hr_departments = {item.name: item for item in await hr.list_departments(db)}
            profiles = await hr.get_training_profiles(
                db, [employee.employee_number for employee in todo]
            )
            content = latest_content(await repository.load_all_content_items(db))
            resolver = IdentityResolver(identity_rows)

            return [
                plan_archive(
                    employee,
                    profile=profiles.get(employee.employee_number),
                    hr_department=hr_departments.get(employee.department),
                    safety_officer_name=(
                        officers[employee.department].safety_officer_name
                        if employee.department in officers
                        else None
                    ),
                    company_trainer_name=settings.company_trainer_name or None,
                    default_officer_name=settings.default_dept_officer_name or None,
                    employees=employees,
                    resolver=resolver,
                    content=content,
                )
                for employee in todo
            ]


#: 进程内共用的扫描器：定时任务与手动触发接口都调它
scanner = ArchiveScanner(async_session_factory)
