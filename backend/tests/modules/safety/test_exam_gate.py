"""考试闸门与邀请卡（M3，03 卡）：培训完成后按级次开关发起考试，员工收到一次性邀请。

外部行为：开关开着——级次停「待考试」、建场次（token 绑定员工、合格线快照）、
邀请卡入队，不放行下一级；邀请卡送达后级次转「待成绩回流」；员工没有飞书账号时
标「无法触达」、级次停住、总状态盖「触达失败」，账号补上后自动补发；开关关着或
卷没配全时与 M2 完全一致（直接放行、不留场次）。
"""

from __future__ import annotations

import json
import uuid
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.safety import repository
from app.modules.safety.constants import (
    CARD_EXAM_INVITE,
    LEVEL_PENDING_EXAM,
    LEVEL_PENDING_RESULT,
    LEVEL_PENDING_SIGN,
)
from app.modules.safety.service.config import (
    KEY_EXAM_COMPANY_ENABLED,
    KEY_EXAM_COMPANY_PAPER,
)
from app.modules.safety.service.outbox import exam_invite_key
from app.modules.safety.service.transit_sync import SessionFactory
from tests.modules.safety.conftest import ArchiveFactory
from tests.modules.safety.test_advance_flow import (
    COMPANY_HOURS,
    build_scene,
    complete,
    delivery_of,
    level_of,
    schedule,
)
from tests.modules.safety.test_card_actions_flow import (
    card_types,
    last_update,
    text_of,
)
from tests.modules.safety.test_card_sender import (
    AT,
    Clock,
    change_logs,
    make_sender,
)

PAPER: dict[str, Any] = {
    "vid": "402606389",
    "url": "https://www.wjx.cn/vm/wettNqL.aspx",
    "title": "M3_公司级安全考试_可删",
    "question_count": 3,
    "total_score": 100.0,
}


async def enable_company_exam(db_session: AsyncSession) -> None:
    """公司级考试开关＋试卷（dev 库设置在用例里已清空，从这里出发）。"""
    await repository.upsert_raw_settings(
        db_session,
        {
            KEY_EXAM_COMPANY_ENABLED: "true",
            KEY_EXAM_COMPANY_PAPER: json.dumps(PAPER, ensure_ascii=False),
        },
    )


async def gated_scene(
    db_session: AsyncSession,
    sessions: SessionFactory,
    patch_cards: Any,
    archive_factory: ArchiveFactory,
) -> Any:
    """标准场景＋公司级考试开着＋培训师已约课并点「培训已完成」（闸门已触发）。"""
    await enable_company_exam(db_session)
    sc = await build_scene(db_session, sessions, patch_cards, archive_factory)
    company_task = await delivery_of(sc, "task", "company")
    await schedule(sc, company_task, "u_trainer")
    await complete(sc, company_task, "u_trainer", COMPANY_HOURS)
    return sc


async def exam_session_of(
    sessions: SessionFactory, archive_id: uuid.UUID
) -> Any:
    async with sessions() as db:
        rows = await repository.list_exam_sessions(db, archive_id)
    assert len(rows) == 1, f"应有 1 场考试，实际 {len(rows)}"
    return rows[0]


# ── 闸门 ──


