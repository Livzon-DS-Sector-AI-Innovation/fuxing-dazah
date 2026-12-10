"""每日跟进轮（M5，10 卡）：催办与停滞置上、推送开关抑制、灰度过滤、恢复、手动触发接口。"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.time import APP_TZ
from app.modules.safety import repository
from app.modules.safety.constants import (
    CARD_TASK,
    DELIVERY_SENT,
    STATUS_STALLED,
    STATUS_UNREACHED,
)
from app.modules.safety.models import ArchiveChangeLog
from app.modules.safety.service import followup, progress
from app.modules.safety.service.transit_sync import SessionFactory
from tests.modules.safety.conftest import unique_tag

NOW = datetime(2026, 12, 20, 12, 0, tzinfo=APP_TZ)


def _clock() -> datetime:
    return NOW


async def _stuck_scene(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
    *,
    tag: str,
    push: str = "true",
) -> Any:
    """灰度部门里的一份「任务卡 3 天没约课」档案（部门＝夹具按 tag 生成的那间）。"""
    await repository.upsert_raw_settings(
        db_session,
        {
            "archive.gray_departments": f'["M1TEST-fu-{tag}-部门"]',
            "push.enabled": push,
        },
    )
    archive = await archive_factory(
        tag=f"fu-{tag}",
        suffix="01",
        extra={"company_trainer_name": "许垚鹏", "company_trainer_feishu_user_id": "u_trainer"},
    )
    async with shared_session_factory() as db:
        row = next(
            r
            for r in await repository.list_level_progress(db, archive.id)
            if r.level_code == "company"
        )
        row.level_status = "待约课"
        card = await repository.add_card_delivery(
            db,
            archive_id=archive.id,
            card_type=CARD_TASK,
            audience="company_trainer",
            dedupe_key=f"task:{archive.id}:company",
            level_code="company",
            payload={},
        )
        card.status = DELIVERY_SENT
        card.sent_at = NOW - timedelta(days=3)
        await db.commit()
    return archive


async def test_round_reminds_and_marks_stalled(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
) -> None:
    archive = await _stuck_scene(db_session, shared_session_factory, archive_factory, tag="round1")

    stats = await followup.run_followup_round(shared_session_factory, clock=_clock)

    assert stats.reminders_sent == 1
    assert stats.stalled_marked == 1
    async with shared_session_factory() as db:
        stored = await repository.get_archive(db, archive.id)
        logs = (
            (await db.execute(ArchiveChangeLog.__table__.select())).mappings().all()
        )
    assert stored is not None and stored.overall_status == STATUS_STALLED
    assert any(log["field_name"] == "overall_status" and log["new_value"] == "停滞" for log in logs)

    # 再跑一轮：重复间隔没到（默认 7 天），不再催；停滞已在，不重复置
    again = await followup.run_followup_round(shared_session_factory, clock=_clock)
    assert again.reminders_sent == 0
    assert again.stalled_marked == 0


async def test_unreached_status_stays_and_is_not_marked_stalled(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
) -> None:
    """触达失败优先于停滞（用户故事 27，M5 整改 #7）：有停滞情形照常催办，
    但总状态不翻成「停滞」、不留状态变更痕——不然每天来回翻、各留一条痕。"""
    archive = await _stuck_scene(
        db_session, shared_session_factory, archive_factory, tag="unreach"
    )
    async with shared_session_factory() as db:
        stored = await repository.get_archive(db, archive.id)
        assert stored is not None
        stored.overall_status = STATUS_UNREACHED
        await db.commit()

    stats = await followup.run_followup_round(shared_session_factory, clock=_clock)

    assert stats.reminders_sent == 1  # 催办照发
    assert stats.stalled_marked == 0
    async with shared_session_factory() as db:
        stored = await repository.get_archive(db, archive.id)
        logs = (
            (
                await db.execute(
                    select(ArchiveChangeLog).where(
                        ArchiveChangeLog.archive_id == archive.id,
                        ArchiveChangeLog.field_name == "overall_status",
                    )
                )
            )
            .scalars()
            .all()
        )
    assert stored is not None and stored.overall_status == STATUS_UNREACHED
    assert logs == []


async def test_round_without_push_still_marks_stalled(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
) -> None:
    archive = await _stuck_scene(
        db_session, shared_session_factory, archive_factory, tag="round2", push=""
    )

    stats = await followup.run_followup_round(shared_session_factory, clock=_clock)

    assert stats.reminders_suppressed == 1 and stats.reminders_sent == 0
    async with shared_session_factory() as db:
        stored = await repository.get_archive(db, archive.id)
        deliveries = await repository.list_card_deliveries(db, archive.id)
    assert stored is not None and stored.overall_status == STATUS_STALLED  # 停滞照常刷新
    assert len(deliveries) == 1  # 没有新卡


async def test_stalled_recovers_on_progress_then_gets_remarked(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
) -> None:
    archive = await _stuck_scene(db_session, shared_session_factory, archive_factory, tag="round3")
    await followup.run_followup_round(shared_session_factory, clock=_clock)

    # 培训师约了课（有进展）：既有刷新把「停滞」带回主线
    async with shared_session_factory() as db:
        stored = await repository.get_archive(db, archive.id)
        assert stored is not None
        levels = await repository.list_level_progress(db, archive.id)
        row = next(r for r in levels if r.level_code == "company")
        row.level_status = "培训中"
        row.training_start_date = NOW.date()
        row.training_end_date = NOW.date()
        recovered = await progress.refresh_overall_status(
            db, stored, levels, at=NOW, reason="任务卡约课"
        )
        await db.commit()
    assert recovered is True
    async with shared_session_factory() as db:
        stored = await repository.get_archive(db, archive.id)
    assert stored is not None and stored.overall_status == "引导中"

    # 下轮还卡着（催确认完成还不到阈值，但约课情形已消失——不再置停滞）
    stats = await followup.run_followup_round(shared_session_factory, clock=_clock)
    async with shared_session_factory() as db:
        stored = await repository.get_archive(db, archive.id)
    assert stored is not None and stored.overall_status == "引导中"
    assert stats.cases_found == 0


async def test_round_only_scans_gray_departments(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
) -> None:
    tag = unique_tag()[:6]
    await _stuck_scene(db_session, shared_session_factory, archive_factory, tag=f"g-{tag}")
    # 非灰度部门的同款档案（部门跟着它自己的 tag 走，不在名单里）
    outside = await archive_factory(tag=f"fu-out-{tag}", suffix="01")
    async with shared_session_factory() as db:
        row = next(
            r
            for r in await repository.list_level_progress(db, outside.id)
            if r.level_code == "company"
        )
        row.level_status = "待约课"
        await db.commit()

    stats = await followup.run_followup_round(shared_session_factory, clock=_clock)

    async with shared_session_factory() as db:
        stored = await repository.get_archive(db, outside.id)
    assert stored is not None and stored.overall_status == "待启动"  # 不在名单的不动
    assert stats.archives_scanned >= 1


async def test_round_handles_global_score_fetch_error(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
) -> None:
    from tests.modules.safety.test_repair_and_corrections import person

    tag = unique_tag()[:6]
    await repository.upsert_raw_settings(
        db_session,
        {
            "archive.gray_departments": f'["M1TEST-fu-{tag}-部门"]',
            "exam.last_score_fetch_error_at": (NOW - timedelta(hours=2)).isoformat(),
            "push.enabled": "true",  # 全局提醒也受推送开关约束：开着才会发
        },
    )
    await person(db_session, "M5TEST-安环", "u_office", number=f"M5NO-{tag}")
    await repository.upsert_raw_settings(
        db_session, {"correction.recipient_employee_no": f"M5NO-{tag}"}
    )
    archive = await archive_factory(tag=f"fu-{tag}", suffix="01")
    async with shared_session_factory() as db:
        db.add(
            await _pending_session(archive.id)
        )
        await db.commit()

    stats = await followup.run_followup_round(shared_session_factory, clock=_clock)
    assert stats.global_reminders == 1


async def _pending_session(archive_id: Any) -> Any:
    from app.modules.safety.models import ExamSession

    return ExamSession(
        archive_id=archive_id,
        level_code="company",
        session_no=1,
        token=f"tok-{archive_id}",
        pass_score=80,
        pass_score_version="2026-12-03",
        status="待作答",
        invited_at=NOW - timedelta(days=1),
    )


async def test_manual_trigger_endpoint(
    db_client: Any,
    db_session: AsyncSession,
) -> None:
    await repository.upsert_raw_settings(db_session, {"archive.gray_departments": ""})
    res = await db_client.post("/api/v1/safety/followup/run")
    assert res.status_code == 200, res.text
    body = res.json()["data"]
    assert body["skipped_reason"]  # 没配灰度名单：整轮跳过


async def test_manual_trigger_endpoint_requires_permission(
    db_client: Any,
    no_safety_permissions: Any,
) -> None:
    """没有 archive:manage 权限手动触发跟进返回 403（M5 顺手修 8）。"""
    res = await db_client.post("/api/v1/safety/followup/run")
    assert res.status_code == 403


async def test_scheduled_followup_gates(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    monkeypatch: Any,
) -> None:
    """到点判断与当天已跑判断：没到点、跑过都不跑；到点才跑并写已跑标记。"""
    from app.modules.safety import scheduled

    calls: list[str] = []

    async def fake_round(session_factory: Any, *, clock: Any) -> followup.FollowupRoundStats:
        calls.append("ran")
        return followup.FollowupRoundStats()

    monkeypatch.setattr(followup, "run_followup_round", fake_round)

    # 没到点（默认 09:00，时钟拨到 08:00）
    await scheduled.run_scheduled_followup(
        sessions=shared_session_factory, clock=lambda: NOW.replace(hour=8)
    )
    assert calls == []

    # 到点了但今天已跑过
    await repository.upsert_raw_settings(
        db_session, {"followup.last_run_date": NOW.date().isoformat()}
    )
    await scheduled.run_scheduled_followup(sessions=shared_session_factory, clock=lambda: NOW)
    assert calls == []

    # 换一天：到点就跑
    await scheduled.run_scheduled_followup(
        sessions=shared_session_factory, clock=lambda: NOW + timedelta(days=1)
    )
    assert calls == ["ran"]
