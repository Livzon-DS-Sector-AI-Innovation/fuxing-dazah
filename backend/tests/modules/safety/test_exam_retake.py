"""补考、用完异常与重置补考（M3，05 卡）：冷却到期自动补考、次数用完转人工、安环科重置。

外部行为：不合格且还有次数——冷却到期由调度建新场次、发补考卡（新 token、带上次
分数），送达后级次回「待成绩回流」；补考合格照常放行。次数用完——档案标异常、
待补正卡发给安环科和该级培训师、待办提示改「等安环科处理」，调度不再自动补考；
更正接口重置补考（必须填原因）——异常清除并留痕，立即建新场次、重发邀请。
"""

from __future__ import annotations

import json
from datetime import timedelta
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppException
from app.modules.safety import repository
from app.modules.safety.constants import (
    AUDIENCE_COMPANY_TRAINER,
    AUDIENCE_SAFETY_OFFICE,
    CARD_CORRECTION,
    LEVEL_PENDING_RESULT,
    LEVEL_PENDING_RETAKE,
    LEVEL_PENDING_SIGN,
)
from app.modules.safety.service import exam_flow
from app.modules.safety.service.config import KEY_EXAM_RETAKE_LIMIT
from app.modules.safety.service.correction_cards import queue_correction_cards
from app.modules.safety.service.progress import todo_hint
from app.modules.safety.service.transit_sync import SessionFactory
from tests.modules.safety.fake_wenjuanxing import FakeWenjuanxing
from tests.modules.safety.test_card_actions_flow import card_types
from tests.modules.safety.test_card_sender import (
    AT,
    Clock,
    change_logs,
    make_sender,
)
from tests.modules.safety.test_card_sender import deliveries as list_deliveries
from tests.modules.safety.test_exam_fetch import (
    delivered_scene,
    make_fetcher,
)
from tests.modules.safety.test_exam_gate import exam_session_of
from tests.modules.safety.test_repair_and_corrections import person


async def failed_scene(
    db_session: AsyncSession,
    sessions: SessionFactory,
    patch_cards: Any,
    archive_factory: Any,
    *,
    retake_limit: int = 2,
    score: float = 40.0,
) -> Any:
    """邀请已送达＋第一次考试不合格（级次「待补考」）。"""
    await repository.upsert_raw_settings(
        db_session, {KEY_EXAM_RETAKE_LIMIT: str(retake_limit)}
    )
    sc = await delivered_scene(
        db_session, sessions, patch_cards, archive_factory
    )
    session = await exam_session_of(sessions, sc.archive.id)
    fake = FakeWenjuanxing()
    fake.add_answer("402606389", source_detail=session.token, score=score)
    fetcher = make_fetcher(sessions, fake, sc.fake)
    stats = await fetcher.run()
    assert stats.failed == 1
    return sc


async def latest_session_of(sessions: SessionFactory, archive_id: Any) -> Any:
    async with sessions() as db:
        rows = await repository.list_exam_sessions(db, archive_id, level_code="company")
    assert rows
    return rows[-1]


# ── 冷却补考 ──


