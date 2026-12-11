"""取分与合格放行（M3，04 卡）：按卷增量拉答卷、token 对号落分，合格自动放行。

外部行为：水位只前进；非平台发起的答卷（直接访问/空 token）与对不上场次的答卷
忽略、水位照常越过；同一份答卷（同一 jid）重复处理不重复推进；合格——级次完成、
放行下一级、成绩卡、邀请卡原地变「已作答」；不合格——级次停「待补考」、成绩卡；
总数与答卷数对不上时重试一次，仍异常本轮放弃且水位不动；客户端未配置整步跳过。
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from typing import Any

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.safety import repository
from app.modules.safety.constants import LEVEL_PENDING_RETAKE, LEVEL_PENDING_SIGN
from app.modules.safety.feishu.card_client import CardClient
from app.modules.safety.feishu.client import FeishuClient
from app.modules.safety.service import exam_config, exam_fetch
from app.modules.safety.service.progress import todo_hint
from app.modules.safety.service.transit_sync import SessionFactory
from app.modules.safety.wenjuanxing.client import WenjuanxingClient
from tests.modules.safety.fake_feishu import FakeFeishu
from tests.modules.safety.fake_wenjuanxing import FakeWenjuanxing
from tests.modules.safety.test_advance_flow import delivery_of
from tests.modules.safety.test_card_actions_flow import (
    card_types,
    last_update,
    text_of,
)
from tests.modules.safety.test_card_sender import (
    AT,
    Clock,
    make_sender,
)
from tests.modules.safety.test_card_sender import deliveries as list_deliveries
from tests.modules.safety.test_exam_gate import (
    exam_session_of,
    gated_scene,
)

VID = "402606389"


async def _no_sleep(_seconds: float) -> None:
    return None


def make_wjx_client(fake: FakeWenjuanxing) -> WenjuanxingClient:
    return WenjuanxingClient(
        "test-key", http=httpx.AsyncClient(transport=fake.transport()), sleeper=_no_sleep
    )


def make_cards(fake: FakeFeishu) -> CardClient:
    return CardClient(
        FeishuClient(
            app_id="cli_test",
            app_secret="s",
            http=httpx.AsyncClient(transport=fake.transport()),
        )
    )


@pytest.fixture
def patch_wjx(monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeWenjuanxing]:
    """取分流程的问卷星客户端换成连着假件的。"""
    fake = FakeWenjuanxing()
    monkeypatch.setattr(exam_config, "open_wjx_client", lambda: make_wjx_client(fake))
    yield fake


async def delivered_scene(
    db_session: AsyncSession,
    sessions: SessionFactory,
    patch_cards: Any,
    archive_factory: Any,
) -> Any:
    """闸门已触发、邀请卡已送达（级次「待成绩回流」）的场景。"""
    sc = await gated_scene(db_session, sessions, patch_cards, archive_factory)
    sender = make_sender(sessions, sc.fake, Clock(AT))
    await sender.run()
    return sc


def make_fetcher(
    sessions: SessionFactory,
    fake_wjx: FakeWenjuanxing,
    fake_feishu: FakeFeishu,
) -> exam_fetch.ScoreFetcher:
    return exam_fetch.ScoreFetcher(
        sessions,
        client=make_wjx_client(fake_wjx),
        cards=make_cards(fake_feishu),
        clock=Clock(AT),
    )


async def watermark_of(db_session: AsyncSession) -> int:
    settings_kv = await repository.load_raw_settings(db_session)
    return int(settings_kv.get(f"exam_pull.watermark:{VID}", "0"))


async def logs_of(sessions: SessionFactory, archive_id: Any) -> list[Any]:
    from tests.modules.safety.test_card_sender import change_logs

    return await change_logs(sessions, archive_id)


# ── 合格 ──


async def test_pass_score_releases_next_level(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
    patch_cards: Any,
) -> None:
    sc = await delivered_scene(
        db_session, shared_session_factory, patch_cards, archive_factory
    )
    session = await exam_session_of(shared_session_factory, sc.archive.id)
    fake = FakeWenjuanxing()
    fake.add_answer(
        VID,
        source_detail=session.token,
        score=85.0,
        submit_time="2026-12-08 09:30:00",
    )
    fetcher = make_fetcher(shared_session_factory, fake, sc.fake)

    stats = await fetcher.run()

    assert stats.scored == 1 and stats.passed == 1
    fetched = await exam_session_of(shared_session_factory, sc.archive.id)
    assert fetched.status == "已取分"
    assert fetched.score == 85.0 and fetched.result == "合格"
    assert fetched.wjx_jid is not None and fetched.wjx_index == 1
    assert fetched.submitted_at is not None
    assert fetched.submitted_at.utcoffset() is not None  # 带时区
    assert fetched.fetched_at is not None

    # 合格：本级完成、放行下一级
    from app.modules.safety.repository import get_archive, list_level_progress
    from app.modules.safety.service.progress import level_row

    async with shared_session_factory() as db:
        levels = await list_level_progress(db, sc.archive.id)
        archive = await get_archive(db, sc.archive.id)
    row = level_row(levels, "company")
    # M4 签字闸门：合格停「待签字」，完成日挪到签齐那天（放行在 06 卡）
    assert row is not None and row.level_status == LEVEL_PENDING_SIGN
    assert row.level_completed_date is None
    assert archive is not None and archive.current_level == "company"  # 不放行
    assert await card_types(sc) == [
        "welcome",
        "task",
        "task",
        "notice",
        "exam_invite",
        "exam_result",
    ]

    # 留痕：取分、进签字闸门都在
    logs = await logs_of(shared_session_factory, sc.archive.id)
    assert any(log[0] == "exam_session" and "85" in (log[3] or "") for log in logs)
    assert any(log[1] == "level_status" and log[3] == LEVEL_PENDING_SIGN for log in logs)

    # 成绩卡（合格文案）
    result_card = await delivery_of(sc, "exam_result", "company")
    assert "85" in json.dumps(result_card.payload, ensure_ascii=False)

    # 邀请卡原地变「已作答」，不再有跳转按钮
    invite = await delivery_of(sc, "exam_invite", "company")
    assert invite.message_id is not None
    updated = text_of(last_update(sc.fake, invite.message_id))
    assert "已作答" in updated

    # 水位推到 1；再跑一轮没有新答卷、不重复推进
    async with shared_session_factory() as db:
        assert await watermark_of(db) == 1
    before = len(await list_deliveries(shared_session_factory, sc.archive.id))
    await fetcher.run()
    assert len(await list_deliveries(shared_session_factory, sc.archive.id)) == before
    fetched2 = await exam_session_of(shared_session_factory, sc.archive.id)
    assert fetched2.result == "合格"


async def test_pass_score_full_chain_transit_marked(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
    patch_cards: Any,
) -> None:
    sc = await delivered_scene(
        db_session, shared_session_factory, patch_cards, archive_factory
    )
    session = await exam_session_of(shared_session_factory, sc.archive.id)
    fake = FakeWenjuanxing()
    fake.add_answer(VID, source_detail=session.token, score=100.0)
    fetcher = make_fetcher(shared_session_factory, fake, sc.fake)
    await fetcher.run()

    async with shared_session_factory() as db:
        archive = await repository.get_archive(db, sc.archive.id)
        assert archive is not None
        assert archive.transit_dirty_at is not None  # 中转表待更新已标记


# ── 忽略与幂等 ──


async def test_non_platform_answers_are_ignored_and_watermark_moves(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
    patch_cards: Any,
) -> None:
    sc = await delivered_scene(
        db_session, shared_session_factory, patch_cards, archive_factory
    )
    session = await exam_session_of(shared_session_factory, sc.archive.id)
    fake = FakeWenjuanxing()
    fake.add_answer(VID, source="直接访问", source_detail="", score=99.0)
    fake.add_answer(VID, source_detail="TOK-别人的", score=99.0)
    fake.add_answer(VID, source_detail=session.token, score=66.0)
    fetcher = make_fetcher(shared_session_factory, fake, sc.fake)

    stats = await fetcher.run()

    assert stats.ignored == 2
    fetched = await exam_session_of(shared_session_factory, sc.archive.id)
    assert fetched.score == 66.0
    async with shared_session_factory() as db:
        assert await watermark_of(db) == 3  # 无主答卷也被越过，不再回来


async def test_rolled_back_watermark_does_not_score_twice(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
    patch_cards: Any,
) -> None:
    sc = await delivered_scene(
        db_session, shared_session_factory, patch_cards, archive_factory
    )
    session = await exam_session_of(shared_session_factory, sc.archive.id)
    fake = FakeWenjuanxing()
    fake.add_answer(VID, source_detail=session.token, score=85.0)
    fetcher = make_fetcher(shared_session_factory, fake, sc.fake)
    await fetcher.run()

    # 水位被回退（模拟异常恢复），同一份答卷重新拉到：场次已取过分，幂等跳过
    async with shared_session_factory() as db:
        await repository.save_pull_watermark(db, VID, 0)
        await db.commit()
    logs_before = await logs_of(shared_session_factory, sc.archive.id)
    await fetcher.run()

    fetched = await exam_session_of(shared_session_factory, sc.archive.id)
    assert fetched.score == 85.0
    assert len(await logs_of(shared_session_factory, sc.archive.id)) == len(logs_before)
    assert (await card_types(sc)).count("exam_result") == 1


# ── 不合格 ──


async def test_failed_score_holds_level_for_retake(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
    patch_cards: Any,
) -> None:
    sc = await delivered_scene(
        db_session, shared_session_factory, patch_cards, archive_factory
    )
    session = await exam_session_of(shared_session_factory, sc.archive.id)
    fake = FakeWenjuanxing()
    fake.add_answer(VID, source_detail=session.token, score=40.0)
    fetcher = make_fetcher(shared_session_factory, fake, sc.fake)

    stats = await fetcher.run()

    assert stats.scored == 1 and stats.failed == 1 and stats.passed == 0
    fetched = await exam_session_of(shared_session_factory, sc.archive.id)
    assert fetched.result == "不合格"
    from app.modules.safety.repository import get_archive, list_level_progress
    from app.modules.safety.service.progress import level_row

    async with shared_session_factory() as db:
        levels = await list_level_progress(db, sc.archive.id)
        archive = await get_archive(db, sc.archive.id)
    row = level_row(levels, "company")
    assert row is not None and row.level_status == LEVEL_PENDING_RETAKE
    assert archive is not None and archive.current_level == "company"  # 没放行
    assert (await card_types(sc)).count("task") == 2  # 部门级只有确认时级联的那张卡
    assert todo_hint(archive, levels) == "等补考冷却结束，自动安排补考"

    result_card = await delivery_of(sc, "exam_result", "company")
    assert "40" in json.dumps(result_card.payload, ensure_ascii=False)


# ── 一致性 ──


async def test_inconsistent_reply_is_retried_then_scored(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
    patch_cards: Any,
) -> None:
    sc = await delivered_scene(
        db_session, shared_session_factory, patch_cards, archive_factory
    )
    session = await exam_session_of(shared_session_factory, sc.archive.id)
    fake = FakeWenjuanxing()
    fake.add_answer(VID, source_detail=session.token, score=90.0)
    fake.malformed_queue = 1  # 第一次返回 total_count=1 而 answers 空（M0 坑）
    fetcher = make_fetcher(shared_session_factory, fake, sc.fake)

    stats = await fetcher.run()

    assert stats.retries == 1 and stats.scored == 1
    fetched = await exam_session_of(shared_session_factory, sc.archive.id)
    assert fetched.result == "合格"


async def test_persistently_inconsistent_round_is_skipped_without_watermark(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
    patch_cards: Any,
) -> None:
    sc = await delivered_scene(
        db_session, shared_session_factory, patch_cards, archive_factory
    )
    fake = FakeWenjuanxing()
    fake.malformed_queue = 2  # 重试后仍然对不上
    fetcher = make_fetcher(shared_session_factory, fake, sc.fake)

    stats = await fetcher.run()

    assert stats.scored == 0 and stats.errors == 1
    assert stats.retries == 1
    async with shared_session_factory() as db:
        assert await watermark_of(db) == 0  # 水位不动，下轮重拉


async def test_fetcher_without_client_skips(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
    patch_cards: Any,
) -> None:
    await delivered_scene(
        db_session, shared_session_factory, patch_cards, archive_factory
    )
    fetcher = exam_fetch.ScoreFetcher(
        shared_session_factory, client=None, clock=Clock(AT)
    )

    stats = await fetcher.run()

    assert stats.scored == 0
    assert "未配置" in (stats.skipped_reason or "")


async def test_a_stale_session_cannot_double_score(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
    patch_cards: Any,
) -> None:
    """多进程落分的守门：手里的场次对象是落分前的旧值，库里已被另一进程落过分
    ——条件更新（wjx_jid 为空才写）拦住，不二次落分、不发第二张成绩卡。"""
    from decimal import Decimal

    from app.modules.safety.constants import Level
    from app.modules.safety.service.config import load_settings
    from app.modules.safety.wenjuanxing.client import WjxAnswer

    sc = await delivered_scene(
        db_session, shared_session_factory, patch_cards, archive_factory
    )
    session = await exam_session_of(shared_session_factory, sc.archive.id)
    fake = FakeWenjuanxing()
    fake.add_answer(
        VID, source_detail=session.token, score=85.0, submit_time="2026-12-08 09:30:00"
    )
    stats = await make_fetcher(shared_session_factory, fake, sc.fake).run()
    fetcher = make_fetcher(shared_session_factory, fake, sc.fake)
    assert stats.scored == 1
    fetched = await exam_session_of(shared_session_factory, sc.archive.id)
    assert fetched.score == 85
    cards_before = await list_deliveries(shared_session_factory, sc.archive.id)

    # 手里的是落分前的旧对象（从回滚会话取出来再摘掉，模仿「读到旧值」）
    stale = await repository.find_exam_session_by_token(db_session, session.token)
    assert stale is not None
    db_session.expunge(stale)
    stale.wjx_jid = None
    stale.score = None
    stale.result = None

    stats2 = exam_fetch.FetchStats()
    async with shared_session_factory() as db:
        await fetcher._score_session(
            db,
            session=stale,
            level=Level.COMPANY,
            settings=await load_settings(db),
            score=Decimal("99"),
            answer=WjxAnswer(
                jid=1,
                index=2,
                submit_time="2026-12-08 09:30:00",
                answer_seconds=None,
                source="自定义链接",
                source_detail=session.token,
                answerer="guest",
                score=99.0,
                total_score=None,
            ),
            stats=stats2,
        )
        await db.commit()

    still = await exam_session_of(shared_session_factory, sc.archive.id)
    assert still.score == 85  # 库里的成绩没有被旧对象覆盖
    assert stats2.scored == 0  # 没有二次推进
    cards_after = await list_deliveries(shared_session_factory, sc.archive.id)
    assert len(cards_after) == len(cards_before)  # 没有发第二张成绩卡
