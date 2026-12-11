"""更正接口扩到级次字段（任务卡 08）：培训日期与实际学时的更正、校验、留痕；
培训师变更后给新人补发任务卡，旧卡再被点击按过期处理。

经 HTTP 接口测；真实库＋回滚事务。
"""

from __future__ import annotations

import uuid
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from httpx import AsyncClient, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.time import now
from app.main import app
from app.modules.safety import repository
from app.modules.safety.constants import (
    ACTION_CONFIRM_SCHEDULE,
    AUDIENCE_COMPANY_TRAINER,
    AUDIENCE_DEPT_TRAINER,
    CARD_TASK,
    CARD_TEAM_CONFIRM,
    DELIVERY_PENDING,
    DELIVERY_SENT,
    DELIVERY_SUPERSEDED,
    EVENT_REJECTED,
    LEVEL_COMPLETED,
    LEVEL_PENDING_SCHEDULE,
    LEVEL_TRAINING,
)
from app.modules.safety.feishu.ws_client import CardCallbackEvent
from app.modules.safety.models import (
    CardDelivery,
    TrainingArchive,
    TrainingLevelProgress,
)
from app.modules.safety.repository import (
    get_archive,
    list_card_deliveries,
    list_change_logs,
    list_level_progress,
)
from app.modules.safety.router import get_card_dispatcher
from app.modules.safety.service import action_support
from app.modules.safety.service.action_support import SUPERSEDED_MESSAGE
from app.modules.safety.service.card_events import EventOutcome
from app.modules.safety.service.outbox import task_key, team_confirm_key
from app.modules.safety.service.schedule_prefill import prefill
from tests.modules.safety.conftest import ArchiveFactory, unique_tag
from tests.modules.safety.test_base_access import KickRecorder
from tests.modules.safety.test_repair_and_corrections import person

URL = "/api/v1/safety/archives/{archive_id}/corrections"
DATE_REASON = "培训日期调整"


async def level(
    db: AsyncSession, archive_id: uuid.UUID, code: str
) -> TrainingLevelProgress:
    return next(
        row
        for row in await list_level_progress(db, archive_id)
        if row.level_code == code
    )


async def scheduled(
    db: AsyncSession,
    archive_id: uuid.UUID,
    code: str = "company",
    *,
    start: date | None = date(2026, 12, 10),
    end: date | None = date(2026, 12, 12),
) -> TrainingLevelProgress:
    """这一级已经确认过培训时间（M6：日期集合＋「培训中」），后续级按预选顺延就位。"""
    row = await level(db, archive_id, code)
    row.level_status = LEVEL_TRAINING
    row.training_start_date = start
    row.training_end_date = end
    if start is not None:
        days: list[str] = []
        day = start
        last = end or start
        while day <= last:
            days.append(day.isoformat())
            day += timedelta(days=1)
        row.scheduled_dates = days
        # 后续未确认级按预选顺延（直接摆好，不留变更记录）
        archive = await get_archive(db, archive_id)
        levels = await list_level_progress(db, archive_id)
        preselected = prefill(
            archive.hire_date, {code: [date.fromisoformat(text) for text in days]}
        )
        for other in levels:
            if other.level_code != code:
                other.scheduled_dates = [
                    item.isoformat() for item in preselected[other.level_code]
                ]
    await db.flush()
    return row


async def completed(
    db: AsyncSession, archive_id: uuid.UUID, code: str = "company", hours: str = "8"
) -> TrainingLevelProgress:
    row = await scheduled(db, archive_id, code)
    row.level_status = LEVEL_COMPLETED
    row.actual_hours = Decimal(hours).quantize(Decimal("0.1"))  # 库里读出来就是一位小数
    await db.flush()
    return row


async def sent_card(
    db: AsyncSession,
    archive: TrainingArchive,
    *,
    card_type: str,
    audience: str,
    level_code: str,
    recipient: str,
    dedupe_key: str,
) -> CardDelivery:
    """一张已经发给某人的卡。"""
    card = await repository.add_card_delivery(
        db,
        archive_id=archive.id,
        card_type=card_type,
        audience=audience,
        dedupe_key=dedupe_key,
        level_code=level_code,
    )
    card.status = DELIVERY_SENT
    card.message_id = f"om_{card.id.hex[:10]}"
    card.recipient_feishu_user_id = recipient
    card.sent_at = now()
    await db.flush()
    return card


