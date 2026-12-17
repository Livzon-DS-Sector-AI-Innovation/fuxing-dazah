"""更正「重开考试」：待成绩回流的死局解法（token 已消耗、问卷星取不到分）。

复现：邀请已送达（级次「待成绩回流」），员工作答把一次性 token 用掉，问卷星返回的
答卷却没有分数——取分只告警跳过、``wjx_jid`` 不落，这一级永远停在「待成绩回流」：
重发邀请还是同一个用过的 token，重置补考又只认「待补考＋已取分」。重开考试＝作废
这一场（状态「已作废」、留痕）、新开一场（新 token）并推邀请卡；归档后拒绝。

外部行为经服务函数与 HTTP 接口观察：真实库＋回滚事务。
"""

from __future__ import annotations

import uuid
from datetime import timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.safety import repository
from app.modules.safety.constants import (
    CARD_EXAM_INVITE,
    DELIVERY_PENDING,
    DELIVERY_SENT,
    DELIVERY_SUPERSEDED,
    EXAM_PENDING_ANSWER,
    EXAM_SCORED,
    EXAM_VOIDED,
    LEVEL_PENDING_RESULT,
    LEVEL_PENDING_RETAKE,
    LEVEL_PENDING_SIGN,
)
from app.modules.safety.models import TrainingArchive
from app.modules.safety.schemas import ArchiveCorrectionIn
from app.modules.safety.service import corrections, exam_flow
from app.modules.safety.service.change_log import Operator
from app.modules.safety.service.outbox import exam_invite_key
from app.modules.safety.service.transit_sync import SessionFactory
from tests.modules.safety.fake_wenjuanxing import FakeWenjuanxing
from tests.modules.safety.test_card_sender import (
    AT,
    Clock,
    change_logs,
    make_sender,
)
from tests.modules.safety.test_card_sender import deliveries as list_deliveries
from tests.modules.safety.test_exam_fetch import (
    VID,
    delivered_scene,
    make_fetcher,
)
from tests.modules.safety.test_exam_gate import gated_scene
from tests.modules.safety.test_exam_retake import failed_scene


async def sessions_of(
    sessions: SessionFactory, archive_id: uuid.UUID, level_code: str = "company"
) -> list[Any]:
    async with sessions() as db:
        return await repository.list_exam_sessions(db, archive_id, level_code=level_code)


async def stuck_scene(
    db_session: AsyncSession,
    sessions: SessionFactory,
    patch_cards: Any,
    archive_factory: Any,
) -> Any:
    """死局场景：邀请已送达、员工作答了但答卷没有分数（token 已消耗）。"""
    sc = await delivered_scene(
        db_session, sessions, patch_cards, archive_factory
    )
    first = (await sessions_of(sessions, sc.archive.id))[-1]
    fake = FakeWenjuanxing()
    fake.add_answer(VID, source_detail=first.token, score=None)  # type: ignore[arg-type]
    stats = await make_fetcher(sessions, fake, sc.fake).run()
    assert stats.errors == 1 and stats.scored == 0  # 没分数：告警跳过
    latest = (await sessions_of(sessions, sc.archive.id))[-1]
    assert latest.id == first.id
    assert latest.status == EXAM_PENDING_ANSWER and latest.wjx_jid is None
    from app.modules.safety.repository import list_level_progress

    async with sessions() as db:
        levels = await list_level_progress(db, sc.archive.id)
    row = next(r for r in levels if r.level_code == "company")
    assert row.level_status == LEVEL_PENDING_RESULT
    return sc


def reopen_payload(level_code: str = "company") -> dict[str, Any]:
    return {
        "reason": "链接作废重考",
        "exam_reopens": [{"level_code": level_code}],
    }


# ── HTTP：放行路径 ──