async def test_gate_holds_level_and_creates_session(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: ArchiveFactory,
    patch_cards: Any,
) -> None:
    sc = await gated_scene(db_session, shared_session_factory, patch_cards, archive_factory)

    row = await level_of(sc, "company")
    assert row.level_status == LEVEL_PENDING_EXAM
    assert sc.archive.overall_status == "引导中"  # 考试不算完成，也不放行
    assert await card_types(sc) == ["welcome", "task", "task", "notice", "exam_invite"]

    session = await exam_session_of(shared_session_factory, sc.archive.id)
    assert session.session_no == 1
    assert session.status == "待作答"
    assert session.bound_feishu_user_id == "u_emp"
    assert (session.pass_score, session.pass_score_version) == (80, "2026-12-03")
    assert session.invited_at is not None
    # token 是 ≥128 位随机的网址安全串，不含任何个人信息
    assert len(session.token) >= 32
    assert set(session.token) <= set(
        "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
    )
    assert sc.archive.name not in session.token
    assert sc.archive.employee_number not in session.token

    # 邀请卡：去重键按档案＋级次＋场次号；参数快照带 token 与卷信息
    invite = await delivery_of(sc, CARD_EXAM_INVITE, "company")
    assert invite.dedupe_key == exam_invite_key(sc.archive.id, "company", 1)
    payload = invite.payload or {}
    assert payload["token"] == session.token
    assert payload["session_id"] == str(session.id)
    assert payload["paper"]["url"] == PAPER["url"]
    assert payload["pass_score"] == 80

    # 留痕：级次进「待考试」与建场次都记了（状态变化随培训完成的同一次留痕）
    logs = await change_logs(shared_session_factory, sc.archive.id)
    assert (
        "level_progress",
        "level_status",
        "培训中",
        LEVEL_PENDING_EXAM,
        "feishu",
        "培训师确认培训完成",
    ) in logs
    session_logs = [log for log in logs if log[0] == "exam_session"]
    assert session_logs and "u_emp" in (session_logs[-1][3] or "")
    assert sc.archive.name not in (session_logs[-1][3] or "")  # token 全文不进留痕


async def test_enabled_without_paper_releases_as_m2(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: ArchiveFactory,
    patch_cards: Any,
) -> None:
    await repository.upsert_raw_settings(
        db_session, {KEY_EXAM_COMPANY_ENABLED: "true"}
    )
    sc = await build_scene(db_session, shared_session_factory, patch_cards, archive_factory)
    company_task = await delivery_of(sc, "task", "company")
    await schedule(sc, company_task, "u_trainer")
    await complete(sc, company_task, "u_trainer", COMPANY_HOURS)

    row = await level_of(sc, "company")
    # 卷没配全：运行时按开关未就绪走 M2 原路，M4 起原路＝进签字闸门
    assert row.level_status == LEVEL_PENDING_SIGN
    assert await card_types(sc) == ["welcome", "task", "task", "notice"]  # 不放行（部门级的卡是确认时级联排的）
    async with shared_session_factory() as db:
        assert await repository.list_exam_sessions(db, sc.archive.id) == []


async def test_push_off_queues_the_exam_card_without_sending(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: ArchiveFactory,
    patch_cards: Any,
) -> None:
    """推送开关＝发卡总开关：关着时考试卡只排队不发（闸门状态照常推进）。"""
    from app.modules.safety.service.config import KEY_PUSH_ENABLED

    await enable_company_exam(db_session)
    sc = await build_scene(db_session, shared_session_factory, patch_cards, archive_factory)
    # build_scene 为了发欢迎/任务卡开了推送；这里关回去
    await repository.upsert_raw_settings(db_session, {KEY_PUSH_ENABLED: "false"})
    company_task = await delivery_of(sc, "task", "company")
    await schedule(sc, company_task, "u_trainer")
    await complete(sc, company_task, "u_trainer", COMPANY_HOURS)

    invite = await delivery_of(sc, CARD_EXAM_INVITE, "company")
    assert invite.status == "pending" and invite.message_id is None  # 只排队

    sender = make_sender(shared_session_factory, sc.fake, Clock(AT))
    stats = await sender.run()
    assert stats.skipped_reason  # 整轮跳过
    invite = await delivery_of(sc, CARD_EXAM_INVITE, "company")
    assert invite.status == "pending" and invite.message_id is None
    row = await level_of(sc, "company")
    assert row.level_status == LEVEL_PENDING_EXAM  # 闸门状态照常推进


async def test_repeated_complete_click_is_stale(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: ArchiveFactory,
    patch_cards: Any,
) -> None:
    sc = await gated_scene(db_session, shared_session_factory, patch_cards, archive_factory)
    company_task = await delivery_of(sc, "task", "company")

    from tests.modules.safety.test_advance_flow import act

    result = await act(
        sc, company_task, user="u_trainer", action="complete", form={"hours": COMPANY_HOURS}
    )

    assert result == "rejected"  # 过期点击被拒
    assert company_task.message_id is not None
    assert "已处理" in text_of(last_update(sc.fake, company_task.message_id))
    row = await level_of(sc, "company")
    assert row.level_status == LEVEL_PENDING_EXAM  # 状态没被改回去
    await exam_session_of(shared_session_factory, sc.archive.id)  # 也只有一场