async def logs(db: AsyncSession, archive_id: uuid.UUID) -> list[tuple[str | None, ...]]:
    """变更记录：(实体, 实体 id, 字段, 原值, 新值, 操作人, 原因)。"""
    rows = await list_change_logs(db, archive_id)
    return [
        (
            row.entity,
            row.entity_id,
            row.field_name,
            row.old_value,
            row.new_value,
            row.operator_name,
            row.reason,
        )
        for row in rows
    ]


def click_on(card: CardDelivery, user_id: str) -> CardCallbackEvent:
    """这个人点了这张卡上的「确定培训时间」。"""
    value = {"a": ACTION_CONFIRM_SCHEDULE, "d": str(card.id)}
    return CardCallbackEvent(
        event_id="evt-1",
        event_type="card.action.trigger",
        message_id=card.message_id,
        token=None,
        operator_user_id=user_id,
        operator_open_id=None,
        action_name=ACTION_CONFIRM_SCHEDULE,
        action_value=value,
        form_value={},
        payload={},
    )


def statuses(cards: list[CardDelivery]) -> dict[str, str]:
    return {card.dedupe_key: card.status for card in cards}


async def correct(
    client: AsyncClient, archive: TrainingArchive, payload: dict[str, Any]
) -> Response:
    return await client.post(URL.format(archive_id=archive.id), json=payload)


# ── 级次记录的更正 ──


async def test_training_dates_of_a_scheduled_level_can_be_corrected(
    db_client: AsyncClient, db_session: AsyncSession, archive_factory: ArchiveFactory
) -> None:
    archive = await archive_factory(tag=unique_tag()[:6], suffix="01")
    company = await scheduled(db_session, archive.id)

    res = await correct(
        db_client,
        archive,
        {
            "reason": DATE_REASON,
            "levels": [
                {
                    "level_code": "company",
                    "training_start_date": "2026-12-11",
                    "training_end_date": "2026-12-13",
                }
            ],
        },
    )

    assert res.status_code == 200, res.text
    changed = next(
        item for item in res.json()["data"]["levels"] if item["level_code"] == "company"
    )
    assert (changed["training_start_date"], changed["training_end_date"]) == (
        "2026-12-11",
        "2026-12-13",
    )
    # M6：日期集合跟着改（区间连排），后续未确认级的预选级联顺延
    assert await logs(db_session, archive.id) == [
        (
            "level_progress",
            str(company.id),
            "training_start_date",
            "2026-12-10",
            "2026-12-11",
            "safety测试用户",
            DATE_REASON,
        ),
        (
            "level_progress",
            str(company.id),
            "training_end_date",
            "2026-12-12",
            "2026-12-13",
            "safety测试用户",
            DATE_REASON,
        ),
        (
            "level_progress",
            str(company.id),
            "scheduled_dates",
            '["2026-12-10", "2026-12-11", "2026-12-12"]',
            '["2026-12-11", "2026-12-12", "2026-12-13"]',
            "safety测试用户",
            DATE_REASON,
        ),
        (
            "level_progress",
            str((await level(db_session, archive.id, "department")).id),
            "scheduled_dates",
            '["2026-12-13", "2026-12-14"]',
            '["2026-12-14", "2026-12-15"]',
            "safety测试用户",
            DATE_REASON,
        ),
        (
            "level_progress",
            str((await level(db_session, archive.id, "team")).id),
            "scheduled_dates",
            '["2026-12-15", "2026-12-16", "2026-12-17", "2026-12-18", "2026-12-19", "2026-12-20"]',
            '["2026-12-16", "2026-12-17", "2026-12-18", "2026-12-19", "2026-12-20", "2026-12-21"]',
            "safety测试用户",
            DATE_REASON,
        ),
    ]
    row = await get_archive(db_session, archive.id)
    assert row is not None and row.transit_dirty_at is not None  # 中转表标记待更新
    assert (
        await list_card_deliveries(db_session, archive.id) == []
    )  # 不自动重发上课通知


async def test_the_end_date_alone_is_checked_against_the_existing_start(
    db_client: AsyncClient, db_session: AsyncSession, archive_factory: ArchiveFactory
) -> None:
    archive = await archive_factory(tag=unique_tag()[:6], suffix="01")
    company = await scheduled(db_session, archive.id)

    res = await correct(
        db_client,
        archive,
        {
            "reason": DATE_REASON,
            "levels": [{"level_code": "company", "training_end_date": "2026-12-09"}],
        },
    )

    assert res.status_code == 400
    assert res.json()["message"] == "公司级的培训结束日期不能早于开始日期"
    assert await logs(db_session, archive.id) == []
    assert company.training_end_date == date(2026, 12, 12)  # 整个更正都没生效


