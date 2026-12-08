"""发卡发送器（service/card_sender.py）。

推送开关、收件人在发送时解析、无法触达（没账号／99992360）、退避重试、丢失、
静默时段、任务卡送达后的级次推进。飞书用内存假件站在 HTTP 边界上模拟。
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta
from datetime import time as dtime
from typing import Any

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.time import APP_TZ
from app.modules.safety.constants import (
    AUDIENCE_DEPT_TRAINER,
    CARD_TASK,
    CARD_WELCOME,
    DELIVERY_FAILED,
    DELIVERY_LOST,
    DELIVERY_PENDING,
    DELIVERY_SENDING,
    DELIVERY_SENT,
    DELIVERY_UNREACHABLE,
    LEVEL_COMPLETED,
    LEVEL_PENDING_SCHEDULE,
    MAX_SEND_ATTEMPTS,
    SEND_RETRY_BACKOFF,
    STATUS_IN_PROGRESS,
    STATUS_UNREACHED,
    UNREACHABLE_RECHECK_INTERVAL,
)
from app.modules.safety.feishu.card_client import CardClient
from app.modules.safety.feishu.cards import record_deep_link
from app.modules.safety.feishu.client import FeishuClient
from app.modules.safety.models import (
    CardDelivery,
    TrainingArchive,
    TrainingLevelProgress,
)
from app.modules.safety.repository import (
    find_card_delivery_by_dedupe_key,
    get_archive,
    list_card_deliveries,
    list_change_logs,
    list_level_progress,
    upsert_raw_settings,
)
from app.modules.safety.service import card_sender
from app.modules.safety.service.card_sender import CardSender, SendStats, quiet_deadline
from app.modules.safety.service.outbox import (
    enqueue_card,
    queue_initial_cards,
    task_key,
    welcome_key,
)
from tests.modules.safety.conftest import ArchiveFactory, SessionFactory, unique_tag
from tests.modules.safety.fake_feishu import UNKNOWN_USER_CODE, FakeFeishu

#: 周一 14:00，不在静默时段内
AT = datetime(2026, 12, 7, 14, 0, tzinfo=APP_TZ)
PUSH_OFF = SendStats(skipped_reason="推送开关未打开")
RETRY_CODE = 230013  # 一个普通的业务失败码：既不是 token 失效码，也不是限流码（那两类客户端会自己重试）


class Clock:
    def __init__(self, moment: datetime) -> None:
        self.now = moment

    def __call__(self) -> datetime:
        return self.now


def make_sender(sessions: SessionFactory, fake: FakeFeishu, clock: Clock) -> CardSender:
    feishu = FeishuClient(
        app_id="cli_test", app_secret="s", http=httpx.AsyncClient(transport=fake.transport())
    )
    return CardSender(sessions, cards=CardClient(feishu), clock=clock)


async def make_archive(
    archive_factory: ArchiveFactory,
    *,
    employee: str | None = "u_emp",
    trainer: str | None = "u_trainer",
    status: str = "待启动",
    **extra: Any,
) -> TrainingArchive:
    tag = unique_tag()[:6]
    return await archive_factory(
        tag=tag,
        suffix="01",
        status=status,
        extra={
            "feishu_user_id": employee,
            "company_trainer_name": "许垚鹏",
            "company_trainer_feishu_user_id": trainer,
            **extra,
        },
    )


async def queue_initial(sessions: SessionFactory, archive: TrainingArchive) -> None:
    async with sessions() as db:
        await queue_initial_cards(db, archive)
        await db.commit()


async def enable_push(
    db: AsyncSession, *departments: str, quiet: tuple[str, str] | None = None
) -> None:
    values = {
        "push.enabled": "true",
        "archive.gray_departments": json.dumps(list(departments), ensure_ascii=False),
    }
    if quiet is not None:
        values["push.quiet_start"], values["push.quiet_end"] = quiet
    await upsert_raw_settings(db, values)


async def deliveries(sessions: SessionFactory, archive_id: uuid.UUID) -> list[CardDelivery]:
    async with sessions() as db:
        return await list_card_deliveries(db, archive_id)


async def card(
    sessions: SessionFactory, archive: TrainingArchive, card_type: str = CARD_WELCOME
) -> CardDelivery:
    return next(row for row in await deliveries(sessions, archive.id) if row.card_type == card_type)


async def archive_row(sessions: SessionFactory, archive_id: uuid.UUID) -> TrainingArchive:
    async with sessions() as db:
        row = await get_archive(db, archive_id)
    assert row is not None
    return row


async def company_level(sessions: SessionFactory, archive_id: uuid.UUID) -> TrainingLevelProgress:
    async with sessions() as db:
        rows = await list_level_progress(db, archive_id)
    return next(row for row in rows if row.level_code == "company")


async def change_logs(
    sessions: SessionFactory, archive_id: uuid.UUID
) -> list[tuple[str, str, str | None, str | None, str, str | None]]:
    """这份档案的变更记录：(实体, 字段, 原值, 新值, 操作人类型, 原因)。"""
    async with sessions() as db:
        logs = await list_change_logs(db, archive_id)
    return [
        (log.entity, log.field_name, log.old_value, log.new_value, log.operator_type, log.reason)
        for log in logs
    ]


def card_text(card_json: dict[str, Any]) -> str:
    return json.dumps(card_json, ensure_ascii=False)


#: 任务卡送达后的两条留痕
DELIVERED_LOGS = [
    ("level_progress", "level_status", "待启动", "待约课", "system", "任务卡已送达"),
    ("archive", "overall_status", "待启动", "引导中", "system", "任务卡已送达"),
]


# ── 推送开关 ──


async def test_push_switch_off_sends_nothing_and_leaves_the_cards_queued(
    shared_session_factory: SessionFactory, archive_factory: ArchiveFactory
) -> None:
    archive = await make_archive(archive_factory)
    await queue_initial(shared_session_factory, archive)
    fake = FakeFeishu()

    stats = await make_sender(shared_session_factory, fake, Clock(AT)).run()

    assert stats.as_dict() == PUSH_OFF.as_dict()
    assert fake.requests == []
    assert [(row.card_type, row.status) for row in await deliveries(shared_session_factory, archive.id)] == [
        ("welcome", DELIVERY_PENDING),
        ("task", DELIVERY_PENDING),
    ]


async def test_push_on_sends_the_welcome_card_to_the_employee_and_the_task_card_to_the_trainer(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: ArchiveFactory,
) -> None:
    archive = await make_archive(archive_factory)
    await queue_initial(shared_session_factory, archive)
    await enable_push(db_session, archive.department)
    fake = FakeFeishu()
    sender = make_sender(shared_session_factory, fake, Clock(AT))

    stats = await sender.run()

    assert stats.as_dict() == SendStats(sent=2).as_dict()
    welcome = await card(shared_session_factory, archive)
    task = await card(shared_session_factory, archive, CARD_TASK)
    assert (welcome.status, welcome.message_id, welcome.recipient_feishu_user_id) == (
        DELIVERY_SENT,
        "om1",
        "u_emp",
    )
    assert (welcome.sent_at, welcome.attempts, welcome.error, welcome.next_attempt_at) == (
        AT,
        1,
        None,
        None,
    )
    assert (task.status, task.message_id, task.recipient_feishu_user_id) == (
        DELIVERY_SENT,
        "om2",
        "u_trainer",
    )
    assert fake.sent_cards("u_emp")[0]["header"]["title"]["content"] == "欢迎加入 · 三级安全培训"
    # 中转表没配置：欢迎卡不带「查看我的档案」
    assert "查看我的档案" not in card_text(fake.sent_cards("u_emp")[0])
    task_text = card_text(fake.sent_cards("u_trainer")[0])
    assert "请安排公司级培训" in task_text
    assert str(task.id) in task_text  # 按钮里带这张卡的投递标识

    # 都发过了：再跑一轮什么都不发
    assert (await sender.run()).as_dict() == SendStats().as_dict()
    assert fake.calls("send_message") == 2


async def test_delivered_task_card_moves_the_level_to_pending_schedule_and_logs_it(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: ArchiveFactory,
) -> None:
    archive = await make_archive(archive_factory)
    await queue_initial(shared_session_factory, archive)
    await enable_push(db_session, archive.department)

    await make_sender(shared_session_factory, FakeFeishu(), Clock(AT)).run()

    level = await company_level(shared_session_factory, archive.id)
    assert (level.level_status, level.level_started_date) == (LEVEL_PENDING_SCHEDULE, AT.date())
    row = await archive_row(shared_session_factory, archive.id)
    # 第一张任务卡送达：引导中；中转表待更新
    assert (row.overall_status, row.transit_dirty_at) == (STATUS_IN_PROGRESS, AT)
    assert sorted(await change_logs(shared_session_factory, archive.id)) == sorted(DELIVERED_LOGS)


async def test_a_later_level_task_card_delivery_also_marks_the_transit_row_dirty(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: ArchiveFactory,
) -> None:
    """部门级、班组级的任务卡送达时总状态不变（还是「引导中」），但级次状态和「待办提示」变了，
    中转表照样要跟着更新。"""
    archive = await make_archive(
        archive_factory,
        status=STATUS_IN_PROGRESS,
        department_trainer_name="M2TEST-安全员",
        department_trainer_feishu_user_id="u_officer",
    )
    archive.current_level = "department"  # 公司级已完成，走到部门级
    company = await company_level(shared_session_factory, archive.id)
    company.level_status = LEVEL_COMPLETED
    await db_session.flush()
    async with shared_session_factory() as db:
        await enqueue_card(
            db,
            archive_id=archive.id,
            card_type=CARD_TASK,
            audience=AUDIENCE_DEPT_TRAINER,
            dedupe_key=task_key(archive.id, "department"),
            level_code="department",
        )
        await db.commit()
    await enable_push(db_session, archive.department)

    await make_sender(shared_session_factory, FakeFeishu(), Clock(AT)).run()

    rows = await list_level_progress(db_session, archive.id)
    department = next(row for row in rows if row.level_code == "department")
    assert department.level_status == LEVEL_PENDING_SCHEDULE
    row = await archive_row(shared_session_factory, archive.id)
    assert (row.overall_status, row.transit_dirty_at) == (STATUS_IN_PROGRESS, AT)


# ── 欢迎卡的「查看我的档案」 ──


async def test_welcome_card_waits_for_its_transit_row_then_carries_the_archive_link(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: ArchiveFactory,
) -> None:
    archive = await make_archive(archive_factory)
    await queue_initial(shared_session_factory, archive)
    await enable_push(db_session, archive.department)
    await upsert_raw_settings(
        db_session,
        {
            "bitable.app_token": "basABC",
            "bitable.progress_table_id": "tblP",
            "bitable.level_table_id": "tblL",
            "bitable.sign_table_id": "tblS",
        },
    )
    fake = FakeFeishu()
    clock = Clock(AT)
    sender = make_sender(shared_session_factory, fake, clock)
    async with shared_session_factory() as db:
        queued = await find_card_delivery_by_dedupe_key(db, welcome_key(archive.id))
        assert queued is not None
        queued.created_at = AT - timedelta(minutes=1)  # 刚入队不久
        await db.commit()

    # 进度总表那一行还没建：欢迎卡等一等，任务卡照发
    stats = await sender.run()

    assert stats.as_dict() == SendStats(sent=1, deferred=1).as_dict()
    assert [message["receive_id"] for message in fake.messages.values()] == ["u_trainer"]
    welcome = await card(shared_session_factory, archive)
    assert (welcome.status, welcome.next_attempt_at) == (DELIVERY_PENDING, None)

    # 那一行建好了：下一轮带上链接发出
    async with shared_session_factory() as db:
        row = await get_archive(db, archive.id)
        assert row is not None
        row.transit_progress_record_id = "recP1"
        await db.commit()
    clock.now = AT + timedelta(minutes=2)

    stats = await sender.run()

    assert stats.as_dict() == SendStats(sent=1).as_dict()
    sent = fake.sent_cards("u_emp")
    assert len(sent) == 1
    assert record_deep_link("basABC", "tblP", "recP1") in card_text(sent[0])


async def test_welcome_card_stops_waiting_after_an_hour(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: ArchiveFactory,
) -> None:
    archive = await make_archive(archive_factory)
    await queue_initial(shared_session_factory, archive)
    await enable_push(db_session, archive.department)
    await upsert_raw_settings(
        db_session,
        {
            "bitable.app_token": "basABC",
            "bitable.progress_table_id": "tblP",
            "bitable.level_table_id": "tblL",
            "bitable.sign_table_id": "tblS",
        },
    )
    async with shared_session_factory() as db:
        queued = await find_card_delivery_by_dedupe_key(db, welcome_key(archive.id))
        assert queued is not None
        queued.created_at = AT - timedelta(hours=2)  # 已经等了两个小时
        await db.commit()
    fake = FakeFeishu()

    stats = await make_sender(shared_session_factory, fake, Clock(AT)).run()

    # 不再等：先发，不带链接
    assert stats.sent == 2
    assert "查看我的档案" not in card_text(fake.sent_cards("u_emp")[0])


async def test_welcome_card_waits_for_access_once_the_scheme_is_initialized(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: ArchiveFactory,
) -> None:
    archive = await make_archive(archive_factory)
    await queue_initial(shared_session_factory, archive)
    await enable_push(db_session, archive.department)
    await upsert_raw_settings(
        db_session,
        {
            "bitable.app_token": "basABC",
            "bitable.progress_table_id": "tblP",
            "bitable.level_table_id": "tblL",
            "bitable.sign_table_id": "tblS",
            "bitable.employee_role_id": "rolE",  # 做过权限初始化
        },
    )
    async with shared_session_factory() as db:
        queued = await find_card_delivery_by_dedupe_key(db, welcome_key(archive.id))
        assert queued is not None
        queued.created_at = AT - timedelta(minutes=1)
        row = await get_archive(db, archive.id)
        assert row is not None
        row.transit_progress_record_id = "recP1"  # 那一行已经有了
        await db.commit()
    fake = FakeFeishu()
    clock = Clock(AT)
    sender = make_sender(shared_session_factory, fake, clock)

    # 行有了，但还没给本人授权：点了也打不开，先等一等；任务卡照发
    stats = await sender.run()

    assert stats.as_dict() == SendStats(sent=1, deferred=1).as_dict()
    assert [message["receive_id"] for message in fake.messages.values()] == ["u_trainer"]

    # 授权给的是从前的账号（账号变过）：还得等
    async with shared_session_factory() as db:
        row = await get_archive(db, archive.id)
        assert row is not None
        row.access_granted_to = "u_old"
        await db.commit()
    clock.now = AT + timedelta(minutes=2)

    stats = await sender.run()

    assert stats.as_dict() == SendStats(deferred=1).as_dict()

    # 给现在的账号授了权：带上链接发出
    async with shared_session_factory() as db:
        row = await get_archive(db, archive.id)
        assert row is not None
        row.access_granted_to = "u_emp"
        await db.commit()
    clock.now = AT + timedelta(minutes=4)

    stats = await sender.run()

    assert stats.as_dict() == SendStats(sent=1).as_dict()
    sent = fake.sent_cards("u_emp")
    assert len(sent) == 1
    assert record_deep_link("basABC", "tblP", "recP1") in card_text(sent[0])


async def test_welcome_card_stops_waiting_for_access_after_an_hour(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: ArchiveFactory,
) -> None:
    archive = await make_archive(archive_factory)
    await queue_initial(shared_session_factory, archive)
    await enable_push(db_session, archive.department)
    await upsert_raw_settings(
        db_session,
        {
            "bitable.app_token": "basABC",
            "bitable.progress_table_id": "tblP",
            "bitable.level_table_id": "tblL",
            "bitable.sign_table_id": "tblS",
            "bitable.employee_role_id": "rolE",
        },
    )
    async with shared_session_factory() as db:
        queued = await find_card_delivery_by_dedupe_key(db, welcome_key(archive.id))
        assert queued is not None
        queued.created_at = AT - timedelta(hours=2)  # 已经等了两个小时
        row = await get_archive(db, archive.id)
        assert row is not None
        row.transit_progress_record_id = "recP1"
        await db.commit()
    fake = FakeFeishu()

    stats = await make_sender(shared_session_factory, fake, Clock(AT)).run()

    # 一直没授权成功：不再等，先发，不带链接
    assert stats.sent == 2
    assert "查看我的档案" not in card_text(fake.sent_cards("u_emp")[0])


# ── 无法触达 ──


async def test_employee_without_an_account_is_unreachable_while_the_trainer_side_goes_on(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: ArchiveFactory,
) -> None:
    archive = await make_archive(archive_factory, employee=None)
    await queue_initial(shared_session_factory, archive)
    await enable_push(db_session, archive.department)
    fake = FakeFeishu()
    clock = Clock(AT)
    sender = make_sender(shared_session_factory, fake, clock)

    stats = await sender.run()

    assert stats.as_dict() == SendStats(sent=1, unreachable=1).as_dict()
    welcome = await card(shared_session_factory, archive)
    assert (welcome.status, welcome.attempts, welcome.recipient_feishu_user_id) == (
        DELIVERY_UNREACHABLE,
        0,  # 不消耗重试次数
        None,
    )
    assert welcome.error == card_sender.NO_ACCOUNT_MESSAGE
    assert welcome.next_attempt_at == AT + UNREACHABLE_RECHECK_INTERVAL
    assert [message["receive_id"] for message in fake.messages.values()] == ["u_trainer"]
    row = await archive_row(shared_session_factory, archive.id)
    assert row.overall_status == STATUS_UNREACHED  # 总状态显示「触达失败」
    level = await company_level(shared_session_factory, archive.id)
    assert level.level_status == LEVEL_PENDING_SCHEDULE  # 级次照常推进
    # 总状态先盖上「触达失败」；之后任务卡送达、主线走到「引导中」，显示的值没变，不再留痕
    assert sorted(await change_logs(shared_session_factory, archive.id)) == sorted(
        [
            DELIVERED_LOGS[0],
            ("archive", "overall_status", "待启动", "触达失败", "system", "欢迎卡无法触达"),
        ]
    )

    # 复查时间没到：不发也不查
    clock.now = AT + timedelta(minutes=14)
    assert (await sender.run()).as_dict() == SendStats().as_dict()

    # 账号补上了，15 分钟后自动发出，总状态回到主线
    async with shared_session_factory() as db:
        current = await get_archive(db, archive.id)
        assert current is not None
        current.feishu_user_id = "u_emp"
        await db.commit()
    clock.now = AT + timedelta(minutes=15)

    stats = await sender.run()

    assert stats.as_dict() == SendStats(sent=1).as_dict()
    welcome = await card(shared_session_factory, archive)
    assert (welcome.status, welcome.attempts, welcome.message_id) == (DELIVERY_SENT, 1, "om2")
    assert welcome.recipient_feishu_user_id == "u_emp"
    assert fake.sent_cards("u_emp")[0]["header"]["title"]["content"] == "欢迎加入 · 三级安全培训"
    row = await archive_row(shared_session_factory, archive.id)
    assert row.overall_status == STATUS_IN_PROGRESS
    assert sorted(await change_logs(shared_session_factory, archive.id)) == sorted(
        [
            DELIVERED_LOGS[0],
            ("archive", "overall_status", "待启动", "触达失败", "system", "欢迎卡无法触达"),
            ("archive", "overall_status", "触达失败", "引导中", "system", "欢迎卡已送达"),
        ]
    )


async def test_unknown_user_code_marks_the_card_unreachable_without_burning_a_retry(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: ArchiveFactory,
) -> None:
    archive = await make_archive(archive_factory, employee="u_ghost")
    await queue_initial(shared_session_factory, archive)
    await enable_push(db_session, archive.department)
    fake = FakeFeishu(unknown_users={"u_ghost"})
    clock = Clock(AT)
    sender = make_sender(shared_session_factory, fake, clock)

    stats = await sender.run()

    assert stats.as_dict() == SendStats(sent=1, unreachable=1).as_dict()
    welcome = await card(shared_session_factory, archive)
    assert (welcome.status, welcome.attempts, welcome.recipient_feishu_user_id) == (
        DELIVERY_UNREACHABLE,
        0,
        "u_ghost",  # 试的是哪个账号记下来
    )
    assert welcome.next_attempt_at == AT + UNREACHABLE_RECHECK_INTERVAL
    assert str(UNKNOWN_USER_CODE) in (welcome.error or "")
    assert fake.calls("send_message") == 2

    # 15 分钟内不再发；账号有了之后只发一次
    clock.now = AT + timedelta(minutes=5)
    assert (await sender.run()).as_dict() == SendStats().as_dict()
    fake.unknown_users.clear()
    clock.now = AT + timedelta(minutes=15)

    stats = await sender.run()

    assert stats.sent == 1
    welcome = await card(shared_session_factory, archive)
    assert (welcome.status, welcome.attempts) == (DELIVERY_SENT, 1)
    assert fake.calls("send_message") == 3


# ── 收件人在发送时解析 ──


async def test_recipient_is_resolved_from_the_archive_at_send_time(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: ArchiveFactory,
) -> None:
    archive = await make_archive(archive_factory, trainer=None)
    await queue_initial(shared_session_factory, archive)
    await enable_push(db_session, archive.department)
    fake = FakeFeishu()
    clock = Clock(AT)
    sender = make_sender(shared_session_factory, fake, clock)

    stats = await sender.run()

    # 培训师还没有账号：任务卡「无法触达」，欢迎卡照发
    assert stats.as_dict() == SendStats(sent=1, unreachable=1).as_dict()
    task = await card(shared_session_factory, archive, CARD_TASK)
    assert task.status == DELIVERY_UNREACHABLE

    # 培训师账号补上（换了人也一样）：下一轮发给档案当下的那个账号
    async with shared_session_factory() as db:
        row = await get_archive(db, archive.id)
        assert row is not None
        row.company_trainer_feishu_user_id = "u_new"
        await db.commit()
    clock.now = AT + UNREACHABLE_RECHECK_INTERVAL

    stats = await sender.run()

    assert stats.sent == 1
    task = await card(shared_session_factory, archive, CARD_TASK)
    assert (task.status, task.recipient_feishu_user_id, task.message_id) == (
        DELIVERY_SENT,
        "u_new",
        "om2",
    )
    assert fake.sent_cards("u_new")[0]["header"]["title"]["content"] == "请安排公司级培训"


# ── 失败、重试、丢失 ──


async def test_send_failure_is_retried_with_backoff_until_attempts_run_out(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: ArchiveFactory,
) -> None:
    archive = await make_archive(archive_factory)
    await queue_initial(shared_session_factory, archive)
    # 退避要跨到夜里：关掉静默时段，免得欢迎卡在半路上被它拦住
    await enable_push(db_session, archive.department, quiet=("00:00", "00:00"))
    fake = FakeFeishu()
    fake.fail_next_send(RETRY_CODE)  # 这一轮第一张（欢迎卡）失败，任务卡照发
    clock = Clock(AT)
    sender = make_sender(shared_session_factory, fake, clock)

    stats = await sender.run()

    assert stats.as_dict() == SendStats(sent=1, retrying=1).as_dict()
    welcome = await card(shared_session_factory, archive)
    assert (welcome.status, welcome.attempts, welcome.next_attempt_at) == (
        DELIVERY_PENDING,
        1,
        AT + SEND_RETRY_BACKOFF[0],
    )
    assert str(RETRY_CODE) in (welcome.error or "")

    # 每段退避到点再试一次，又失败：第 2 到第 8 次都还在排队
    due = AT + SEND_RETRY_BACKOFF[0]
    for attempt in range(2, MAX_SEND_ATTEMPTS):
        fake.fail_next_send(RETRY_CODE)
        clock.now = due
        stats = await sender.run()

        welcome = await card(shared_session_factory, archive)
        assert stats.retrying == 1
        assert (welcome.status, welcome.attempts) == (DELIVERY_PENDING, attempt)
        due = clock.now + SEND_RETRY_BACKOFF[attempt - 1]
    assert due == AT + timedelta(hours=46, minutes=21)  # 首次之后隔了 8 段退避

    # 第 9 次（首次＋8 次重试）再失败：标「失败」，保留出错信息
    fake.fail_next_send(RETRY_CODE)
    clock.now = due
    stats = await sender.run()

    assert stats.as_dict() == SendStats(failed=1).as_dict()
    welcome = await card(shared_session_factory, archive)
    assert (welcome.status, welcome.attempts, welcome.next_attempt_at) == (
        DELIVERY_FAILED,
        MAX_SEND_ATTEMPTS,
        None,
    )
    assert str(RETRY_CODE) in (welcome.error or "")

    # 「失败」是终态：不再自动重试
    clock.now = due + timedelta(days=1)
    assert (await sender.run()).as_dict() == SendStats().as_dict()
    assert fake.calls("send_message") == MAX_SEND_ATTEMPTS + 1  # 欢迎卡 9 次＋任务卡 1 次


async def test_timed_out_after_sending_marks_the_card_lost_and_it_is_never_resent(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: ArchiveFactory,
) -> None:
    archive = await make_archive(archive_factory)
    await queue_initial(shared_session_factory, archive)
    await enable_push(db_session, archive.department)
    fake = FakeFeishu()
    fake.fail_send_transport(times=1, error=httpx.ReadTimeout)  # 请求发出去了，没等到回音
    clock = Clock(AT)
    sender = make_sender(shared_session_factory, fake, clock)

    stats = await sender.run()

    assert stats.as_dict() == SendStats(sent=1, lost=1).as_dict()
    welcome = await card(shared_session_factory, archive)
    assert (welcome.status, welcome.attempts, welcome.next_attempt_at) == (DELIVERY_LOST, 1, None)
    assert "网络异常" in (welcome.error or "")

    # 结果不明就不自动重发（可能是重复发卡）；过几天也不会再发
    clock.now = AT + timedelta(days=3)
    assert (await sender.run()).as_dict() == SendStats().as_dict()
    assert fake.calls("send_message") == 2


async def test_failure_before_the_request_reaches_feishu_leaves_the_card_queued(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: ArchiveFactory,
) -> None:
    archive = await make_archive(archive_factory)
    await queue_initial(shared_session_factory, archive)
    await enable_push(db_session, archive.department)
    fake = FakeFeishu()
    fake.fail_send_transport(times=1, error=httpx.ConnectError)  # 连都没连上：肯定没发出去

    stats = await make_sender(shared_session_factory, fake, Clock(AT)).run()

    assert stats.as_dict() == SendStats(sent=1, retrying=1).as_dict()
    welcome = await card(shared_session_factory, archive)
    assert welcome.status == DELIVERY_PENDING


async def test_a_card_stuck_in_sending_is_marked_lost(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: ArchiveFactory,
) -> None:
    archive = await make_archive(archive_factory)
    await queue_initial(shared_session_factory, archive)
    await enable_push(db_session, archive.department)
    fake = FakeFeishu()
    clock = Clock(AT)
    sender = make_sender(shared_session_factory, fake, clock)

    async def stuck_for(minutes: int) -> None:
        """欢迎卡停在「发送中」，是 minutes 分钟前开始发的（像进程发到一半崩了）。"""
        async with shared_session_factory() as db:
            queued = await find_card_delivery_by_dedupe_key(db, welcome_key(archive.id))
            assert queued is not None
            queued.status, queued.claimed_at = DELIVERY_SENDING, AT - timedelta(minutes=minutes)
            await db.commit()

    await stuck_for(5)
    stats = await sender.run()

    # 10 分钟内可能正在发：不动它（任务卡照发）
    assert stats.as_dict() == SendStats(sent=1).as_dict()
    welcome = await card(shared_session_factory, archive)
    assert (welcome.status, welcome.claimed_at) == (DELIVERY_SENDING, AT - timedelta(minutes=5))

    await stuck_for(11)
    stats = await sender.run()

    assert stats.as_dict() == SendStats(lost=1).as_dict()
    welcome = await card(shared_session_factory, archive)
    assert (welcome.status, welcome.next_attempt_at) == (DELIVERY_LOST, None)
    assert welcome.error == card_sender.LOST_STUCK_MESSAGE
    assert fake.calls("send_message") == 1  # 结果不明的卡不重发


async def test_a_card_that_cannot_be_built_fails_visibly_without_calling_feishu(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: ArchiveFactory,
) -> None:
    archive = await make_archive(archive_factory)
    await enable_push(db_session, archive.department)
    async with shared_session_factory() as db:
        await enqueue_card(
            db,
            archive_id=archive.id,
            card_type="mystery",
            audience="employee",
            dedupe_key="mystery:1",
        )
        await db.commit()
    fake = FakeFeishu()

    stats = await make_sender(shared_session_factory, fake, Clock(AT)).run()

    # 不认识的卡片类型：不外呼，按一次失败记账；补建的欢迎卡照发
    assert stats.as_dict() == SendStats(sent=1, retrying=1, backfilled=1).as_dict()
    mystery = next(row for row in await deliveries(shared_session_factory, archive.id) if row.card_type == "mystery")
    assert (mystery.status, mystery.attempts) == (DELIVERY_PENDING, 1)
    assert "不认识的卡片类型：mystery" in (mystery.error or "")
    assert fake.calls("send_message") == 1


# ── 静默时段 ──


async def test_welcome_card_waits_out_the_quiet_hours_while_other_cards_go_at_once(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: ArchiveFactory,
) -> None:
    archive = await make_archive(archive_factory)
    await queue_initial(shared_session_factory, archive)
    await enable_push(db_session, archive.department)
    fake = FakeFeishu()
    clock = Clock(datetime(2026, 12, 7, 22, 0, tzinfo=APP_TZ))  # 晚上 22:00
    sender = make_sender(shared_session_factory, fake, clock)

    stats = await sender.run()

    assert stats.as_dict() == SendStats(sent=1, deferred=1).as_dict()
    welcome = await card(shared_session_factory, archive)
    quiet_end = datetime(2026, 12, 8, 9, 0, tzinfo=APP_TZ)
    assert (welcome.status, welcome.next_attempt_at) == (DELIVERY_PENDING, quiet_end)
    assert [message["receive_id"] for message in fake.messages.values()] == ["u_trainer"]

    clock.now = datetime(2026, 12, 8, 8, 59, tzinfo=APP_TZ)
    assert (await sender.run()).as_dict() == SendStats().as_dict()  # 差一分钟也不发

    clock.now = quiet_end

    stats = await sender.run()

    assert stats.as_dict() == SendStats(sent=1).as_dict()
    assert fake.message_id_for("u_emp") == "om2"


async def test_equal_quiet_hours_turn_the_window_off(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: ArchiveFactory,
) -> None:
    archive = await make_archive(archive_factory)
    await queue_initial(shared_session_factory, archive)
    await enable_push(db_session, archive.department, quiet=("22:00", "22:00"))
    fake = FakeFeishu()
    clock = Clock(datetime(2026, 12, 7, 22, 30, tzinfo=APP_TZ))

    stats = await make_sender(shared_session_factory, fake, clock).run()

    assert stats.as_dict() == SendStats(sent=2).as_dict()


@pytest.mark.parametrize(
    ("start", "end", "moment", "expected"),
    [
        # 跨夜：21:00–次日 09:00
        (
            dtime(21, 0),
            dtime(9, 0),
            datetime(2026, 12, 7, 21, 0, tzinfo=APP_TZ),
            datetime(2026, 12, 8, 9, 0, tzinfo=APP_TZ),
        ),
        (
            dtime(21, 0),
            dtime(9, 0),
            datetime(2026, 12, 8, 2, 30, tzinfo=APP_TZ),
            datetime(2026, 12, 8, 9, 0, tzinfo=APP_TZ),
        ),
        (
            dtime(21, 0),
            dtime(9, 0),
            datetime(2026, 12, 8, 8, 59, tzinfo=APP_TZ),
            datetime(2026, 12, 8, 9, 0, tzinfo=APP_TZ),
        ),
        (dtime(21, 0), dtime(9, 0), datetime(2026, 12, 8, 9, 0, tzinfo=APP_TZ), None),
        (dtime(21, 0), dtime(9, 0), datetime(2026, 12, 7, 20, 59, tzinfo=APP_TZ), None),
        # 同一天里的一段：12:00–14:00
        (
            dtime(12, 0),
            dtime(14, 0),
            datetime(2026, 12, 7, 13, 59, tzinfo=APP_TZ),
            datetime(2026, 12, 7, 14, 0, tzinfo=APP_TZ),
        ),
        (dtime(12, 0), dtime(14, 0), datetime(2026, 12, 7, 14, 0, tzinfo=APP_TZ), None),
        (dtime(12, 0), dtime(14, 0), datetime(2026, 12, 7, 11, 59, tzinfo=APP_TZ), None),
        # 起止相同＝不设静默时段
        (dtime(22, 0), dtime(22, 0), datetime(2026, 12, 7, 22, 30, tzinfo=APP_TZ), None),
    ],
)
def test_quiet_deadline_covers_overnight_and_same_day_windows(
    start: dtime, end: dtime, moment: datetime, expected: datetime | None
) -> None:
    assert quiet_deadline(start, end, moment) == expected


# ── 灰度名单 ──


async def test_cards_of_a_department_outside_the_gray_list_stay_queued(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: ArchiveFactory,
) -> None:
    archive = await make_archive(archive_factory)
    await queue_initial(shared_session_factory, archive)
    await enable_push(db_session, "M2TEST-别的部门")
    fake = FakeFeishu()
    sender = make_sender(shared_session_factory, fake, Clock(AT))

    stats = await sender.run()

    assert stats.as_dict() == SendStats(deferred=2).as_dict()
    assert fake.requests == []
    assert {row.status for row in await deliveries(shared_session_factory, archive.id)} == {
        DELIVERY_PENDING
    }

    # 部门回到名单里：下一轮发出
    await enable_push(db_session, archive.department)

    stats = await sender.run()

    assert stats.as_dict() == SendStats(sent=2).as_dict()


# ── 打开开关时补建欢迎卡 ──


async def test_turning_push_on_backfills_welcome_cards_for_archives_in_gray_departments(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: ArchiveFactory,
) -> None:
    old = await make_archive(archive_factory)  # 发卡功能上线前建的档：没有欢迎卡记录
    ended = await make_archive(archive_factory, status="已终止")
    outside = await make_archive(archive_factory)
    await enable_push(db_session, old.department, ended.department)
    fake = FakeFeishu()
    sender = make_sender(shared_session_factory, fake, Clock(AT))

    stats = await sender.run()

    assert stats.as_dict() == SendStats(sent=1, backfilled=1).as_dict()
    assert [message["receive_id"] for message in fake.messages.values()] == ["u_emp"]
    assert [row.card_type for row in await deliveries(shared_session_factory, old.id)] == ["welcome"]
    assert await deliveries(shared_session_factory, ended.id) == []  # 已终止的档案不补
    assert await deliveries(shared_session_factory, outside.id) == []  # 不在灰度部门

    # 补建过就不再补
    assert (await sender.run()).as_dict() == SendStats().as_dict()


# ── 没有凭证 ──


async def test_without_credentials_nothing_is_sent(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: ArchiveFactory,
) -> None:
    archive = await make_archive(archive_factory)
    await queue_initial(shared_session_factory, archive)
    await enable_push(db_session, archive.department)
    fake = FakeFeishu()

    stats = await CardSender(shared_session_factory, cards=None, clock=lambda: AT).run()

    assert "凭证" in stats.skipped_reason
    assert stats.sent == 0
    assert fake.requests == []
    assert {row.status for row in await deliveries(shared_session_factory, archive.id)} == {
        DELIVERY_PENDING
    }