async def test_cooldown_due_schedules_retake(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
    patch_cards: Any,
) -> None:
    sc = await failed_scene(
        db_session, shared_session_factory, patch_cards, archive_factory
    )
    first = await latest_session_of(shared_session_factory, sc.archive.id)

    assert (
        await exam_flow.schedule_due_retakes(
            shared_session_factory, clock=Clock(AT + timedelta(hours=1))
        )
        == 0
    )  # 冷却（默认 12 小时）没到

    assert (
        await exam_flow.schedule_due_retakes(
            shared_session_factory, clock=Clock(AT + timedelta(hours=13))
        )
        == 1
    )
    second = await latest_session_of(shared_session_factory, sc.archive.id)
    assert second.session_no == 2 and second.id != first.id
    assert second.token != first.token and second.status == "待作答"
    assert (second.pass_score, second.pass_score_version) == (80, "2026-12-03")

    rows = await list_deliveries(shared_session_factory, sc.archive.id)
    retakes = [
        row
        for row in rows
        if row.card_type == "exam_invite"
        and (row.payload or {}).get("session_no") == 2
    ]
    assert len(retakes) == 1
    retake_card = retakes[0]
    assert retake_card.dedupe_key.endswith(":company:2")
    assert "上次" in str((retake_card.payload or {}).get("last_line"))
    assert "40" in str((retake_card.payload or {}).get("last_line"))
    assert (retake_card.payload or {}).get("remaining") == 1  # 这场补考考完还剩 1 次

    # 再跑一轮：最新场次已在等作答，不重复排
    assert (
        await exam_flow.schedule_due_retakes(
            shared_session_factory, clock=Clock(AT + timedelta(hours=14))
        )
        == 0
    )
    from app.modules.safety.repository import list_level_progress

    async with shared_session_factory() as db:
        level_rows = await list_level_progress(db, sc.archive.id)
    row = next(r for r in level_rows if r.level_code == "company")
    assert row.level_status == LEVEL_PENDING_RETAKE  # 卡送达前保持待补考

    # 补考卡送达：级次回「待成绩回流」
    sender = make_sender(shared_session_factory, sc.fake, Clock(AT))
    await sender.run()
    async with shared_session_factory() as db:
        level_rows = await list_level_progress(db, sc.archive.id)
    row = next(r for r in level_rows if r.level_code == "company")
    assert row.level_status == LEVEL_PENDING_RESULT


async def test_one_bad_plan_does_not_abort_the_retake_round(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
    patch_cards: Any,
    monkeypatch: Any,
    app_logs: Any,
) -> None:
    """两份到期补考、一份排卡失败：另一份照常排上，坏的不留半截数据；修好下轮排上（M5 整改 #6）。"""
    sc_a = await failed_scene(
        db_session, shared_session_factory, patch_cards, archive_factory
    )
    # A 的取分推进了共享的水印：重置回 0，B 的答卷才能被下一轮看到
    await repository.upsert_raw_settings(
        db_session, {"exam_pull.watermark:402606389": "0"}
    )
    # B 用自己的假飞书，先把 message_id 计数器拨到不与 A 相撞的号段
    from tests.modules.safety.fake_feishu import FakeFeishu

    original_init = FakeFeishu.__init__

    def seeded_init(self: Any, *args: Any, **kwargs: Any) -> None:
        original_init(self, *args, **kwargs)
        self._message_seq = 200

    monkeypatch.setattr(FakeFeishu, "__init__", seeded_init)
    sc_b = await failed_scene(
        db_session, shared_session_factory, patch_cards, archive_factory
    )
    # 只还原这一处补丁：monkeypatch.undo() 会连 app_logs 的日志补丁一起撤掉
    monkeypatch.setattr(FakeFeishu, "__init__", original_init)
    # B 的场景把灰度名单覆盖成了自己的部门：把两份档案的部门都放回灰度
    await repository.upsert_raw_settings(
        db_session,
        {
            "archive.gray_departments": json.dumps(
                [sc_a.archive.department, sc_b.archive.department],
                ensure_ascii=False,
            )
        },
    )
    original_start = exam_flow.start_exam_session

    async def broken_start_for_b(db: Any, *, archive: Any, **kwargs: Any) -> Any:
        if archive.id == sc_b.archive.id:
            # 模拟该级试卷配置坏了：建新场次时就炸（测试夹具共享一个事务，
            # 真会话里「排卡阶段失败、半截数据随会话关闭丢弃」的路径无法在此模拟）
            raise AppException(400, "部门级还没配置试卷，发不出考试邀请")
        return await original_start(db, archive=archive, **kwargs)

    monkeypatch.setattr(exam_flow, "start_exam_session", broken_start_for_b)
    scheduled = await exam_flow.schedule_due_retakes(
        shared_session_factory, clock=Clock(AT + timedelta(hours=13))
    )
    assert scheduled == 1  # 好的那份照常排上
    assert "安排补考失败" in app_logs.text and "跳过这一份" in app_logs.text  # 坏的有日志

    async with shared_session_factory() as db:
        sessions_a = await repository.list_exam_sessions(db, sc_a.archive.id, level_code="company")
        sessions_b = await repository.list_exam_sessions(db, sc_b.archive.id, level_code="company")
    assert len(sessions_a) == 2  # A 建了新场次
    assert len(sessions_b) == 1  # B 没有半截的新场次
    assert sessions_b[0].status != "待作答"  # 还是那场已取分不合格的旧场次
    rows = await list_deliveries(shared_session_factory, sc_b.archive.id)
    assert not [
        row
        for row in rows
        if row.card_type == "exam_invite" and (row.payload or {}).get("session_no") == 2
    ]

    # 配置修好（这里＝去掉故障注入）：下一轮自动排上 B 的补考
    monkeypatch.setattr(exam_flow, "start_exam_session", original_start)
    assert (
        await exam_flow.schedule_due_retakes(
            shared_session_factory, clock=Clock(AT + timedelta(hours=14))
        )
        == 1
    )
    async with shared_session_factory() as db:
        sessions_b = await repository.list_exam_sessions(db, sc_b.archive.id, level_code="company")
    assert len(sessions_b) == 2