async def test_actual_hours_of_a_completed_level_can_be_corrected(
    db_client: AsyncClient, db_session: AsyncSession, archive_factory: ArchiveFactory
) -> None:
    archive = await archive_factory(tag=unique_tag()[:6], suffix="01")
    company = await completed(db_session, archive.id)

    res = await correct(
        db_client,
        archive,
        {
            "reason": "学时记错了",
            "levels": [{"level_code": "company", "actual_hours": 8.5}],
        },
    )

    assert res.status_code == 200, res.text
    assert Decimal(str(res.json()["data"]["levels"][0]["actual_hours"])) == Decimal(
        "8.5"
    )
    assert await logs(db_session, archive.id) == [
        (
            "level_progress",
            str(company.id),
            "actual_hours",
            "8.0",
            "8.5",
            "safety测试用户",
            "学时记错了",
        )
    ]


async def test_correcting_with_the_same_values_logs_nothing(
    db_client: AsyncClient, db_session: AsyncSession, archive_factory: ArchiveFactory
) -> None:
    archive = await archive_factory(tag=unique_tag()[:6], suffix="01")
    await completed(db_session, archive.id)

    res = await correct(
        db_client,
        archive,
        {
            "reason": "重复提交",
            "levels": [
                {
                    "level_code": "company",
                    "training_start_date": "2026-12-10",
                    "training_end_date": "2026-12-12",
                    "actual_hours": 8,
                }
            ],
        },
    )

    assert res.status_code == 200, res.text
    assert await logs(db_session, archive.id) == []


# ── 校验：什么时候才能更正 ──


async def test_dates_cannot_be_corrected_before_the_level_is_scheduled(
    db_client: AsyncClient, db_session: AsyncSession, archive_factory: ArchiveFactory
) -> None:
    archive = await archive_factory(tag=unique_tag()[:6], suffix="01")
    # 没确认过培训时间（没预选日期）：后台不能改日期
    for status in ("待启动", LEVEL_PENDING_SCHEDULE, "待确认时间"):
        row = await level(db_session, archive.id, "company")
        row.level_status = status
        row.scheduled_dates = None
        await db_session.flush()

        res = await correct(
            db_client,
            archive,
            {
                "reason": DATE_REASON,
                "levels": [
                    {"level_code": "company", "training_start_date": "2026-12-11"}
                ],
            },
        )

        assert res.status_code == 400
        assert (
            res.json()["message"]
            == "公司级还没确定培训时间：培训日期要等培训师确认之后才能更正"
        )
    assert await logs(db_session, archive.id) == []


async def test_hours_cannot_be_corrected_before_the_level_is_completed(
    db_client: AsyncClient, db_session: AsyncSession, archive_factory: ArchiveFactory
) -> None:
    archive = await archive_factory(tag=unique_tag()[:6], suffix="01")
    await scheduled(db_session, archive.id)

    res = await correct(
        db_client,
        archive,
        {
            "reason": "学时记错了",
            "levels": [{"level_code": "company", "actual_hours": 8}],
        },
    )

    assert res.status_code == 400
    assert (
        res.json()["message"]
        == "公司级还没完成：实际学时要等培训师确认培训完成后才能更正"
    )
    assert await logs(db_session, archive.id) == []


async def test_hours_below_the_required_hours_are_rejected(
    db_client: AsyncClient, db_session: AsyncSession, archive_factory: ArchiveFactory
) -> None:
    archive = await archive_factory(tag=unique_tag()[:6], suffix="01")
    await completed(db_session, archive.id)

    res = await correct(
        db_client,
        archive,
        {
            "reason": "学时记错了",
            "levels": [{"level_code": "company", "actual_hours": 7.5}],
        },
    )

    assert res.status_code == 400
    assert res.json()["message"] == "公司级：实际学时不能少于应修学时（8 学时）"


