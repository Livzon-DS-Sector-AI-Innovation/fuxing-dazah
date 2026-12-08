"""考试管理接口（M3，06 卡）：档案详情带考试场次；手动重发考试邀请。

外部行为：详情的 exam_sessions 列出每场尝试（场次号、状态、发出时间、分数、结果、
答卷提交/取回时间）；重发对「当前待作答场次」再排一张卡（同 token、去重键加版次），
已在排队/发送中的直接 400（调度会自动发，再排会收到两份）；没有可重发的场次 400。
"""

from __future__ import annotations

from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.safety.service.transit_sync import SessionFactory
from tests.modules.safety.test_advance_flow import build_scene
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


async def sent_scene(
    db_session: AsyncSession,
    sessions: SessionFactory,
    patch_cards: Any,
    archive_factory: Any,
) -> Any:
    """邀请已发出、还没作答（场次「待作答」）。"""
    sc = await gated_scene(db_session, sessions, patch_cards, archive_factory)
    sender = make_sender(sessions, sc.fake, Clock(AT))
    await sender.run()
    return sc


async def delivered_scene(
    db_session: AsyncSession,
    sessions: SessionFactory,
    patch_cards: Any,
    archive_factory: Any,
) -> Any:
    """邀请已发出＋员工作答＋平台取到分（85 分合格）。"""
    sc = await sent_scene(db_session, sessions, patch_cards, archive_factory)
    from tests.modules.safety.fake_wenjuanxing import FakeWenjuanxing
    from tests.modules.safety.test_exam_fetch import make_fetcher

    session = await exam_session_of(sessions, sc.archive.id)
    fake = FakeWenjuanxing()
    fake.add_answer("402606389", source_detail=session.token, score=85.0)
    await make_fetcher(sessions, fake, sc.fake).run()
    return sc


async def test_detail_lists_exam_sessions(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
    patch_cards: Any,
    db_client: Any,
) -> None:
    sc = await delivered_scene(
        db_session, shared_session_factory, patch_cards, archive_factory
    )

    res = await db_client.get(f"/api/v1/safety/archives/{sc.archive.id}")

    assert res.status_code == 200, res.text
    sessions = res.json()["data"]["exam_sessions"]
    assert len(sessions) == 1
    first = sessions[0]
    assert first["session_no"] == 1
    assert first["level_code"] == "company"
    assert first["status"] == "已取分"
    assert first["result"] == "合格"
    assert first["score"] == 85.0 or first["score"] == "85.0"
    assert first["pass_score"] == 80
    assert first["wjx_jid"] is not None
    assert first["submitted_at"] is not None and first["fetched_at"] is not None


async def test_resend_queues_another_copy_of_a_sent_invite(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
    patch_cards: Any,
    db_client: Any,
) -> None:
    sc = await sent_scene(
        db_session, shared_session_factory, patch_cards, archive_factory
    )
    session = await exam_session_of(shared_session_factory, sc.archive.id)
    rows_before = len(await list_deliveries(shared_session_factory, sc.archive.id))

    res = await db_client.post(
        f"/api/v1/safety/archives/{sc.archive.id}/exam/resend",
        json={"level_code": "company"},
    )

    assert res.status_code == 200, res.text
    rows = await list_deliveries(shared_session_factory, sc.archive.id)
    assert len(rows) == rows_before + 1
    copies = [
        row
        for row in rows
        if row.card_type == "exam_invite"
        and (row.payload or {}).get("session_no") == 1
    ]
    assert len(copies) == 2  # 原卡＋重发的一张
    assert copies[-1].dedupe_key != copies[0].dedupe_key
    assert (copies[-1].payload or {}).get("token") == session.token  # 同 token

    # 重发留痕（操作人=平台用户）
    from tests.modules.safety.test_card_sender import change_logs

    logs = await change_logs(shared_session_factory, sc.archive.id)
    assert any(
        log[0] == "exam_session"
        and log[1] == "resend"
        and log[4] == "user"
        and "手动重发考试邀请" in (log[5] or "")
        for log in logs
    )


async def test_resend_rejects_when_invite_still_pending(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
    patch_cards: Any,
    db_client: Any,
) -> None:
    sc = await gated_scene(db_session, shared_session_factory, patch_cards, archive_factory)

    res = await db_client.post(
        f"/api/v1/safety/archives/{sc.archive.id}/exam/resend",
        json={"level_code": "company"},
    )

    assert res.status_code == 400
    assert "排队" in res.json()["message"] or "自动" in res.json()["message"]


async def test_resend_rejects_without_pending_session(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
    patch_cards: Any,
    db_client: Any,
) -> None:
    sc = await build_scene(db_session, shared_session_factory, patch_cards, archive_factory)

    res = await db_client.post(
        f"/api/v1/safety/archives/{sc.archive.id}/exam/resend",
        json={"level_code": "company"},
    )

    assert res.status_code == 400