async def test_reopen_voids_session_and_queues_a_fresh_invite(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
    patch_cards: Any,
    db_client: Any,
) -> None:
    sc = await stuck_scene(
        db_session, shared_session_factory, patch_cards, archive_factory
    )
    first = (await sessions_of(shared_session_factory, sc.archive.id))[-1]

    res = await db_client.post(
        f"/api/v1/safety/archives/{sc.archive.id}/corrections",
        json=reopen_payload(),
    )

    assert res.status_code == 200, res.text
    rows = await sessions_of(shared_session_factory, sc.archive.id)
    assert len(rows) == 2
    voided, fresh = rows
    assert (voided.id, voided.status) == (first.id, EXAM_VOIDED)
    assert voided.wjx_jid is None and voided.score is None  # 旧场次没有成绩
    assert fresh.session_no == 2
    assert fresh.status == EXAM_PENDING_ANSWER and fresh.token != first.token
    assert fresh.wjx_jid is None

    # 新邀请卡（新 token）已排队；作废的那场没有再排卡
    cards = await list_deliveries(shared_session_factory, sc.archive.id)
    invites = [
        card
        for card in cards
        if card.card_type == "exam_invite"
        and card.dedupe_key == exam_invite_key(sc.archive.id, "company", 2)
    ]
    assert len(invites) == 1
    payload = invites[0].payload or {}
    assert payload["token"] == fresh.token
    assert payload["session_no"] == 2
    assert "作废" in str(payload.get("last_line"))
    assert (payload.get("remaining")) == 1  # 默认上限 2 次，这场考完还剩 1 次

    # 留痕：作废（待作答→已作废）与建新场次的原因都是更正原因
    logs = await change_logs(shared_session_factory, sc.archive.id)
    assert (
        "exam_session",
        "status",
        EXAM_PENDING_ANSWER,
        EXAM_VOIDED,
        "user",
        "链接作废重考",
    ) in logs
    assert any(
        row[0] == "exam_session"
        and row[1] == "session"
        and row[5] == "链接作废重考"
        and str(fresh.session_no) in (row[3] or "")
        for row in logs
    )

    # 级次仍停「待成绩回流」，等新一场作答
    from app.modules.safety.repository import get_archive, list_level_progress

    async with shared_session_factory() as db:
        levels = await list_level_progress(db, sc.archive.id)
        archive = await get_archive(db, sc.archive.id)
    row = next(r for r in levels if r.level_code == "company")
    assert row.level_status == LEVEL_PENDING_RESULT
    assert archive is not None and archive.transit_dirty_at is not None


async def test_reopened_level_resumes_when_the_new_score_arrives(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
    patch_cards: Any,
    db_client: Any,
) -> None:
    """重开后链路恢复：补考卡送达、员工考完取到分，级次照常往下走。"""
    sc = await stuck_scene(
        db_session, shared_session_factory, patch_cards, archive_factory
    )
    res = await db_client.post(
        f"/api/v1/safety/archives/{sc.archive.id}/corrections",
        json=reopen_payload(),
    )
    assert res.status_code == 200, res.text

    # 补考卡送达：级次保持「待成绩回流」（本来就是）
    sender = make_sender(shared_session_factory, sc.fake, Clock(AT))
    await sender.run()
    second = (await sessions_of(shared_session_factory, sc.archive.id))[-1]
    fake = FakeWenjuanxing()
    fake.add_answer(VID, source_detail="", source="直接访问")  # 垫高全局序号
    fake.add_answer(VID, source_detail=second.token, score=92.0)
    stats = await make_fetcher(shared_session_factory, fake, sc.fake).run()

    assert stats.scored == 1 and stats.passed == 1
    rows = await sessions_of(shared_session_factory, sc.archive.id)
    assert rows[0].status == EXAM_VOIDED and rows[0].score is None
    assert rows[1].status == EXAM_SCORED and rows[1].result == "合格"


async def test_a_late_answer_on_the_old_link_scores_the_replacement(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
    patch_cards: Any,
    db_client: Any,
) -> None:
    """重开后工人点的是旧卡上的链接：旧 token 的答卷记到新开的那一场，不白考。"""
    sc = await stuck_scene(
        db_session, shared_session_factory, patch_cards, archive_factory
    )
    voided = (await sessions_of(shared_session_factory, sc.archive.id))[-1]
    res = await db_client.post(
        f"/api/v1/safety/archives/{sc.archive.id}/corrections",
        json=reopen_payload(),
    )
    assert res.status_code == 200, res.text
    fresh = (await sessions_of(shared_session_factory, sc.archive.id))[-1]

    fake = FakeWenjuanxing()
    fake.add_answer(VID, source_detail="", source="直接访问")  # 垫高全局序号
    fake.add_answer(VID, source_detail=voided.token, score=95.0)
    stats = await make_fetcher(shared_session_factory, fake, sc.fake).run()

    assert stats.scored == 1 and stats.passed == 1
    rows = await sessions_of(shared_session_factory, sc.archive.id)
    assert rows[0].status == EXAM_VOIDED and rows[0].score is None  # 作废那场仍无成绩
    assert rows[1].id == fresh.id
    assert rows[1].status == EXAM_SCORED and rows[1].result == "合格"
    assert rows[1].score == Decimal("95")
    from app.modules.safety.repository import list_level_progress

    async with shared_session_factory() as db:
        levels = await list_level_progress(db, sc.archive.id)
    assert next(r for r in levels if r.level_code == "company").level_status == LEVEL_PENDING_SIGN