async def test_an_end_date_without_a_start_date_is_rejected(
    db_client: AsyncClient, db_session: AsyncSession, archive_factory: ArchiveFactory
) -> None:
    archive = await archive_factory(tag=unique_tag()[:6], suffix="01")
    await scheduled(db_session, archive.id, start=None, end=None)
    row = await level(db_session, archive.id, "company")
    row.scheduled_dates = ["2026-12-10"]  # 有日期集合（老数据形态），但没开始日期
    await db_session.flush()

    res = await correct(
        db_client,
        archive,
        {
            "reason": DATE_REASON,
            "levels": [{"level_code": "company", "training_end_date": "2026-12-12"}],
        },
    )

    assert res.status_code == 400
    assert res.json()["message"] == "公司级还没有培训开始日期，不能单独更正结束日期"


# ── 校验：请求本身 ──


async def test_malformed_level_corrections_are_rejected(
    db_client: AsyncClient, archive_factory: ArchiveFactory
) -> None:
    archive = await archive_factory(tag=unique_tag()[:6], suffix="01")
    bad_payloads: list[dict[str, Any]] = [
        {"reason": "x"},  # 什么都没改
        {"reason": "x", "levels": []},  # 同上
        {"reason": "x", "levels": [{"level_code": "company"}]},  # 这一级没说改什么
        {
            "reason": "x",
            "levels": [{"level_code": "company", "actual_hours": None}],
        },  # 不能传 null
        {
            "reason": "x",
            "levels": [{"level_code": "company", "actual_hours": 7.55}],
        },  # 两位小数
        {
            "reason": "x",
            "levels": [{"level_code": "company", "actual_hours": 0}],
        },  # 不是正数
        {
            "reason": "x",
            "levels": [
                {"level_code": "company", "actual_hours": 8},
                {"level_code": "company", "training_start_date": "2026-12-10"},
            ],
        },  # 同一级拆成两条
    ]

    for payload in bad_payloads:
        res = await correct(db_client, archive, payload)

        assert res.status_code == 422, (payload, res.text)


# ── 培训师变更：给新人补发，旧卡失效 ──


async def test_a_new_trainer_gets_a_fresh_task_card_and_the_old_one_stops_working(
    db_client: AsyncClient, db_session: AsyncSession, archive_factory: ArchiveFactory
) -> None:
    archive = await archive_factory(
        tag=unique_tag()[:6],
        suffix="01",
        extra={
            "company_trainer_name": "M2TEST-旧培训师",
            "company_trainer_feishu_user_id": "u_old",
        },
    )
    row = await level(db_session, archive.id, "company")
    row.level_status = LEVEL_PENDING_SCHEDULE  # 任务卡已经送达
    old = await sent_card(
        db_session,
        archive,
        card_type=CARD_TASK,
        audience=AUDIENCE_COMPANY_TRAINER,
        level_code="company",
        recipient="u_old",
        dedupe_key=task_key(archive.id, "company"),
    )
    await person(db_session, "M2TEST-新培训师", "u_new")
    stub = KickRecorder()
    app.dependency_overrides[get_card_dispatcher] = lambda: stub

    res = await correct(
        db_client,
        archive,
        {
            "reason": "原培训师调岗",
            "fields": {"company_trainer_name": "M2TEST-新培训师"},
        },
    )

    assert res.status_code == 200, res.text
    assert res.json()["data"]["company_trainer_feishu_user_id"] == "u_new"
    assert statuses(await list_card_deliveries(db_session, archive.id)) == {
        task_key(archive.id, "company"): DELIVERY_SUPERSEDED,
        task_key(archive.id, "company", 2): DELIVERY_PENDING,
    }
    assert stub.kicks == 1  # 给新人的卡马上发出

    # 旧培训师再点手里的旧卡：按过期处理
    outcome = await action_support.find_click(db_session, click_on(old, "u_old"))

    assert isinstance(outcome, EventOutcome)
    assert (outcome.status, outcome.result) == (EVENT_REJECTED, SUPERSEDED_MESSAGE)


