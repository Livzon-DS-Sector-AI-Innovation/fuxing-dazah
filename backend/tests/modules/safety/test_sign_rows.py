"""签字点挂行、签字卡与重发（M4→M6）：挂行→授权→排卡的顺序与记账。

M6 一人一行：人员档案行由中转表同步步建好（测试里直接预建），建签字行的调度步
只把签字点「挂」到那一行上（不再逐点建行/查重复用），然后授权、排卡。外部行为：
挂行＋授权成功才排签字卡（卡上才有深链）；账号没解析时不挂行不发卡、不算失败；
授权失败按授权的记账走（见 test_sign_access）；重复调度不重复排卡；
上岗证段兜底开点并给部门经理排上岗证卡。
"""

from __future__ import annotations

import json
import uuid
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.time import now as now_fn
from app.modules.safety import repository
from app.modules.safety.constants import (
    AUDIENCE_DEPT_MANAGER,
    CARD_SIGN,
    CARD_WORK_CERT,
    SIGN_PENDING_SIGN,
    SIGN_ROLE_MANAGER,
    SIGN_ROW_PENDING,
    SIGN_VOIDED,
)
from app.modules.safety.feishu.bitable_client import BitableClient
from app.modules.safety.models import SignRecord
from app.modules.safety.service import sign_flow
from app.modules.safety.service.base_access import setup_access
from app.modules.safety.service.change_log import Operator
from app.modules.safety.service.config import SafetySettings, load_settings
from app.modules.safety.service.transit_sync import SessionFactory
from tests.modules.safety.conftest import make_test_user
from tests.modules.safety.fake_bitable import FakeBitable
from tests.modules.safety.test_base_access import bootstrapped
from tests.modules.safety.test_card_sender import deliveries as list_deliveries

OPERATOR = Operator.from_user(make_test_user())
USER = make_test_user()


async def _sign_scene(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
    *,
    tag: str,
    level: str = "company",
    employee_account: str | None = "u_emp",
    trainer_account: str | None = "u_trainer",
    manager_account: str | None = "u_manager",
) -> tuple[FakeBitable, BitableClient, Any]:
    """授权方案就绪＋档案带着三级培训师与部门经理账号＋人员档案行已建＋公司级两个签字点已开。"""
    fake = FakeBitable()
    client = await bootstrapped(db_session, fake)
    await setup_access(db_session, client, operator=OPERATOR)
    await repository.upsert_raw_settings(db_session, {"push.enabled": "true"})
    archive = await archive_factory(
        tag=f"signrow-{tag}",
        suffix="01",
        name="张三",
        level=level,
        extra={
            "feishu_user_id": employee_account,
            "company_trainer_feishu_user_id": trainer_account,
            "department_trainer_feishu_user_id": trainer_account,
            "team_trainer_feishu_user_id": trainer_account,
            "department_manager_feishu_user_id": manager_account,
            "department_manager_name": "王经理",
        },
    )
    settings = await load_settings(db_session)
    created = await client.batch_create_records(
        settings.bitable_app_token,
        settings.bitable_table_ids["person"],
        [{"档案编号": archive.archive_no, "姓名": "张三"}],
    )
    archive.transit_progress_record_id = str(created[0]["record_id"])
    await db_session.flush()
    return fake, client, archive


async def _open_level_points(
    shared_session_factory: SessionFactory, archive: Any, level: str = "company"
) -> None:
    """开本级两个签字点（等价 begin_signing 的开点部分，不动状态）。"""
    async with shared_session_factory() as db:
        archived = await repository.get_archive(db, archive.id)
        assert archived is not None
        row = next(
            r
            for r in await repository.list_level_progress(db, archive.id)
            if r.level_code == level
        )
        await sign_flow.begin_signing(
            db,
            archive=archived,
            row=row,
            levels=await repository.list_level_progress(db, archive.id),
            at=now_fn(),
        )
        await db.commit()


