"""催办发送器（M5，09 卡）：重发带「已等待」行、通知卡、留痕与同轮幂等、间隔判断。"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.time import APP_TZ
from app.modules.safety import repository
from app.modules.safety.constants import (
    CARD_CORRECTION,
    CARD_EXAM_INVITE,
    CARD_SIGN,
    CARD_TASK,
    DELIVERY_SENT,
    SIGN_PENDING_SIGN,
)
from app.modules.safety.models import FollowupLog, SignRecord, TrainingArchive
from app.modules.safety.service import followup
from app.modules.safety.service.config import SafetySettings, load_settings
from app.modules.safety.service.followup_detect import (
    SITUATION_EXAM_NOT_TAKEN,
    SITUATION_NO_EXAM,
    SITUATION_SCORE_FETCH_ERROR,
    SITUATION_SIGN_PENDING,
    SITUATION_TASK_NOT_SCHEDULED,
    SITUATION_UNREACHED,
    FollowupCase,
)
from app.modules.safety.service.transit_sync import SessionFactory
from tests.modules.safety.conftest import unique_tag

ARCHIVE_ID = UUID(int=0x5E9)
NOW = datetime(2026, 12, 20, 12, 0, tzinfo=APP_TZ)
SETTINGS = SafetySettings()


def _clock() -> datetime:
    return NOW


def _case(situation: str, *, level_code: str | None = "company", since: datetime | None = None) -> FollowupCase:
    return FollowupCase(
        situation=situation,
        level_code=level_code,
        since=since or NOW - timedelta(days=3),
        who="测试",
        audience="employee",
        action="重发任务卡（催约课）",
    )


async def _add_delivery(
    db_session: AsyncSession,
    archive: TrainingArchive,
    *,
    card_type: str,
    audience: str,
    dedupe_key: str,
    level_code: str | None = None,
    payload: dict[str, Any] | None = None,
    sent_at: datetime | None = None,
) -> Any:
    row = await repository.add_card_delivery(
        db_session,
        archive_id=archive.id,
        card_type=card_type,
        audience=audience,
        dedupe_key=dedupe_key,
        level_code=level_code,
        payload=payload,
    )
    if sent_at is not None:
        row.status = DELIVERY_SENT
        row.sent_at = sent_at
        row.recipient_feishu_user_id = "u_original"
    await db_session.flush()
    return row


async def test_task_reminder_recopies_card_and_logs(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
) -> None:
    archive = await archive_factory(tag=f"fu-{unique_tag()[:6]}", suffix="01")
    async with shared_session_factory() as db:
        await _add_delivery(
            db,
            archive,
            card_type=CARD_TASK,
            audience="company_trainer",
            dedupe_key=f"task:{archive.id}:company",
            level_code="company",
            payload={"custom": "value"},
            sent_at=NOW - timedelta(days=3),
        )
        await db.commit()

    case = _case(SITUATION_TASK_NOT_SCHEDULED)
    queued = await followup.remind_case(shared_session_factory, SETTINGS, archive, case, now_fn=_clock)
    assert queued == 1

    async with shared_session_factory() as db:
        deliveries = await repository.list_card_deliveries(db, archive.id)
        logs = (
            (await db.execute(FollowupLog.__table__.select()))
            .mappings()
            .all()
        )
    reminders = [card for card in deliveries if ":remind:" in (card.dedupe_key or "")]
    assert len(reminders) == 1
    reminder = reminders[0]
    assert reminder.dedupe_key.endswith(":remind:1")
    assert reminder.card_type == CARD_TASK and reminder.level_code == "company"
    assert reminder.audience == "company_trainer"
    assert (reminder.payload or {}).get("notice") == "已等待 3 天"
    assert (reminder.payload or {}).get("custom") == "value"  # 原参数复制
    assert len(logs) == 1
    assert logs[0]["situation"] == SITUATION_TASK_NOT_SCHEDULED
    assert logs[0]["occurrence"] == 1

    # 同轮重跑：撞键跳过、不写留痕
    again = await followup.remind_case(shared_session_factory, SETTINGS, archive, case, now_fn=_clock)
    assert again == 0
    async with shared_session_factory() as db:
        logs = (await db.execute(FollowupLog.__table__.select())).mappings().all()
    assert len(logs) == 1


async def test_exam_reminder_composes_last_line(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
) -> None:
    archive = await archive_factory(tag=f"fu-{unique_tag()[:6]}", suffix="01")
    async with shared_session_factory() as db:
        await _add_delivery(
            db,
            archive,
            card_type=CARD_EXAM_INVITE,
            audience="employee",
            dedupe_key=f"exam_invite:{archive.id}:company:1",
            level_code="company",
            payload={"token": "tok", "last_line": "上次 40 分，不合格，这次是补考。"},
            sent_at=NOW - timedelta(hours=50),
        )
        await db.commit()

    case = _case(SITUATION_EXAM_NOT_TAKEN, since=NOW - timedelta(hours=50))
    assert await followup.remind_case(shared_session_factory, SETTINGS, archive, case, now_fn=_clock) == 1
    async with shared_session_factory() as db:
        deliveries = await repository.list_card_deliveries(db, archive.id)
    reminder = next(card for card in deliveries if ":remind:" in (card.dedupe_key or ""))
    last_line = str((reminder.payload or {}).get("last_line"))
    # 满 48 小时换成天显示（任务卡 09，M5 整改顺手修 2）
    assert "上次 40 分" in last_line and "已等待 2 天" in last_line


async def test_sign_reminders_are_per_point(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
) -> None:
    archive = await archive_factory(tag=f"fu-{unique_tag()[:6]}", suffix="01")
    async with shared_session_factory() as db:
        for role, account in (("educatee", "u_emp"), ("educator", "u_trainer")):
            db.add(
                SignRecord(
                    archive_id=archive.id,
                    level_code="company",
                    sign_role=role,
                    signee_name="张三" if role == "educatee" else "许垚鹏",
                    signee_feishu_user_id=account,
                    status=SIGN_PENDING_SIGN,
                    granted_at=NOW - timedelta(days=2),
                )
            )
            await _add_delivery(
                db,
                archive,
                card_type=CARD_SIGN,
                audience="employee" if role == "educatee" else "company_trainer",
                dedupe_key=f"sign:{archive.id}:company:{role}",
                payload={"level_code": "company", "sign_role": role, "record_id": "rec"},
                sent_at=NOW - timedelta(hours=49),
            )
        # 第三个点还没排过卡：不催
        db.add(
            SignRecord(
                archive_id=archive.id,
                level_code="company",
                sign_role="manager",
                status=SIGN_PENDING_SIGN,
                granted_at=NOW - timedelta(days=2),
            )
        )
        await db.commit()

    case = _case(SITUATION_SIGN_PENDING, since=NOW - timedelta(hours=49))
    queued = await followup.remind_case(shared_session_factory, SETTINGS, archive, case, now_fn=_clock)
    assert queued == 2  # 两个点各一张；没排过卡的点跳过

    async with shared_session_factory() as db:
        deliveries = await repository.list_card_deliveries(db, archive.id)
        logs = (await db.execute(FollowupLog.__table__.select())).mappings().all()
    keys = {log["situation"] for log in logs}
    assert keys == {"sign_pending:company:educatee", "sign_pending:company:educator"}
    reminders = [card for card in deliveries if ":remind:" in (card.dedupe_key or "")]
    assert len(reminders) == 2
    for reminder in reminders:
        # 满 48 小时换成天显示（任务卡 09，M5 整改顺手修 2）
        assert (reminder.payload or {}).get("notice") == "已等待 2 天"


async def test_unreached_notice_goes_to_dept_trainer(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
) -> None:
    archive = await archive_factory(
        tag=f"fu-{unique_tag()[:6]}",
        suffix="01",
        extra={
            "department_trainer_name": "李安全",
            "department_trainer_feishu_user_id": "u_trainer",
        },
    )
    case = _case(SITUATION_UNREACHED, level_code=None, since=NOW - timedelta(days=2))
    queued = await followup.remind_case(shared_session_factory, SETTINGS, archive, case, now_fn=_clock)
    assert queued == 1
    async with shared_session_factory() as db:
        deliveries = await repository.list_card_deliveries(db, archive.id)
        logs = (await db.execute(FollowupLog.__table__.select())).mappings().all()
    notice = next(card for card in deliveries if card.card_type == CARD_CORRECTION)
    assert notice.audience == "dept_trainer"
    assert (notice.payload or {}).get("recipient") == "u_trainer"
    lines = "；".join(str(line) for line in (notice.payload or {}).get("lines") or [])
    assert "已等待 2 天" in lines
    assert logs[0]["recipient_user_id"] == "u_trainer"
    assert logs[0]["recipient_name"] == "李安全"


async def test_no_exam_notice_needs_office_recipient(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
) -> None:
    archive = await archive_factory(tag=f"fu-{unique_tag()[:6]}", suffix="01")
    case = _case(SITUATION_NO_EXAM, level_code="company", since=NOW - timedelta(days=4))

    # 收件人没配（或同名猜不了）：跳过、不写留痕
    assert await followup.remind_case(shared_session_factory, SETTINGS, archive, case, now_fn=_clock) == 0

    # 配上工号：通知卡给安环科
    from tests.modules.safety.test_repair_and_corrections import person

    await person(db_session, "M5TEST-安环", "u_office", number="M5NO-9")
    await repository.upsert_raw_settings(
        db_session, {"correction.recipient_employee_no": "M5NO-9"}
    )
    settings = await load_settings(db_session)
    queued = await followup.remind_case(shared_session_factory, settings, archive, case, now_fn=_clock)
    assert queued == 1
    async with shared_session_factory() as db:
        deliveries = await repository.list_card_deliveries(db, archive.id)
    notice = next(card for card in deliveries if card.card_type == CARD_CORRECTION)
    assert (notice.payload or {}).get("recipient") == "u_office"


async def test_score_fetch_error_is_a_global_case(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
) -> None:
    from app.modules.safety.models import ExamSession
    from tests.modules.safety.test_repair_and_corrections import person

    await person(db_session, "M5TEST-安环", "u_office", number="M5NO-9")
    await repository.upsert_raw_settings(
        db_session, {"correction.recipient_employee_no": "M5NO-9"}
    )
    # 一份还在等成绩的档案：全局提醒卡锚到它（出口表非空约束）
    archive = await archive_factory(tag=f"fu-{unique_tag()[:6]}", suffix="01")
    async with shared_session_factory() as db:
        db.add(
            ExamSession(
                archive_id=archive.id,
                level_code="company",
                session_no=1,
                token="tok-score-err",
                pass_score=80,
                pass_score_version="2026-12-03",
                status="待作答",
                invited_at=NOW - timedelta(days=2),
            )
        )
        await db.commit()
    settings = await load_settings(db_session)
    case = _case(SITUATION_SCORE_FETCH_ERROR, level_code=None, since=NOW - timedelta(hours=2))

    queued = await followup.remind_score_fetch_error(shared_session_factory, settings, case, now_fn=_clock)
    assert queued == 1
    again = await followup.remind_score_fetch_error(shared_session_factory, settings, case, now_fn=_clock)
    assert again == 0  # 同轮幂等

    async with shared_session_factory() as db:
        logs = (await db.execute(FollowupLog.__table__.select())).mappings().all()
    assert logs[0]["archive_id"] is None  # 全局情形不挂档案
    assert logs[0]["situation"] == SITUATION_SCORE_FETCH_ERROR


async def test_is_due_for_reminder_respects_repeat_days(
    db_session: AsyncSession,
) -> None:
    fresh = SafetySettings(followup_repeat_days=7)
    situation = "task_not_scheduled"

    assert await followup.is_due_for_reminder(
        db_session, archive_id=ARCHIVE_ID, situation=situation, now=NOW, settings=fresh
    )
    db_session.add(
        FollowupLog(
            archive_id=ARCHIVE_ID,
            situation=situation,
            occurrence=1,
            wait_text="已等待 3 天",
            action="重发任务卡",
            reminded_at=NOW - timedelta(days=1),
        )
    )
    await db_session.flush()

    assert not await followup.is_due_for_reminder(
        db_session, archive_id=ARCHIVE_ID, situation=situation, now=NOW, settings=fresh
    )
    assert not await followup.is_due_for_reminder(
        db_session,
        archive_id=ARCHIVE_ID,
        situation=situation,
        now=NOW,
        settings=SafetySettings(followup_repeat_days=0),
    )
    assert await followup.is_due_for_reminder(
        db_session,
        archive_id=ARCHIVE_ID,
        situation=situation,
        now=NOW + timedelta(days=8),
        settings=fresh,
    )