async def test_an_old_link_answer_is_ignored_once_the_replacement_is_scored(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
    patch_cards: Any,
    db_client: Any,
) -> None:
    """新链接已经考完取到分：旧链接后到的卷丢弃，不覆盖成绩、不二次推进。"""
    sc = await stuck_scene(
        db_session, shared_session_factory, patch_cards, archive_factory
    )
    voided = (await sessions_of(shared_session_factory, sc.archive.id))[-1]
    res = await db_client.post(
        f"/api/v1/safety/archives/{sc.archive.id}/corrections",
        json=reopen_payload(),
    )
    assert res.status_code == 200, res.text
    fresh = (await sessions_of(shared_session_factory, sc.archive.id))[-1]

    fake = FakeWenjuanxing()
    fake.add_answer(VID, source_detail="", source="直接访问")  # 垫高全局序号
    fake.add_answer(VID, source_detail=fresh.token, score=92.0)  # 新链接先考完
    fake.add_answer(VID, source_detail=voided.token, score=95.0)  # 旧链接的卷后到
    stats = await make_fetcher(shared_session_factory, fake, sc.fake).run()

    assert stats.scored == 1 and stats.ignored == 1  # 只有旧链接那份被丢弃
    rows = await sessions_of(shared_session_factory, sc.archive.id)
    assert rows[0].status == EXAM_VOIDED and rows[0].wjx_jid is None
    assert rows[1].status == EXAM_SCORED and rows[1].score == Decimal("92")


async def test_reopen_withdraws_a_resent_invite_that_was_never_sent(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
    patch_cards: Any,
    db_client: Any,
) -> None:
    """手动重发的邀请还在排队时重开：那张撤回不再发，工人只收到新链接的卡。"""
    sc = await stuck_scene(
        db_session, shared_session_factory, patch_cards, archive_factory
    )
    voided = (await sessions_of(shared_session_factory, sc.archive.id))[-1]

    async def invites() -> list[Any]:
        return [
            card
            for card in await list_deliveries(shared_session_factory, sc.archive.id)
            if card.card_type == CARD_EXAM_INVITE
        ]

    res = await db_client.post(
        f"/api/v1/safety/archives/{sc.archive.id}/exam/resend",
        json={"level_code": "company"},
    )
    assert res.status_code == 200, res.text
    assert sorted(card.status for card in await invites()) == [
        DELIVERY_PENDING,
        DELIVERY_SENT,
    ]

    res = await db_client.post(
        f"/api/v1/safety/archives/{sc.archive.id}/corrections",
        json=reopen_payload(),
    )
    assert res.status_code == 200, res.text
    # 发出去的那张收不回；还在排队的那张作废；新卡的 token 不同
    stale_copies = [
        card
        for card in await invites()
        if (card.payload or {}).get("token") == voided.token
    ]
    assert sorted(card.status for card in stale_copies) == [
        DELIVERY_SENT,
        DELIVERY_SUPERSEDED,
    ]
    assert len(await invites()) == 3

    # 调度跑一轮：新卡发出，撤回的那张不会发
    sender = make_sender(shared_session_factory, sc.fake, Clock(AT))
    await sender.run()
    assert sorted(card.status for card in await invites()) == [
        DELIVERY_SENT,
        DELIVERY_SENT,
        DELIVERY_SUPERSEDED,
    ]


# ── HTTP：前置条件不满足 ──


async def test_reopen_rejects_a_level_not_waiting_for_result(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
    patch_cards: Any,
    db_client: Any,
) -> None:
    sc = await gated_scene(
        db_session, shared_session_factory, patch_cards, archive_factory
    )  # 邀请还没送达：级次停「待考试」

    res = await db_client.post(
        f"/api/v1/safety/archives/{sc.archive.id}/corrections",
        json=reopen_payload(),
    )

    assert res.status_code == 400
    assert "没有停在「待成绩回流」" in res.json()["message"]
    assert len(await sessions_of(shared_session_factory, sc.archive.id)) == 1
    logs = await change_logs(shared_session_factory, sc.archive.id)
    assert not [row for row in logs if row[1] == "status"]  # 什么都没写