async def test_task_card_shows_exam_in_progress(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: ArchiveFactory,
    patch_cards: Any,
) -> None:
    sc = await gated_scene(db_session, shared_session_factory, patch_cards, archive_factory)
    company_task = await delivery_of(sc, "task", "company")

    assert company_task.message_id is not None
    card = last_update(sc.fake, company_task.message_id)
    text = text_of(card)
    assert "考试" in text
    assert "邀请卡已排队" in text


# ── 邀请卡送达 ──


async def test_invite_delivery_moves_level_to_awaiting_result(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: ArchiveFactory,
    patch_cards: Any,
) -> None:
    sc = await gated_scene(db_session, shared_session_factory, patch_cards, archive_factory)
    session = await exam_session_of(shared_session_factory, sc.archive.id)

    sender = make_sender(shared_session_factory, sc.fake, Clock(AT))
    await sender.run()

    row = await level_of(sc, "company")
    assert row.level_status == LEVEL_PENDING_RESULT
    invite = await delivery_of(sc, CARD_EXAM_INVITE, "company")
    assert invite.message_id is not None and invite.status == "sent"
    logs = await change_logs(shared_session_factory, sc.archive.id)
    assert ("level_progress", "level_status", LEVEL_PENDING_EXAM, LEVEL_PENDING_RESULT, "system", "考试邀请卡送达") in logs

    # 员工收到的卡：卷名、题量、满分、合格线、补考次数、一次性提示与跳转按钮
    cards = sc.fake.sent_cards("u_emp")
    invite_card = next(c for c in cards if "考试邀请" in text_of(c))
    text = text_of(invite_card)
    assert PAPER["title"] in text and "3" in text and "100" in text
    assert "80" in text and "补考" in text and "仅限本人" in text
    url = _open_url(invite_card)
    assert url == f"{PAPER['url']}?sojumpparm={session.token}"


def _open_url(card: dict[str, Any]) -> str:
    """找卡片里第一个 open_url 按钮的链接。"""
    for element in card.get("body", {}).get("elements", []):
        behaviors = (element.get("behaviors") or []) if isinstance(element, dict) else []
        for behavior in behaviors:
            if behavior.get("type") == "open_url":
                return str(behavior["default_url"])
        if element.get("tag") == "button":
            pass
    raise AssertionError("卡上没有跳转按钮")


async def test_invite_holds_when_employee_has_no_account(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: ArchiveFactory,
    patch_cards: Any,
) -> None:
    sc = await gated_scene(db_session, shared_session_factory, patch_cards, archive_factory)
    # 员工账号清空（乙式场景）：邀请卡发不出
    async with shared_session_factory() as db:
        archive = await repository.get_archive(db, sc.archive.id)
        assert archive is not None
        archive.feishu_user_id = None
        await db.commit()

    sender = make_sender(shared_session_factory, sc.fake, Clock(AT))
    await sender.run()

    row = await level_of(sc, "company")
    assert row.level_status == LEVEL_PENDING_EXAM  # 级次停在待考试
    invite = await delivery_of(sc, CARD_EXAM_INVITE, "company")
    assert invite.status == "unreachable"
    async with shared_session_factory() as db:
        refreshed = await repository.get_archive(db, sc.archive.id)
        assert refreshed is not None
        assert refreshed.overall_status == "触达失败"  # 员工卡触达失败盖上总状态

    # 账号补上：复查后自动补发，级次推进、总状态回主线
    async with shared_session_factory() as db:
        archive = await repository.get_archive(db, sc.archive.id)
        assert archive is not None
        archive.feishu_user_id = "u_emp"
        await repository.retry_unreachable_cards(db, sc.archive.id, at=AT)
        await db.commit()
    await sender.run()

    row = await level_of(sc, "company")
    assert row.level_status == LEVEL_PENDING_RESULT
    invite = await delivery_of(sc, CARD_EXAM_INVITE, "company")
    assert invite.status == "sent" and invite.message_id is not None
    async with shared_session_factory() as db:
        refreshed = await repository.get_archive(db, sc.archive.id)
        assert refreshed is not None
        assert refreshed.overall_status == "引导中"
