"""L3-06：线上必修课催办——到期/未到期、开关开/关的排序、发给员工本人。"""

from __future__ import annotations

import dataclasses
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.safety.constants import AUDIENCE_EMPLOYEE
from app.modules.safety.models import TrainingArchive, TrainingLevelProgress
from app.modules.safety.service import followup
from app.modules.safety.service.config import load_settings
from app.modules.safety.service.followup_detect import (
    SITUATION_COMPLETE_NOT_CONFIRMED,
    SITUATION_LEARN_REQUIRED_PENDING,
    PendingLearnTask,
    first_stuck_case,
)
from tests.modules.safety.conftest import (
    ArchiveFactory,
    SessionFactory,
    add_hr_employee,
    add_identity_user,
)
from tests.modules.safety.test_card_sender import make_archive
from tests.modules.safety.test_learn_sessions import _course_with_lessons

NOW = datetime(2026, 12, 20, 10, 0, 0, tzinfo=UTC)


def _pending(*, created_days_ago: int, title: str = "《消防设施》") -> dict[str, list[PendingLearnTask]]:
    return {
        "company": [
            PendingLearnTask(
                course_title=title,
                created_at=NOW - timedelta(days=created_days_ago),
            )
        ]
    }


async def _training_archive(db_session: AsyncSession, archive_factory: ArchiveFactory) -> TrainingArchive:
    """公司级「培训中」＋已送出的任务卡与上课通知卡（催完成情形的前置）。"""
    archive = await make_archive(archive_factory)
    for row in (
        await db_session.execute(
            select(TrainingLevelProgress).where(
                TrainingLevelProgress.archive_id == archive.id,
                TrainingLevelProgress.is_deleted.is_(False),
            )
        )
    ).scalars():
        if row.level_code == "company":
            row.level_status = "培训中"
            row.scheduled_dates = [(NOW - timedelta(days=7)).date().isoformat()]  # 最后培训日早于阈值，催完成也到期
            row.trainer_confirmed_at = NOW - timedelta(days=3)
    await db_session.flush()
    return archive


async def test_learn_case_due_before_complete_when_gate_on(
    db_session: AsyncSession, archive_factory: ArchiveFactory
) -> None:
    """门槛开着：线上必修课到期排在「等培训师确认完成」之前（它挡住了那一步）。"""
    archive = await _training_archive(db_session, archive_factory)
    levels = list(
        (
            await db_session.execute(
                select(TrainingLevelProgress).where(
                    TrainingLevelProgress.archive_id == archive.id
                )
            )
        ).scalars()
    )
    settings = await load_settings(db_session)
    assert settings.learn_gate_required is True

    case = first_stuck_case(
        archive, levels, [], [], [], settings, NOW,
        learn_pending=_pending(created_days_ago=settings.followup_learn_days),
    )
    assert case is not None
    assert case.situation == SITUATION_LEARN_REQUIRED_PENDING
    assert case.level_code == "company"
    assert case.audience == AUDIENCE_EMPLOYEE
    assert "《消防设施》" in case.action


async def test_learn_case_after_complete_when_gate_off(
    db_session: AsyncSession, archive_factory: ArchiveFactory
) -> None:
    """门槛关着：两个情形都到期时先催「培训完成」，线上课排在它后面。"""
    archive = await _training_archive(db_session, archive_factory)
    levels = list(
        (
            await db_session.execute(
                select(TrainingLevelProgress).where(
                    TrainingLevelProgress.archive_id == archive.id
                )
            )
        ).scalars()
    )
    settings = dataclasses.replace(await load_settings(db_session), learn_gate_required=False)

    # 两张卡都已送出 5 天 → 催完成到期；线上课也到期
    from app.modules.safety.constants import CARD_NOTICE, CARD_TASK, DELIVERY_SENT
    from app.modules.safety.models import CardDelivery

    for card_type, key in ((CARD_TASK, "t1"), (CARD_NOTICE, "n1")):
        db_session.add(
            CardDelivery(
                archive_id=archive.id,
                card_type=card_type,
                audience="company_trainer" if card_type == CARD_TASK else "employee",
                dedupe_key=key,
                status=DELIVERY_SENT,
                sent_at=NOW - timedelta(days=5),
                level_code="company",
            )
        )
    await db_session.flush()

    deliveries = list(
        (
            await db_session.execute(
                select(CardDelivery).where(CardDelivery.archive_id == archive.id)
            )
        ).scalars()
    )
    case = first_stuck_case(
        archive, levels, deliveries,
        [], [], settings, NOW,
        learn_pending=_pending(created_days_ago=settings.followup_learn_days),
    )
    assert case is not None
    assert case.situation == SITUATION_COMPLETE_NOT_CONFIRMED


