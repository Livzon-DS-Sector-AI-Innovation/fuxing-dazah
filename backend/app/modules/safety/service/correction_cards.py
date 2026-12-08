"""待补正卡：提醒安环科哪份档案卡在哪、该补什么。

四种触发：
- 培训师／安全员收不到卡（无法触达，或重试耗尽）——按「档案＋卡片类型＋受众」去重；
- 员工收不到卡——按档案去重；
- 部门由默认分管安全员代行——按部门去重，同一部门只提醒一次；
- 公司级培训师未配置——按最早受影响的那份档案去重，问题还在就不再重复提醒。

只往出口表排队，发送交给发送器。收件人取设置「待补正卡收件人」，没配则取公司级培训师。
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import asdict, dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.safety import repository
from app.modules.safety.constants import (
    AUDIENCE_EMPLOYEE,
    AUDIENCE_LABELS,
    AUDIENCE_NAME_FIELDS,
    AUDIENCE_SAFETY_OFFICE,
    CARD_CORRECTION,
    CARD_NAMES,
    DELIVERY_UNREACHABLE,
    PUSH_OFF_REASON,
    Issue,
)
from app.modules.safety.models import CardDelivery, TrainingArchive
from app.modules.safety.service.config import SafetySettings, load_settings
from app.modules.safety.service.outbox import QueuedCard, correction_key, enqueue_card
from app.modules.safety.service.person_resolution import AccountLookup
from app.modules.safety.service.progress import MANAGED_OVERALL_STATUSES
from app.modules.safety.service.transit_sync import SessionFactory

logger = logging.getLogger(__name__)

#: 一轮最多排多少张待补正卡
MAX_CORRECTIONS_PER_ROUND = 200
NO_GRAY_REASON = "未配置灰度部门名单"
RECIPIENT_UNRESOLVED_REASON = "待补正卡收件人未配置，或解析不到飞书账号"

#: 卡片上最多列几个员工姓名
MAX_NAMES_ON_CARD = 5


@dataclass(slots=True)
class CorrectionStats:
    """一轮待补正卡的统计。"""

    queued: int = 0  # 这一轮新排进出口表的张数（去重后）
    skipped_reason: str = ""

    def as_dict(self) -> dict[str, object]:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class CorrectionJob:
    """一张待补正卡：挂在哪份档案上、去重键、标题与几行说明。"""

    archive_id: uuid.UUID
    dedupe_key: str
    title: str
    lines: tuple[str, ...]


def _names(archives: list[TrainingArchive]) -> str:
    """卡片上的一串员工姓名：最多列几个，多出来的用「等 N 人」。"""
    shown = "、".join(archive.name for archive in archives[:MAX_NAMES_ON_CARD])
    return (
        shown
        if len(archives) <= MAX_NAMES_ON_CARD
        else f"{shown} 等 {len(archives)} 人"
    )


def _why(delivery: CardDelivery) -> str:
    """这张卡为什么没发出去：没有账号，还是重试耗尽。"""
    if delivery.status == DELIVERY_UNREACHABLE:
        return "没有可用的飞书账号"
    return f"多次发送失败（{delivery.error or '原因不明'}）"


async def _recipient(db: AsyncSession, settings: SafetySettings) -> str | None:
    """待补正卡发给谁：设置里的收件人，没配就取公司级培训师；都解析不到返回 None。"""
    lookup = AccountLookup(db)
    for name in (settings.correction_recipient_name, settings.company_trainer_name):
        recipient = await lookup.by_name(name, fallback_department=None)
        if recipient:
            return recipient
    return None


async def _delegated_jobs(
    db: AsyncSession, settings: SafetySettings, limit: int
) -> list[CorrectionJob]:
    """部门由默认分管安全员代行：按部门归并，同一部门只提醒一次。"""
    archives = await repository.list_archives_with_issues(
        db,
        departments=settings.gray_departments,
        codes=[Issue.DEPT_OFFICER_DELEGATED.value],
        statuses=MANAGED_OVERALL_STATUSES,
        limit=limit,
    )
    by_department: dict[str, list[TrainingArchive]] = {}
    for archive in archives:
        by_department.setdefault(archive.department, []).append(archive)
    jobs: list[CorrectionJob] = []
    for department, group in by_department.items():
        delegate = (
            settings.default_dept_officer_name
            or group[0].department_trainer_name
            or "默认分管安全员"
        )
        jobs.append(
            CorrectionJob(
                archive_id=group[0].id,
                dedupe_key=correction_key(f"dept:{department}"),
                title=f"请补配分管安全员：{department}",
                lines=(
                    f"「{department}」没有配置分管安全员，部门级培训目前由{delegate}代行。",
                    f"涉及的员工：{_names(group)}。",
                    "在「部门安全员配置」里补上后，还没开始的部门级培训会自动换成配置的人。",
                ),
            )
        )
    return jobs


async def _unset_company_trainer_jobs(
    db: AsyncSession, settings: SafetySettings, limit: int
) -> list[CorrectionJob]:
    """公司级培训师未配置：一张卡说清有多少份档案在等，按最早受影响的那份档案去重。"""
    archives = await repository.list_archives_with_issues(
        db,
        departments=settings.gray_departments,
        codes=[Issue.COMPANY_TRAINER_UNSET.value],
        statuses=MANAGED_OVERALL_STATUSES,
        limit=limit,
    )
    if not archives:
        return []
    return [
        CorrectionJob(
            archive_id=archives[0].id,
            dedupe_key=correction_key(f"company-trainer:{archives[0].id}"),
            title="未配置公司级培训师",
            lines=(
                f"这些员工的档案在等公司级培训，任务卡发不出去：{_names(archives)}。",
                "在模块设置里填上「公司级培训师姓名」后，任务卡还没发出的档案会自动补上。",
            ),
        )
    ]


async def _unreached_jobs(
    db: AsyncSession, settings: SafetySettings, limit: int
) -> list[CorrectionJob]:
    """收不到卡的档案：培训师一侧按「档案＋卡片类型＋受众」一张，员工按档案一张。"""
    rows = await repository.list_unreached_cards(
        db,
        departments=settings.gray_departments,
        statuses=MANAGED_OVERALL_STATUSES,
        limit=limit,
    )
    jobs: list[CorrectionJob] = []
    for delivery, archive in rows:
        card_name = CARD_NAMES.get(delivery.card_type, delivery.card_type)
        if delivery.audience == AUDIENCE_EMPLOYEE:
            jobs.append(
                CorrectionJob(
                    archive_id=archive.id,
                    dedupe_key=correction_key(f"{archive.id}:employee"),
                    title=f"员工收不到卡：{archive.name}",
                    lines=(
                        f"{archive.name}（{archive.archive_no}，{archive.department}）{_why(delivery)}，"
                        f"{card_name}发不出去。",
                        "给员工补上飞书账号后，卡会自动补发。",
                    ),
                )
            )
            continue
        label = AUDIENCE_LABELS[delivery.audience]
        trainer = getattr(archive, AUDIENCE_NAME_FIELDS[delivery.audience]) or "（还没定人）"
        jobs.append(
            CorrectionJob(
                archive_id=archive.id,
                dedupe_key=correction_key(
                    f"{archive.id}:{delivery.card_type}:{delivery.audience}"
                ),
                title=f"培训师收不到卡：{archive.name}",
                lines=(
                    f"{label} {trainer} {_why(delivery)}，{card_name}发不出去。",
                    f"档案：{archive.name}（{archive.archive_no}），{archive.department}。",
                    "处理之后卡会自动补发。",
                ),
            )
        )
    return jobs


async def queue_correction_cards(
    session_factory: SessionFactory, *, limit: int = MAX_CORRECTIONS_PER_ROUND
) -> CorrectionStats:
    """把该提醒的待补正卡排进出口表（去重后的新卡）。推送开关关着、没配灰度部门、
    或收件人解析不到时整轮跳过。"""
    async with session_factory() as db:
        settings = await load_settings(db)
        if not settings.gray_departments:
            return CorrectionStats(skipped_reason=NO_GRAY_REASON)
        if not settings.push_enabled:
            return CorrectionStats(skipped_reason=PUSH_OFF_REASON)
        recipient = await _recipient(db, settings)
        if not recipient:
            return CorrectionStats(skipped_reason=RECIPIENT_UNRESOLVED_REASON)
        delegated = await _delegated_jobs(db, settings, limit)
        unset_company_trainer = await _unset_company_trainer_jobs(db, settings, limit)
        unreached = await _unreached_jobs(db, settings, limit)
        jobs = [*delegated, *unset_company_trainer, *unreached]

    stats = CorrectionStats()
    if not jobs:
        return stats
    async with session_factory() as db:
        for job in jobs:
            card = await _enqueue(db, job, recipient)
            stats.queued += card.created
        await db.commit()
    return stats


async def _enqueue(db: AsyncSession, job: CorrectionJob, recipient: str) -> QueuedCard:
    return await enqueue_card(
        db,
        archive_id=job.archive_id,
        card_type=CARD_CORRECTION,
        audience=AUDIENCE_SAFETY_OFFICE,
        dedupe_key=job.dedupe_key,
        payload={"recipient": recipient, "title": job.title, "lines": list(job.lines)},
    )
