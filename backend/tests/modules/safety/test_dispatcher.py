"""调度器：一轮按固定顺序发卡、同步中转表、重试失败的回调；进程内同一时刻只跑一轮；
定时入口遇到「忙」静默跳过。"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta
from unittest.mock import patch

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.time import APP_TZ
from app.modules.safety.constants import RESP_STATUS_ROW_PENDING
from app.modules.safety.feishu.bitable_client import BitableClient
from app.modules.safety.feishu.card_client import CardClient
from app.modules.safety.feishu.cards import record_deep_link
from app.modules.safety.feishu.client import FeishuClient
from app.modules.safety.feishu.ws_client import CardCallbackEvent
from app.modules.safety.repository import (
    find_card_delivery_by_dedupe_key,
    get_archive,
    upsert_raw_settings,
)
from app.modules.safety.scheduled import run_scheduled_dispatch
from app.modules.safety.schemas import BootstrapIn
from app.modules.safety.service import dispatcher as dispatcher_module
from app.modules.safety.service.base_access import AccessStats, setup_access
from app.modules.safety.service.bitable_bootstrap import bootstrap
from app.modules.safety.service.card_events import (
    EventOutcome,
    accept_card_event,
    process_card_event,
)
from app.modules.safety.service.card_sender import CardSender, SendStats
from app.modules.safety.service.change_log import Operator
from app.modules.safety.service.config import load_settings
from app.modules.safety.service.correction_cards import CorrectionStats
from app.modules.safety.service.dispatcher import (
    DispatchAlreadyRunningError,
    Dispatcher,
    DispatchStats,
)
from app.modules.safety.service.outbox import queue_initial_cards, welcome_key
from app.modules.safety.service.repair import RepairStats
from app.modules.safety.service.transit_sync import SessionFactory, TransitStats
from app.platform.identity.models import User
from tests.modules.safety.conftest import ArchiveFactory, unique_tag
from tests.modules.safety.fake_bitable import FakeBitable
from tests.modules.safety.fake_feishu import FakeFeishu
from tests.modules.safety.test_card_events import (
    V2_CALLBACK,
    RecordingProcessor,
    pk,
    stored_events,
)
from tests.modules.safety.test_resp_access import scheme_ready
from tests.modules.safety.test_resp_flow import make_task_with_signatures, make_template
from tests.modules.safety.test_transit_sync import fake_feishu_client, ts

#: 一条回调在 FAILED_AT 处理失败；退避 1 分钟后到期
FAILED_AT = datetime(2026, 12, 7, 10, 0, tzinfo=APP_TZ)
DUE_AT = FAILED_AT + timedelta(minutes=2)


async def seed_failed_event(sessions: SessionFactory) -> None:
    """造一条处理失败、等待退避的收件箱事件。"""
    event = CardCallbackEvent.parse(V2_CALLBACK)
    assert event is not None
    event_pk = pk(await accept_card_event(sessions, event))
    await process_card_event(
        sessions,
        event_pk,
        processor=RecordingProcessor(fail_times=99),
        clock=lambda: FAILED_AT,
    )


class StubSender:
    """替身发卡器：返回给定的统计。"""

    def __init__(self, stats: SendStats | None = None) -> None:
        self.stats = stats or SendStats()

    async def run(self) -> SendStats:
        return self.stats


def idle_transit() -> BitableClient:
    """连着空假飞书的多维表格客户端：中转表没配置时一次请求都不发。"""
    return BitableClient(fake_feishu_client(FakeFeishu()))


class BlockingProcessor:
    """进去后卡住，直到测试放行。"""

    def __init__(self) -> None:
        self.entered = asyncio.Event()
        self.release = asyncio.Event()

    async def __call__(self, sessions: SessionFactory, event: CardCallbackEvent) -> EventOutcome:
        self.entered.set()
        await self.release.wait()
        return EventOutcome.done()


# ── 重试回调 ──


async def test_round_retries_failed_events_whose_backoff_has_elapsed(
    shared_session_factory: SessionFactory,
) -> None:
    sessions = shared_session_factory
    processor = RecordingProcessor(fail_times=1)
    event = CardCallbackEvent.parse(V2_CALLBACK)
    assert event is not None
    event_pk = pk(await accept_card_event(sessions, event))
    await process_card_event(sessions, event_pk, processor=processor, clock=lambda: FAILED_AT)

    # 退避没到：这一轮没有可重试的
    early = Dispatcher(
        sessions,
        processor=processor,
        sender=StubSender(),
        transit=idle_transit(),
        clock=lambda: FAILED_AT + timedelta(seconds=30),
    )
    assert (await early.run()).events_retried == 0

    # 到点了：重试一次就成功
    due = Dispatcher(
        sessions,
        processor=processor,
        sender=StubSender(),
        transit=idle_transit(),
        clock=lambda: DUE_AT,
    )
    stats = await due.run()

    assert stats.events_retried == 1
    assert stats.anything_done() is True
    rows = await stored_events(sessions)
    assert rows[0]["status"] == "done"
    assert rows[0]["attempts"] == 2
    assert due.running is False


# ── 一轮的顺序与统计 ──


async def test_a_round_sends_cards_then_syncs_the_transit_table_then_retries_callbacks(
    shared_session_factory: SessionFactory,
) -> None:
    sessions = shared_session_factory
    calls: list[str] = []
    await seed_failed_event(sessions)

    class OrderingProcessor(RecordingProcessor):
        async def __call__(
            self, sessions: SessionFactory, event: CardCallbackEvent
        ) -> EventOutcome:
            calls.append("retry")
            return await super().__call__(sessions, event)

    class OrderingSender(StubSender):
        async def run(self) -> SendStats:
            calls.append("send")
            return SendStats(
                sent=2, unreachable=1, retrying=1, lost=1, deferred=3, backfilled=1
            )

    async def ordering_sync(
        sessions: SessionFactory, *, client: BitableClient | None = None
    ) -> TransitStats:
        calls.append("transit")
        return TransitStats(synced=4, failed=1, breaker_tripped=True)

    async def ordering_access(
        sessions: SessionFactory, *, client: BitableClient | None = None
    ) -> AccessStats:
        calls.append("access")
        return AccessStats(granted=2, failed=1, exhausted=1)

    async def ordering_repair(sessions: SessionFactory, *, limit: int = 0) -> RepairStats:
        calls.append("repair")
        return RepairStats(repaired=3)

    async def ordering_corrections(
        sessions: SessionFactory, *, limit: int = 0
    ) -> CorrectionStats:
        calls.append("corrections")
        return CorrectionStats(queued=2)

    with (
        patch.object(dispatcher_module, "sync_pending", ordering_sync),
        patch.object(dispatcher_module, "grant_pending_access", ordering_access),
        patch.object(dispatcher_module, "repair_pending", ordering_repair),
        patch.object(dispatcher_module, "queue_correction_cards", ordering_corrections),
    ):
        stats = await Dispatcher(
            sessions, processor=OrderingProcessor(), sender=OrderingSender(), clock=lambda: DUE_AT
        ).run()

    assert calls == [
        "repair",
        "access",
        "send",
        "corrections",
        "transit",
        "retry",
    ]  # 建签字行/取分没被替身监听：取分整步跳过（未配 ApiKey）、签字行无待建记录
    assert stats.as_dict() == {
        "events_retried": 1,
        "archives_repaired": 3,
        "levels_promoted": 0,
        "cards_sent": 2,
        "cards_unreachable": 1,
        "cards_retrying": 1,
        "cards_failed": 0,
        "cards_lost": 1,
        "cards_deferred": 3,
        "welcome_backfilled": 1,
        "correction_cards": 2,
        "skipped_reason": "",
        "access_granted": 2,
        "access_failed": 1,
        "access_exhausted": 1,
        "transit_synced": 4,
        "transit_failed": 1,
        "transit_breaker_tripped": True,
        "exam_papers_pulled": 0,
        "exam_scored": 0,
        "exam_passed": 0,
        "exam_failed": 0,
        "exam_fetch_errors": 0,
        "exam_fetch_skipped_reason": "问卷星未配置 ApiKey，跳过取分",
        "exam_retakes_scheduled": 0,
        "sign_points_opened": 0,
        "sign_rows_built": 0,
        "sign_cards_queued": 0,
        "sign_failed": 0,
        "sign_exhausted": 0,
        "sign_breaker_tripped": False,
        "sign_checked": 0,
        "sign_captured": 0,
        "sign_returned": 0,
        "sign_mismatched": 0,
        "sign_levels_completed": 0,
        "sign_work_certs_signed": 0,
        "sign_errors": 0,
        "sign_capture_breaker": False,
        "sign_watch_date_updates": 0,
        "sign_watch_mismatches": 0,
        "resp_rows_built": 0,
        "resp_cards_queued": 0,
        "resp_failed": 0,
        "resp_exhausted": 0,
        "resp_breaker_tripped": False,
        "resp_checked": 0,
        "resp_captured": 0,
        "resp_returned": 0,
        "resp_mismatched": 0,
        "resp_errors": 0,
        "resp_capture_breaker": False,
        "resp_frozen": 0,
        "resp_freeze_failed": 0,
        "resp_reminded": 0,
        "resp_annual_created": 0,
        "resp_annual_notified": 0,
    }


async def test_a_broken_step_does_not_stop_the_rest_of_the_round(
    shared_session_factory: SessionFactory,
) -> None:
    sessions = shared_session_factory
    await seed_failed_event(sessions)

    class BrokenSender:
        async def run(self) -> SendStats:
            raise RuntimeError("发卡器坏了")

    stats = await Dispatcher(
        sessions,
        processor=RecordingProcessor(),
        sender=BrokenSender(),
        transit=idle_transit(),
        clock=lambda: DUE_AT,
    ).run()

    assert stats.events_retried == 1  # 发卡出错，后面的同步与重试照跑


def test_nothing_happening_is_not_reported_as_activity() -> None:
    assert DispatchStats().anything_done() is False
    assert DispatchStats(skipped_reason="推送开关未打开").anything_done() is False
    assert DispatchStats(cards_deferred=1).anything_done() is True


# ── 回调处理完立刻触发一轮 ──


class CountingSender(StubSender):
    def __init__(self) -> None:
        self.runs = 0

    async def run(self) -> SendStats:
        self.runs += 1
        return SendStats()


async def test_kick_runs_a_round_right_away(shared_session_factory: SessionFactory) -> None:
    sender = CountingSender()
    dispatcher = Dispatcher(
        shared_session_factory,
        processor=RecordingProcessor(),
        sender=sender,
        transit=idle_transit(),
    )

    dispatcher.kick()

    assert sender.runs == 0  # 异步：调用立刻返回
    await asyncio.wait_for(dispatcher.wait_kicked(), timeout=2)
    assert sender.runs == 1
    assert dispatcher.running is False


async def test_kick_during_a_round_waits_for_it_and_runs_only_once(
    shared_session_factory: SessionFactory,
) -> None:
    sessions = shared_session_factory
    await seed_failed_event(sessions)
    blocking = BlockingProcessor()
    sender = CountingSender()
    dispatcher = Dispatcher(
        sessions, processor=blocking, sender=sender, transit=idle_transit(), clock=lambda: DUE_AT
    )
    current = asyncio.create_task(dispatcher.run())
    await asyncio.wait_for(blocking.entered.wait(), timeout=2)

    dispatcher.kick()
    dispatcher.kick()  # 已经排着了，不重复排
    await asyncio.sleep(0.02)
    assert sender.runs == 1  # 只有正在跑的那一轮，触发的那轮在等

    blocking.release.set()
    await asyncio.wait_for(current, timeout=2)
    await asyncio.wait_for(dispatcher.wait_kicked(), timeout=2)

    assert sender.runs == 2


# ── 同一时刻只跑一轮 ──


async def test_only_one_round_runs_at_a_time(shared_session_factory: SessionFactory) -> None:
    sessions = shared_session_factory
    await seed_failed_event(sessions)
    blocking = BlockingProcessor()
    dispatcher = Dispatcher(
        sessions,
        processor=blocking,
        sender=StubSender(),
        transit=idle_transit(),
        clock=lambda: DUE_AT,
    )

    first: asyncio.Task[DispatchStats] = asyncio.create_task(dispatcher.run())
    await asyncio.wait_for(blocking.entered.wait(), timeout=2)

    assert dispatcher.running is True
    with pytest.raises(DispatchAlreadyRunningError):
        await dispatcher.run()

    blocking.release.set()
    assert (await asyncio.wait_for(first, timeout=2)).events_retried == 1
    assert dispatcher.running is False


# ── 端到端：任务卡送达，同一轮里中转表跟上 ──


async def test_a_delivered_task_card_reaches_the_transit_table_in_the_same_round(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: ArchiveFactory,
) -> None:
    fake = FakeFeishu()
    feishu = FeishuClient(
        app_id="cli_test", app_secret="s", http=httpx.AsyncClient(transport=fake.transport())
    )
    await bootstrap(
        db_session,
        payload=BootstrapIn(create_base=True),
        operator=Operator.system(),
        client=BitableClient(feishu),
    )
    archive = await archive_factory(
        tag=unique_tag()[:6],
        suffix="01",
        extra={
            "feishu_user_id": "u_emp",
            "company_trainer_name": "许垚鹏",
            "company_trainer_feishu_user_id": "u_trainer",
        },
    )
    async with shared_session_factory() as db:
        await queue_initial_cards(db, archive)
        await upsert_raw_settings(
            db,
            {
                "push.enabled": "true",
                "archive.gray_departments": json.dumps([archive.department], ensure_ascii=False),
            },
        )
        await db.commit()
    at = datetime(2026, 12, 7, 14, 0, tzinfo=APP_TZ)
    async with shared_session_factory() as db:
        # 入队时间按应用时钟写；这里把时钟固定在 at，就把欢迎卡的入队时间也摆到 at 附近
        welcome = await find_card_delivery_by_dedupe_key(db, welcome_key(archive.id))
        assert welcome is not None
        welcome.created_at = at - timedelta(minutes=1)
        await db.commit()
    dispatcher = Dispatcher(
        shared_session_factory,
        processor=RecordingProcessor(),
        sender=CardSender(shared_session_factory, cards=CardClient(feishu), clock=lambda: at),
        transit=BitableClient(feishu),
        clock=lambda: at,
    )

    first = await dispatcher.run()

    # 任务卡发出、级次推进，同一轮里中转表跟上；欢迎卡等人员档案那一行建好
    assert (
        first.cards_sent,
        first.cards_deferred,
        first.transit_synced,
        first.transit_failed,
    ) == (1, 1, 1, 0)
    settings = await load_settings(db_session)
    person_rows = [
        fields
        for fields in fake.tables[settings.bitable_table_ids["person"]]["records"].values()
        if fields.get("档案编号") == archive.archive_no
    ]
    assert person_rows == [
        {
            "档案编号": archive.archive_no,
            "姓名": archive.name,
            "部门": archive.department,
            "岗位": "萃取操作工",
            "入职日期": ts(archive.hire_date),
            "当前级次": "公司级",
            "总状态": "待启动",
            "公司级状态": "待启动",
            "公司级培训师": "许垚鹏",
            "部门级状态": "待启动",
            "班组级状态": "待启动",
            "待办提示": "等公司级培训任务卡送达",
        }
    ]
    async with shared_session_factory() as db:
        row = await get_archive(db, archive.id)
    assert row is not None
    assert row.transit_synced_at is not None  # 同步过，且不再欠着
    assert row.transit_dirty_at is None

    # 下一轮：欢迎卡带上「查看我的档案」发出
    second = await dispatcher.run()

    assert (second.cards_sent, second.transit_synced, second.transit_failed) == (1, 0, 0)
    sent = fake.sent_cards("u_emp")
    assert len(sent) == 1
    link = record_deep_link(
        settings.bitable_app_token,
        settings.bitable_table_ids["person"],
        row.transit_progress_record_id or "",
    )
    assert link in json.dumps(sent[0], ensure_ascii=False)


# ── 端到端：做了权限初始化的档案，先授权、同一轮里欢迎卡带上链接发出 ──


async def test_access_is_granted_before_the_cards_go_out_so_the_welcome_card_links(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: ArchiveFactory,
) -> None:
    fake = FakeFeishu()
    feishu = FeishuClient(
        app_id="cli_test", app_secret="s", http=httpx.AsyncClient(transport=fake.transport())
    )
    bitable = BitableClient(feishu)
    await bootstrap(
        db_session,
        payload=BootstrapIn(create_base=True),
        operator=Operator.system(),
        client=bitable,
    )
    await setup_access(db_session, bitable, operator=Operator.system())
    archive = await archive_factory(
        tag=unique_tag()[:6],
        suffix="01",
        extra={
            "feishu_user_id": "u_emp",
            "company_trainer_name": "许垚鹏",
            "company_trainer_feishu_user_id": "u_trainer",
        },
    )
    async with shared_session_factory() as db:
        await queue_initial_cards(db, archive)
        await upsert_raw_settings(
            db,
            {
                "push.enabled": "true",
                "archive.gray_departments": json.dumps([archive.department], ensure_ascii=False),
            },
        )
        await db.commit()
    at = datetime(2026, 12, 7, 14, 0, tzinfo=APP_TZ)
    async with shared_session_factory() as db:
        welcome = await find_card_delivery_by_dedupe_key(db, welcome_key(archive.id))
        assert welcome is not None
        welcome.created_at = at - timedelta(minutes=1)
        await db.commit()
    dispatcher = Dispatcher(
        shared_session_factory,
        processor=RecordingProcessor(),
        sender=CardSender(shared_session_factory, cards=CardClient(feishu), clock=lambda: at),
        transit=bitable,
        access=bitable,
        clock=lambda: at,
    )

    # 第一轮：中转表里还没有这一行，授不了权；任务卡照发，中转表跟上
    first = await dispatcher.run()

    assert (first.access_granted, first.cards_sent, first.cards_deferred, first.transit_synced) == (
        0,
        1,
        1,
        1,
    )

    # 第二轮：先给本人授权，欢迎卡随后带上链接发出
    second = await dispatcher.run()

    assert (second.access_granted, second.access_failed, second.cards_sent) == (1, 0, 1)
    settings = await load_settings(db_session)
    assert fake.collaborators(settings.bitable_app_token) == {"u_emp": "view"}
    assert fake.role_members(settings.bitable_app_token, settings.employee_role_id) == ["u_emp"]
    async with shared_session_factory() as db:
        row = await get_archive(db, archive.id)
    assert row is not None
    record_id = row.transit_progress_record_id or ""
    record = fake.tables[settings.bitable_table_ids["person"]]["records"][record_id]
    assert record["员工"] == [{"id": "u_emp"}]
    sent = fake.sent_cards("u_emp")
    assert len(sent) == 1
    link = record_deep_link(settings.bitable_app_token, settings.bitable_table_ids["person"], record_id)
    assert link in json.dumps(sent[0], ensure_ascii=False)


# ── 责任书建行步骤：resp_enabled 门控 ──


async def test_resp_step_stays_idle_until_the_switch_turns_on(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    operator: User,
) -> None:
    """resp_enabled 关着时责任书建行步骤空转；打开后同一轮把行建出来、卡排进队列。"""
    fake = FakeBitable()
    client, _ = await scheme_ready(db_session, fake)
    template = await make_template(db_session, operator)
    _task, signatures = await make_task_with_signatures(
        db_session, template, operator, users=("u_emp",)
    )
    dispatcher = Dispatcher(
        shared_session_factory,
        processor=RecordingProcessor(),
        sender=StubSender(),
        transit=idle_transit(),
        resp=client,
        clock=lambda: DUE_AT,
    )

    off = await dispatcher.run()

    assert (off.resp_rows_built, off.resp_cards_queued, off.resp_failed) == (0, 0, 0)
    assert fake.calls("upload_media") == 0  # 开关关着：一个请求都不发
    await db_session.refresh(signatures[0])
    assert signatures[0].status == RESP_STATUS_ROW_PENDING

    await upsert_raw_settings(db_session, {"resp.enabled": "true"})
    on = await dispatcher.run()

    assert (on.resp_rows_built, on.resp_cards_queued) == (1, 1)


# ── 定时入口 ──


class BusyRunner:
    async def run(self) -> DispatchStats:
        raise DispatchAlreadyRunningError("上一轮还在跑")


class BrokenRunner:
    async def run(self) -> DispatchStats:
        raise RuntimeError("数据库连不上")


async def test_scheduled_dispatch_skips_the_round_quietly_while_another_is_running() -> None:
    await run_scheduled_dispatch(BusyRunner())


async def test_scheduled_dispatch_propagates_real_failures() -> None:
    with pytest.raises(RuntimeError, match="数据库连不上"):
        await run_scheduled_dispatch(BrokenRunner())


async def test_a_wenjuanxing_outage_does_not_stop_the_round(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """问卷星连不上：取分一步记错不崩，发卡与同步照常（M3 规格「必须覆盖」项）。"""
    import httpx

    from app.modules.safety.service import exam_config
    from app.modules.safety.wenjuanxing.client import WenjuanxingClient
    from tests.modules.safety.fake_wenjuanxing import FakeWenjuanxing

    async def _no_sleep(_seconds: float) -> None:
        return None

    fake = FakeWenjuanxing()
    fake.transport_errors = [httpx.ReadTimeout, httpx.ReadTimeout, httpx.ReadTimeout]
    monkeypatch.setattr(
        exam_config,
        "open_wjx_client",
        lambda: WenjuanxingClient(
            "test-key",
            http=httpx.AsyncClient(transport=fake.transport()),
            sleeper=_no_sleep,
        ),
    )
    await upsert_raw_settings(
        db_session,
        {
            "exam.company_enabled": "true",
            "exam.company_paper": json.dumps(
                {
                    "vid": "402606389",
                    "url": "https://www.wjx.cn/vm/wettNqL.aspx",
                    "title": "M3_测试卷_可删",
                    "question_count": 3,
                    "total_score": 100.0,
                },
                ensure_ascii=False,
            ),
        },
    )

    stats = await Dispatcher(
        shared_session_factory,
        sender=StubSender(SendStats(sent=1)),
        transit=idle_transit(),
        clock=lambda: DUE_AT,
    ).run()

    assert stats.exam_fetch_errors == 1  # 取分一步记失败
    assert stats.exam_papers_pulled == 0 and stats.exam_scored == 0
    assert stats.cards_sent == 1  # 发卡没受影响
    assert stats.exam_retakes_scheduled == 0  # 补考调度也没受影响