async def test_learn_case_not_due(db_session: AsyncSession, archive_factory: ArchiveFactory) -> None:
    """任务发出没满 followup.learn_days：不催。"""
    archive = await _training_archive(db_session, archive_factory)
    levels = list(
        (
            await db_session.execute(
                select(TrainingLevelProgress).where(
                    TrainingLevelProgress.archive_id == archive.id
                )
            )
        ).scalars()
    )
    settings = await load_settings(db_session)
    case = first_stuck_case(
        archive, levels, [], [], [], settings, NOW,
        learn_pending=_pending(created_days_ago=0),
    )
    assert case is None or case.situation != SITUATION_LEARN_REQUIRED_PENDING


async def test_remind_sends_notice_to_employee(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: ArchiveFactory,
) -> None:
    """催办走通知卡发给员工本人，带「我的学习」入口；不把学习任务卡当被重发的卡。"""
    from app.modules.safety.constants import CARD_CORRECTION
    from app.modules.safety.models import CardDelivery, FollowupLog
    from app.modules.safety.service.followup_detect import FollowupCase

    archive = await _training_archive(db_session, archive_factory)
    await add_hr_employee(
        db_session, department=archive.department, number=archive.employee_number,
        name=archive.name,
    )
    await add_identity_user(
        db_session, name=f"L3TEST-{archive.employee_number}",
        employee_no=archive.employee_number, department=archive.department,
    )
    await _course_with_lessons(db_session, video_count=1)
    await db_session.flush()

    case = FollowupCase(
        situation=SITUATION_LEARN_REQUIRED_PENDING,
        level_code="company",
        since=NOW - timedelta(days=3),
        who="员工（线上必修课没学完）",
        audience=AUDIENCE_EMPLOYEE,
        action="通知卡：请学完线上必修课（《消防设施》）",
    )
    settings = await load_settings(db_session)
    sent = await followup.remind_case(
        shared_session_factory, settings, archive, case, now_fn=lambda: NOW
    )
    await db_session.flush()
    assert sent == 1

    notices = (
        await db_session.execute(
            select(CardDelivery).where(
                CardDelivery.archive_id == archive.id,
                CardDelivery.card_type == CARD_CORRECTION,
            )
        )
    ).scalars().all()
    assert len(notices) == 1
    assert notices[0].audience == AUDIENCE_EMPLOYEE
    lines = (notices[0].payload or {}).get("lines") or []
    assert any("我的学习" in str(line) for line in lines)
    assert any("《消防设施》" in str(line) for line in lines)
    # 没有重发任何既有卡（学习任务卡不是被重发的对象）
    learn_resends = (
        await db_session.execute(
            select(CardDelivery).where(
                CardDelivery.archive_id == archive.id,
                CardDelivery.card_type == "learn_task",
            )
        )
    ).scalars().all()
    assert learn_resends == []
    logs = (
        await db_session.execute(
            select(FollowupLog).where(FollowupLog.archive_id == archive.id)
        )
    ).scalars().all()
    assert len(logs) == 1 and logs[0].situation == SITUATION_LEARN_REQUIRED_PENDING