async def test_extra_copies_of_the_old_card_are_all_retired_and_the_new_trainer_gets_one(
    db_client: AsyncClient, db_session: AsyncSession, archive_factory: ArchiveFactory
) -> None:
    archive = await archive_factory(
        tag=unique_tag()[:6],
        suffix="01",
        extra={
            "company_trainer_name": "M2TEST-旧培训师",
            "company_trainer_feishu_user_id": "u_old",
        },
    )
    row = await level(db_session, archive.id, "company")
    row.level_status = LEVEL_PENDING_SCHEDULE
    original_key = task_key(archive.id, "company")
    first = await sent_card(
        db_session,
        archive,
        card_type=CARD_TASK,
        audience=AUDIENCE_COMPANY_TRAINER,
        level_code="company",
        recipient="u_old",
        dedupe_key=original_key,
    )
    copy = await sent_card(  # 安环科手动重发过一次：旧人手里有两份
        db_session,
        archive,
        card_type=CARD_TASK,
        audience=AUDIENCE_COMPANY_TRAINER,
        level_code="company",
        recipient="u_old",
        dedupe_key=f"{original_key}:resend:1",
    )
    await person(db_session, "M2TEST-新培训师", "u_new")
    stub = KickRecorder()
    app.dependency_overrides[get_card_dispatcher] = lambda: stub

    res = await correct(
        db_client,
        archive,
        {
            "reason": "原培训师调岗",
            "fields": {"company_trainer_name": "M2TEST-新培训师"},
        },
    )

    assert res.status_code == 200, res.text
    assert statuses(await list_card_deliveries(db_session, archive.id)) == {
        original_key: DELIVERY_SUPERSEDED,
        f"{original_key}:resend:1": DELIVERY_SUPERSEDED,
        task_key(archive.id, "company", 3): DELIVERY_PENDING,
    }
    assert stub.kicks == 1
    for old in (first, copy):
        outcome = await action_support.find_click(db_session, click_on(old, "u_old"))

        assert isinstance(outcome, EventOutcome)
        assert (outcome.status, outcome.result) == (EVENT_REJECTED, SUPERSEDED_MESSAGE)


async def test_a_trainer_change_before_the_card_went_out_needs_no_new_card(
    db_client: AsyncClient, db_session: AsyncSession, archive_factory: ArchiveFactory
) -> None:
    archive = await archive_factory(
        tag=unique_tag()[:6],
        suffix="01",
        extra={
            "company_trainer_name": "M2TEST-旧培训师",
            "company_trainer_feishu_user_id": None,
        },
    )
    card = await repository.add_card_delivery(
        db_session,
        archive_id=archive.id,
        card_type=CARD_TASK,
        audience=AUDIENCE_COMPANY_TRAINER,
        dedupe_key=task_key(archive.id, "company"),
        level_code="company",
    )  # 还在排队（旧培训师没有账号）
    await person(db_session, "M2TEST-新培训师", "u_new")
    stub = KickRecorder()
    app.dependency_overrides[get_card_dispatcher] = lambda: stub

    res = await correct(
        db_client,
        archive,
        {"reason": "换人", "fields": {"company_trainer_name": "M2TEST-新培训师"}},
    )

    assert res.status_code == 200, res.text
    # 收件人是发送时才按档案解析的：排着的那张自然发给新人
    assert [item.id for item in await list_card_deliveries(db_session, archive.id)] == [
        card.id
    ]
    assert card.status == DELIVERY_PENDING
    assert stub.kicks == 0


async def test_a_name_fix_that_keeps_the_same_account_reissues_nothing(
    db_client: AsyncClient, db_session: AsyncSession, archive_factory: ArchiveFactory
) -> None:
    archive = await archive_factory(
        tag=unique_tag()[:6],
        suffix="01",
        extra={
            "company_trainer_name": "M2TEST-甲（旧写法）",
            "company_trainer_feishu_user_id": "u_trainer",
        },
    )
    await sent_card(
        db_session,
        archive,
        card_type=CARD_TASK,
        audience=AUDIENCE_COMPANY_TRAINER,
        level_code="company",
        recipient="u_trainer",
        dedupe_key=task_key(archive.id, "company"),
    )
    await person(db_session, "M2TEST-甲", "u_trainer")
    stub = KickRecorder()
    app.dependency_overrides[get_card_dispatcher] = lambda: stub

    res = await correct(
        db_client,
        archive,
        {"reason": "姓名写错了", "fields": {"company_trainer_name": "M2TEST-甲"}},
    )

    assert res.status_code == 200, res.text
    cards = await list_card_deliveries(db_session, archive.id)
    assert [card.status for card in cards] == [DELIVERY_SENT]
    assert stub.kicks == 0
    # 「待办提示」里带着培训师的姓名：改了姓名，中转表要跟着更新
    row = await get_archive(db_session, archive.id)
    assert row is not None and row.transit_dirty_at is not None