async def test_builds_rows_and_queues_cards(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
) -> None:
    fake, client, archive = await _sign_scene(
        db_session, shared_session_factory, archive_factory, tag="ok"
    )
    await _open_level_points(shared_session_factory, archive)
    settings = await load_settings(db_session)
    person_row = archive.transit_progress_record_id or ""
    person_table = settings.bitable_table_ids["person"]

    stats = await sign_flow.build_sign_rows(shared_session_factory, client, settings)

    assert (stats.rows_built, stats.cards_queued) == (2, 2)
    async with shared_session_factory() as db:
        records = await repository.list_sign_records(db, archive.id, level_code="company")
    assert {r.sign_role for r in records} == {"educatee", "educator"}
    # M6 一人一行：两个签字点共用人员档案表的那一行，行上没有级次/应签人列
    for record in records:
        assert record.status == SIGN_PENDING_SIGN
        assert record.bitable_record_id == person_row
        assert record.granted_at is not None
        row = fake.tables[person_table]["records"][person_row]
        assert row["档案编号"] == archive.archive_no
        assert row["姓名"] == "张三"
    queued = await list_deliveries(shared_session_factory, archive.id)
    sign_cards = [row for row in queued if row.card_type == CARD_SIGN]
    assert len(sign_cards) == 2
    for card in sign_cards:
        assert card.audience in ("employee", "company_trainer")
        payload = card.payload or {}
        assert payload["record_id"] == person_row  # 深链到人员档案行
        assert payload["level_code"] == "company"

    # 再跑一轮：不重复挂行、不重复排卡
    stats_again = await sign_flow.build_sign_rows(shared_session_factory, client, settings)
    assert (stats_again.rows_built, stats_again.cards_queued) == (0, 0)
    queued_again = await list_deliveries(shared_session_factory, archive.id)
    assert len([row for row in queued_again if row.card_type == CARD_SIGN]) == 2


async def test_work_cert_point_and_manager_card(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
) -> None:
    """三级都完成（存量档案口径）→ 兜底开上岗证点 → 部门经理卡入队。"""
    fake, client, archive = await _sign_scene(
        db_session, shared_session_factory, archive_factory, tag="wc", level="team"
    )
    async with shared_session_factory() as db:
        stored = await repository.get_archive(db, archive.id)
        assert stored is not None
        stored.overall_status = "待签上岗证"
        await repository.upsert_raw_settings(
            db, {"archive.gray_departments": json.dumps([stored.department], ensure_ascii=False)}
        )
        await db.commit()
    settings = await load_settings(db_session)

    stats = await sign_flow.build_sign_rows(shared_session_factory, client, settings)

    assert stats.points_opened == 1
    assert stats.cards_queued == 1
    async with shared_session_factory() as db:
        work_cert = await repository.list_sign_records(db, archive.id, level_code="work_cert")
    queued = await list_deliveries(shared_session_factory, archive.id)
    assert {r.sign_role for r in work_cert} == {SIGN_ROLE_MANAGER}
    manager_card = next(card for card in queued if card.card_type == CARD_WORK_CERT)
    assert manager_card.audience == AUDIENCE_DEPT_MANAGER  # 收件人在发送时按受众解析


async def test_missing_account_skips_without_failure(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
) -> None:
    fake, client, archive = await _sign_scene(
        db_session, shared_session_factory, archive_factory, tag="noacc", trainer_account=None
    )
    await _open_level_points(shared_session_factory, archive)
    settings = await load_settings(db_session)

    stats = await sign_flow.build_sign_rows(shared_session_factory, client, settings)

    # 员工点照常挂行排卡；培训师账号没解析——不挂行、不发卡、也不算失败
    assert stats.rows_built == 1
    assert stats.cards_queued == 1
    assert stats.failed == 0
    async with shared_session_factory() as db:
        records = await repository.list_sign_records(db, archive.id, level_code="company")
    by_role = {r.sign_role: r for r in records}
    assert by_role["educator"].bitable_record_id is None
    assert by_role["educator"].attempts == 0
    queued = await list_deliveries(shared_session_factory, archive.id)
    assert len([card for card in queued if card.card_type == CARD_SIGN]) == 1