async def test_retake_pass_releases_next_level(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
    patch_cards: Any,
) -> None:
    sc = await failed_scene(
        db_session, shared_session_factory, patch_cards, archive_factory
    )
    assert (
        await exam_flow.schedule_due_retakes(
            shared_session_factory, clock=Clock(AT + timedelta(hours=13))
        )
        == 1
    )
    sender = make_sender(shared_session_factory, sc.fake, Clock(AT))
    await sender.run()
    second = await latest_session_of(shared_session_factory, sc.archive.id)

    fake = FakeWenjuanxing()
    # 占位一份垫高全局序号（真实卷的 index 全卷连续，水位已到 1）
    fake.add_answer("402606389", source_detail="", source="直接访问")
    fake.add_answer("402606389", source_detail=second.token, score=88.0)
    stats = await make_fetcher(shared_session_factory, fake, sc.fake).run()

    assert stats.passed == 1
    from app.modules.safety.repository import list_level_progress

    async with shared_session_factory() as db:
        rows = await list_level_progress(db, sc.archive.id)
    row = next(r for r in rows if r.level_code == "company")
    # M4 签字闸门：补考合格同样停「待签字」，签齐才放行（放行在 06 卡）
    assert row.level_status == LEVEL_PENDING_SIGN
    assert (await card_types(sc)).count("task") == 2  # 部门级只有确认时级联的那张卡


# ── 次数用完 ──


async def exhausted_scene(
    db_session: AsyncSession,
    sessions: SessionFactory,
    patch_cards: Any,
    archive_factory: Any,
) -> Any:
    """retake_limit=1：第一次不合格→补考→又不合格（次数用完）。"""
    sc = await failed_scene(
        db_session,
        sessions,
        patch_cards,
        archive_factory,
        retake_limit=1,
    )
    assert (
        await exam_flow.schedule_due_retakes(sessions, clock=Clock(AT + timedelta(hours=13)))
        == 1
    )
    sender = make_sender(sessions, sc.fake, Clock(AT))
    await sender.run()
    second = await latest_session_of(sessions, sc.archive.id)
    fake = FakeWenjuanxing()
    # 占位一份垫高全局序号（同上）
    fake.add_answer("402606389", source_detail="", source="直接访问")
    fake.add_answer("402606389", source_detail=second.token, score=35.0)
    stats = await make_fetcher(sessions, fake, sc.fake).run()
    assert stats.failed == 1
    return sc