async def test_reopen_rejects_when_the_latest_session_already_scored(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
    patch_cards: Any,
    db_client: Any,
) -> None:
    sc = await failed_scene(
        db_session, shared_session_factory, patch_cards, archive_factory
    )  # 已取分不合格：级次停「待补考」（该走重置补考）

    res = await db_client.post(
        f"/api/v1/safety/archives/{sc.archive.id}/corrections",
        json=reopen_payload(),
    )

    assert res.status_code == 400
    assert "没有停在「待成绩回流」" in res.json()["message"]
    rows = await sessions_of(shared_session_factory, sc.archive.id)
    assert len(rows) == 1 and rows[0].status == EXAM_SCORED


async def test_reopen_rejects_an_archived_archive(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
    patch_cards: Any,
    db_client: Any,
) -> None:
    sc = await stuck_scene(
        db_session, shared_session_factory, patch_cards, archive_factory
    )
    archive: TrainingArchive | None = await repository.get_archive(
        db_session, sc.archive.id
    )
    assert archive is not None
    archive.overall_status = "已归档"
    await db_session.flush()

    res = await db_client.post(
        f"/api/v1/safety/archives/{sc.archive.id}/corrections",
        json=reopen_payload(),
    )

    assert res.status_code == 400
    assert "已归档" in res.json()["message"]
    assert len(await sessions_of(shared_session_factory, sc.archive.id)) == 1


async def test_reopen_rejects_a_level_without_a_paper(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
    patch_cards: Any,
    db_client: Any,
) -> None:
    """没配试卷发不出新邀请：校验在写入之前，整场不作废。"""
    sc = await stuck_scene(
        db_session, shared_session_factory, patch_cards, archive_factory
    )
    from app.modules.safety.service.config import KEY_EXAM_COMPANY_PAPER

    await repository.upsert_raw_settings(db_session, {KEY_EXAM_COMPANY_PAPER: ""})

    res = await db_client.post(
        f"/api/v1/safety/archives/{sc.archive.id}/corrections",
        json=reopen_payload(),
    )

    assert res.status_code == 400
    assert "还没配置试卷" in res.json()["message"]
    rows = await sessions_of(shared_session_factory, sc.archive.id)
    assert len(rows) == 1 and rows[0].status == EXAM_PENDING_ANSWER


# ── 服务层 ──


async def test_service_reopen_returns_the_fresh_detail(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
    patch_cards: Any,
) -> None:
    sc = await stuck_scene(
        db_session, shared_session_factory, patch_cards, archive_factory
    )

    result = await corrections.correct_archive(
        db_session,
        sc.archive.id,
        ArchiveCorrectionIn.model_validate(reopen_payload()),
        operator=Operator.system(),
    )

    assert result is not None
    assert result.reissued_cards == 1  # 推了一张新邀请卡
    statuses = [session.status for session in result.detail.exam_sessions]
    assert statuses == [EXAM_VOIDED, EXAM_PENDING_ANSWER]


async def test_service_reopen_of_an_unknown_archive_is_none(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    patch_cards: Any,
) -> None:
    result = await corrections.correct_archive(
        db_session,
        uuid.uuid4(),
        ArchiveCorrectionIn.model_validate(reopen_payload()),
        operator=Operator.system(),
    )

    assert result is None


async def test_reopen_does_not_bypass_the_retake_path_for_a_scored_fail(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
    patch_cards: Any,
    db_client: Any,
) -> None:
    """待补考＋已取分不合格的级次走不了重开（不能借重开绕过补考口径）。"""
    sc = await failed_scene(
        db_session, shared_session_factory, patch_cards, archive_factory
    )
    from app.modules.safety.repository import list_level_progress

    async with shared_session_factory() as db:
        levels = await list_level_progress(db, sc.archive.id)
    row = next(r for r in levels if r.level_code == "company")
    assert row.level_status == LEVEL_PENDING_RETAKE

    res = await db_client.post(
        f"/api/v1/safety/archives/{sc.archive.id}/corrections",
        json=reopen_payload(),
    )

    assert res.status_code == 400
    # 冷却补考的自动调度没有被重开干扰
    assert (
        await exam_flow.schedule_due_retakes(
            shared_session_factory, clock=Clock(AT + timedelta(hours=13))
        )
        == 1
    )