async def test_row_attachment_skips_until_the_person_row_exists(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
) -> None:
    """人员档案行还没同步（transit 步负责建）：签字点不挂行也不算失败，下一轮再看。"""
    fake, client, archive = await _sign_scene(
        db_session, shared_session_factory, archive_factory, tag="norow"
    )
    archive.transit_progress_record_id = None  # 行还没建
    await _open_level_points(shared_session_factory, archive)
    settings = await load_settings(db_session)

    stats = await sign_flow.build_sign_rows(shared_session_factory, client, settings)

    assert (stats.rows_built, stats.cards_queued, stats.failed) == (0, 0, 0)
    async with shared_session_factory() as db:
        records = await repository.list_sign_records(db, archive.id, level_code="company")
    assert all(r.bitable_record_id is None for r in records)

    # 行建好之后，下一轮照常挂行、授权、排卡
    created = await client.batch_create_records(
        settings.bitable_app_token,
        settings.bitable_table_ids["person"],
        [{"档案编号": archive.archive_no, "姓名": "张三"}],
    )
    archive.transit_progress_record_id = str(created[0]["record_id"])
    stats = await sign_flow.build_sign_rows(shared_session_factory, client, settings)
    assert (stats.rows_built, stats.cards_queued) == (2, 2)


# ── 手动重发签字卡 ──


async def _built_scene(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
    *,
    tag: str,
) -> tuple[FakeBitable, BitableClient, SafetySettings, Any]:
    fake, client, archive = await _sign_scene(
        db_session, shared_session_factory, archive_factory, tag=tag
    )
    await _open_level_points(shared_session_factory, archive)
    settings = await load_settings(db_session)
    await sign_flow.build_sign_rows(shared_session_factory, client, settings)
    return fake, client, settings, archive


async def test_resend_queues_the_next_edition(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
    db_client: Any,
) -> None:
    _fake, _client, _settings, archive = await _built_scene(
        db_session, shared_session_factory, archive_factory, tag="resend"
    )
    async with shared_session_factory() as db:
        records = await repository.list_sign_records(db, archive.id, level_code="company")
        record_id = next(r for r in records if r.sign_role == "educatee").id
        # 首版卡标记为已发（否则「还在排队」不让重发）
        cards = [
            card
            for card in await repository.list_card_deliveries(db, archive.id)
            if card.card_type == CARD_SIGN
        ]
        for card in cards:
            card.status = "sent"
        await db.commit()

    res = await db_client.post(
        f"/api/v1/safety/archives/{archive.id}/signatures/{record_id}/resend"
    )

    assert res.status_code == 200, res.text
    async with shared_session_factory() as db:
        cards = [
            card
            for card in await repository.list_card_deliveries(db, archive.id)
            if card.card_type == CARD_SIGN
        ]
        assert len(cards) == 3  # 两个签字点首版各一张＋重发版一张
        editions = [
            card.dedupe_key.rsplit(":", 1)[-1]
            for card in cards
            if "educatee" in card.dedupe_key
        ]
        assert sorted(editions) == ["2", "educatee"]  # 首版不带版次、重发版是 :2


async def test_resend_rejects_pending_captured_and_archived(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
    db_client: Any,
) -> None:
    _fake, _client, _settings, archive = await _built_scene(
        db_session, shared_session_factory, archive_factory, tag="rej"
    )
    async with shared_session_factory() as db:
        records = await repository.list_sign_records(db, archive.id, level_code="company")
        record = next(r for r in records if r.sign_role == "educatee")
        record_id = record.id

    # 还在排队：不让重发
    res = await db_client.post(
        f"/api/v1/safety/archives/{archive.id}/signatures/{record_id}/resend"
    )
    assert res.status_code == 400

    async with shared_session_factory() as db:
        card = next(
            card
            for card in await repository.list_card_deliveries(db, archive.id)
            if card.card_type == CARD_SIGN
        )
        card.status = "sent"
        record.status = "已取证"
        await db.commit()

    # 已取证：没有可重发的卡
    res = await db_client.post(
        f"/api/v1/safety/archives/{archive.id}/signatures/{record_id}/resend"
    )
    assert res.status_code == 400

    # 不存在的签字记录 → 404
    res = await db_client.post(
        f"/api/v1/safety/archives/{archive.id}/signatures/{uuid.uuid4()}/resend"
    )
    assert res.status_code == 404

    # 已归档：一律拒绝（先于签字记录的存在性检查）
    async with shared_session_factory() as db:
        stored = await repository.get_archive(db, archive.id)
        assert stored is not None
        stored.overall_status = "已归档"
        record.status = "待签"
        await db.commit()
    res = await db_client.post(
        f"/api/v1/safety/archives/{archive.id}/signatures/{record_id}/resend"
    )
    assert res.status_code == 400