async def test_changing_the_department_trainer_reissues_its_task_card_and_the_confirm_card(
    db_client: AsyncClient, db_session: AsyncSession, archive_factory: ArchiveFactory
) -> None:
    archive = await archive_factory(
        tag=unique_tag()[:6],
        suffix="01",
        extra={
            "department_trainer_name": "M2TEST-旧安全员",
            "department_trainer_feishu_user_id": "u_old",
        },
    )
    row = await level(db_session, archive.id, "department")
    row.level_status = LEVEL_PENDING_SCHEDULE
    await sent_card(
        db_session,
        archive,
        card_type=CARD_TASK,
        audience=AUDIENCE_DEPT_TRAINER,
        level_code="department",
        recipient="u_old",
        dedupe_key=task_key(archive.id, "department"),
    )
    await sent_card(  # 班组级确认卡也是发给部门级培训师的
        db_session,
        archive,
        card_type=CARD_TEAM_CONFIRM,
        audience=AUDIENCE_DEPT_TRAINER,
        level_code="team",
        recipient="u_old",
        dedupe_key=team_confirm_key(archive.id),
    )
    await person(db_session, "M2TEST-新安全员", "u_new")
    stub = KickRecorder()
    app.dependency_overrides[get_card_dispatcher] = lambda: stub

    res = await correct(
        db_client,
        archive,
        {
            "reason": "安全员换人",
            "fields": {"department_trainer_name": "M2TEST-新安全员"},
        },
    )

    assert res.status_code == 200, res.text
    assert statuses(await list_card_deliveries(db_session, archive.id)) == {
        task_key(archive.id, "department"): DELIVERY_SUPERSEDED,
        team_confirm_key(archive.id): DELIVERY_SUPERSEDED,
        task_key(archive.id, "department", 2): DELIVERY_PENDING,
        team_confirm_key(archive.id, 2): DELIVERY_PENDING,
    }
    assert stub.kicks == 1


async def test_nothing_is_reissued_once_the_level_is_done_or_the_confirm_card_was_answered(
    db_client: AsyncClient, db_session: AsyncSession, archive_factory: ArchiveFactory
) -> None:
    tag = unique_tag()[:6]
    done = await archive_factory(
        tag=tag,
        suffix="01",
        extra={
            "company_trainer_name": "M2TEST-旧培训师",
            "company_trainer_feishu_user_id": "u_old",
        },
    )
    await completed(db_session, done.id, "company")  # 公司级已经做完
    await sent_card(
        db_session,
        done,
        card_type=CARD_TASK,
        audience=AUDIENCE_COMPANY_TRAINER,
        level_code="company",
        recipient="u_old",
        dedupe_key=task_key(done.id, "company"),
    )
    answered = await archive_factory(
        tag=tag,
        suffix="02",
        extra={
            "department_trainer_name": "M2TEST-旧安全员",
            "department_trainer_feishu_user_id": "u_old",
            "team_trainer_name": "M2TEST-班长",
            "team_trainer_feishu_user_id": "u_leader",
        },
    )
    await sent_card(  # 确认卡发过、负责人也已经确认了
        db_session,
        answered,
        card_type=CARD_TEAM_CONFIRM,
        audience=AUDIENCE_DEPT_TRAINER,
        level_code="team",
        recipient="u_old",
        dedupe_key=team_confirm_key(answered.id),
    )
    await person(db_session, "M2TEST-新培训师", "u_new_trainer")
    await person(db_session, "M2TEST-新安全员", "u_new_officer")
    stub = KickRecorder()
    app.dependency_overrides[get_card_dispatcher] = lambda: stub

    first = await correct(
        db_client,
        done,
        {"reason": "换人", "fields": {"company_trainer_name": "M2TEST-新培训师"}},
    )
    second = await correct(
        db_client,
        answered,
        {"reason": "换人", "fields": {"department_trainer_name": "M2TEST-新安全员"}},
    )

    assert first.status_code == 200, first.text
    assert second.status_code == 200, second.text
    assert [
        card.status for card in await list_card_deliveries(db_session, done.id)
    ] == [DELIVERY_SENT]
    # 部门级培训师换了：只补发部门级任务卡（这里没发过，所以什么都不补）；确认卡已经答过，不作废
    cards = await list_card_deliveries(db_session, answered.id)
    assert statuses(cards) == {team_confirm_key(answered.id): DELIVERY_SENT}
    assert stub.kicks == 0