async def test_exhausted_marks_issue_and_queues_two_cards(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
    patch_cards: Any,
) -> None:
    await person(db_session, "许垚鹏", "u_trainer")
    await repository.upsert_raw_settings(
        db_session, {"correction.recipient_name": "许垚鹏"}
    )
    sc = await exhausted_scene(
        db_session, shared_session_factory, patch_cards, archive_factory
    )

    from app.modules.safety.constants import Issue
    from app.modules.safety.repository import get_archive, list_level_progress

    async with shared_session_factory() as db:
        archive = await get_archive(db, sc.archive.id)
        rows = await list_level_progress(db, sc.archive.id)
    assert archive is not None
    codes = {issue["code"] for issue in archive.issues or []}
    assert Issue.EXAM_RETAKE_EXHAUSTED.value in codes
    row = next(r for r in rows if r.level_code == "company")
    assert row.level_status == LEVEL_PENDING_RETAKE
    assert todo_hint(archive, rows) == "补考次数已用完，等安环科处理"

    # 不再自动补考
    assert (
        await exam_flow.schedule_due_retakes(
            shared_session_factory, clock=Clock(AT + timedelta(hours=30))
        )
        == 0
    )

    # 待补正卡两路：安环科（按设置收件人）＋该级培训师
    stats = await queue_correction_cards(shared_session_factory)
    assert stats.queued == 2
    deliveries = await list_deliveries(shared_session_factory, sc.archive.id)
    corrections_rows = [row for row in deliveries if row.card_type == CARD_CORRECTION]
    audiences = {row.audience for row in corrections_rows}
    assert audiences == {AUDIENCE_SAFETY_OFFICE, AUDIENCE_COMPANY_TRAINER}

    # 留痕：异常标记写入
    logs = await change_logs(shared_session_factory, sc.archive.id)
    assert any(
        log[0] == "archive" and log[1] == "issues" and "EXAM_RETAKE_EXHAUSTED" in (log[3] or "")
        for log in logs
    )
    result_cards = [
        row for row in deliveries if row.card_type == "exam_result"
    ]
    assert result_cards and any(
        "安环科" in json.dumps(row.payload, ensure_ascii=False) for row in result_cards
    )


# ── 重置补考 ──


async def test_reset_reissues_invite_and_clears_issue(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
    patch_cards: Any,
    db_client: Any,
) -> None:
    sc = await exhausted_scene(
        db_session, shared_session_factory, patch_cards, archive_factory
    )
    sessions_before = len(
        await list_deliveries(shared_session_factory, sc.archive.id)
    )

    res = await db_client.post(
        f"/api/v1/safety/archives/{sc.archive.id}/corrections",
        json={"reason": "线下重新培训完成", "exam_resets": [{"level_code": "company"}]},
    )
    assert res.status_code == 200, res.text

    third = await latest_session_of(shared_session_factory, sc.archive.id)
    assert third.session_no == 3
    rows = await list_deliveries(shared_session_factory, sc.archive.id)
    invites = [
        row
        for row in rows
        if row.card_type == "exam_invite"
        and (row.payload or {}).get("session_no") == 3
    ]
    assert len(invites) == 1
    assert (invites[0].payload or {}).get("remaining") == 0  # 重置的这场考完就真没了
    assert len(rows) == sessions_before + 1

    from app.modules.safety.constants import Issue
    from app.modules.safety.repository import get_archive

    async with shared_session_factory() as db:
        archive = await get_archive(db, sc.archive.id)
    assert archive is not None
    assert Issue.EXAM_RETAKE_EXHAUSTED.value not in {
        issue["code"] for issue in archive.issues or []
    }

    logs = await change_logs(shared_session_factory, sc.archive.id)
    assert any(
        log[0] == "archive"
        and log[1] == "issues"
        and "EXAM_RETAKE_EXHAUSTED" in (log[2] or "")
        and "EXAM_RETAKE_EXHAUSTED" not in (log[3] or "")
        for log in logs
    )
    # 建新场次留痕的原因就是更正原因
    assert any(
        log[0] == "exam_session" and log[5] == "线下重新培训完成" for log in logs
    )


async def test_reset_requires_exhausted_state(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
    patch_cards: Any,
    db_client: Any,
) -> None:
    sc = await failed_scene(
        db_session, shared_session_factory, patch_cards, archive_factory
    )

    res = await db_client.post(
        f"/api/v1/safety/archives/{sc.archive.id}/corrections",
        json={"reason": "还没用完也想重置", "exam_resets": [{"level_code": "company"}]},
    )
    assert res.status_code == 400
    assert "还有补考机会" in res.json()["message"]