async def test_push_off_grants_nothing_and_queues_no_card(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
) -> None:
    """推送开关＝产生外部效果的总开关：关着时挂行照做，但不授权、不排卡。"""
    fake, client, archive = await _sign_scene(
        db_session, shared_session_factory, archive_factory, tag="pushoff"
    )
    async with shared_session_factory() as db:
        stored = await repository.get_archive(db, archive.id)
        assert stored is not None
        await sign_flow.begin_signing(
            db,
            archive=stored,
            row=next(
                r
                for r in await repository.list_level_progress(db, archive.id)
                if r.level_code == "company"
            ),
            levels=await repository.list_level_progress(db, archive.id),
            at=now_fn(),
        )
        # 推送开关关掉（场景里默认开着）
        await repository.upsert_raw_settings(db, {"push.enabled": "false"})
        await db.commit()
    settings = await load_settings(db_session)

    stats = await sign_flow.build_sign_rows(shared_session_factory, client, settings)

    assert stats.rows_built == 2  # 挂行照做（写中转表不受推送开关约束）
    assert stats.cards_queued == 0  # 不排卡
    async with shared_session_factory() as db:
        records = {r.sign_role: r for r in await repository.list_sign_records(db, archive.id, level_code="company")}
    cards = await list_deliveries(shared_session_factory, archive.id)
    for record in records.values():
        assert record.bitable_record_id is not None  # 行挂上了
        assert record.granted_at is None  # 没授权
    assert not [card for card in cards if card.card_type == CARD_SIGN]


async def test_voided_rows_do_not_enter_the_build_batch(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
) -> None:
    """作废记录不进挂行批次：换人留下的旧点（已挂行、没授权过）不再被授权、排卡（M5 整改 #1 连带缺陷）。"""
    fake, client, archive = await _sign_scene(
        db_session, shared_session_factory, archive_factory, tag="voidbuild"
    )
    await _open_level_points(shared_session_factory, archive)
    # 第一轮：推送关着挂行——行挂上、但没授权没排卡
    await repository.upsert_raw_settings(db_session, {"push.enabled": ""})
    settings = await load_settings(db_session)
    stats = await sign_flow.build_sign_rows(shared_session_factory, client, settings)
    assert stats.rows_built == 2 and stats.cards_queued == 0
    async with shared_session_factory() as db:
        records = {
            r.sign_role: r
            for r in await repository.list_sign_records(db, archive.id, level_code="company")
        }
        records["educatee"].status = SIGN_VOIDED  # 模拟换人作废：行还在飞书、没授权过
        await db.commit()
    # 开推送再跑：作废记录不该被授权、更不该领走签字卡
    await repository.upsert_raw_settings(db_session, {"push.enabled": "true"})
    settings = await load_settings(db_session)
    stats = await sign_flow.build_sign_rows(shared_session_factory, client, settings)
    async with shared_session_factory() as db:
        certs = {
            r.sign_role: r
            for r in await repository.list_sign_records(db, archive.id, level_code="company")
        }
        cards = [
            card
            for card in await repository.list_card_deliveries(db, archive.id)
            if card.card_type == CARD_SIGN
        ]
    assert certs["educatee"].status == SIGN_VOIDED
    assert certs["educatee"].granted_at is None  # 作废记录没被授权
    assert certs["educator"].granted_at is not None  # 活记录照常授权
    assert len(cards) == 1  # 只有教育人的卡；作废记录没有领走版次
    assert (certs["educator"].card_edition or 0) == 1


async def test_orphaned_pending_rows_do_not_fill_the_build_batch(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
) -> None:
    """指向已删（或不存在）档案的「待建行」记录不进批次（开发库 24 条孤儿的教训）。"""
    fake, client, archive = await _sign_scene(
        db_session, shared_session_factory, archive_factory, tag="orphan"
    )
    await _open_level_points(shared_session_factory, archive)
    async with shared_session_factory() as db:
        db.add(
            SignRecord(
                archive_id=uuid.uuid4(),  # 指向不存在的档案
                level_code="department",
                sign_role="educatee",
                status=SIGN_ROW_PENDING,
            )
        )
        await db.commit()
    async with shared_session_factory() as db:
        stored = await repository.get_archive(db, archive.id)
        assert stored is not None
        stored.is_deleted = True  # 档案已软删
        await db.commit()

    async with shared_session_factory() as db:
        pending = await repository.list_sign_records_for_build(db, max_attempts=5, limit=50)

    assert pending == []  # 软删档案与不存在档案的记录都不进批次
