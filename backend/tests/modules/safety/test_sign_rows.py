"""建签字行、签字卡与重发（M4，05 卡）：建行→授权→排卡的顺序与记账。

外部行为：行建好、授权成功才排签字卡（卡上才有深链）；行字段一次写齐（应签人按
user_id）；快照为空时按档案现取并补快照；账号没解析时不建行不发卡、不算失败；
建行失败业务码计次、用尽标档案异常；传输类熔断不计次；重复调度不重复排卡；
上岗证段兜底开点并给部门经理排队卡。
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
    Issue,
)
from app.modules.safety.feishu.bitable_client import BitableClient
from app.modules.safety.feishu.client import FeishuError
from app.modules.safety.service import sign_flow
from app.modules.safety.service.base_access import setup_access
from app.modules.safety.service.change_log import Operator
from app.modules.safety.service.config import load_settings
from app.modules.safety.service.transit_sync import SessionFactory
from tests.modules.safety.conftest import make_test_user
from tests.modules.safety.fake_bitable import FakeBitable
from tests.modules.safety.test_base_access import bootstrapped
from tests.modules.safety.test_card_sender import deliveries as list_deliveries

OPERATOR = Operator.from_user(make_test_user())
USER = make_test_user()


class _FailingCreate:
    """包住真客户端：只换掉「单条建行」的行为。"""

    def __init__(self, inner: BitableClient, behavior: str) -> None:
        self._inner = inner
        self._behavior = behavior

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    async def create_record(self, *args: Any, **kwargs: Any) -> str:
        if self._behavior == "rejected":
            raise FeishuError("签字表建行", 1254290, "field validation failed")
        raise FeishuError("签字表建行", None, "connection reset")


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
) -> Any:
    """授权方案就绪＋档案带着三级培训师与部门经理账号＋公司级两个签字点已开。"""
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
    return fake, client, archive


async def test_builds_rows_and_queues_cards(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
) -> None:
    fake, client, archive = await _sign_scene(
        db_session, shared_session_factory, archive_factory, tag="ok"
    )
    async with shared_session_factory() as db:
        archived = await repository.get_archive(db, archive.id)
        assert archived is not None
        await sign_flow.begin_signing(
            db,
            archive=archived,
            row=next(
                r
                for r in await repository.list_level_progress(db, archive.id)
                if r.level_code == "company"
            ),
            levels=await repository.list_level_progress(db, archive.id),
            at=now_fn(),
        )
        await db.commit()
    settings = await load_settings(db_session)

    stats = await sign_flow.build_sign_rows(shared_session_factory, client, settings)

    assert (stats.rows_built, stats.cards_queued) == (2, 2)
    async with shared_session_factory() as db:
        records = await repository.list_sign_records(db, archive.id, level_code="company")
    assert {r.sign_role for r in records} == {"educatee", "educator"}
    sign_table = settings.bitable_table_ids["sign"]
    for record in records:
        assert record.status == SIGN_PENDING_SIGN
        assert record.bitable_record_id is not None
        assert record.granted_at is not None
        row = fake.tables[sign_table]["records"][record.bitable_record_id]
        assert row["档案编号"] == archive.archive_no
        assert row["姓名"] == "张三"
        assert row["级次"] == "公司级"
        assert row["应签人"] == [
            {"id": "u_emp" if record.sign_role == "educatee" else "u_trainer"}
        ]
    queued = await list_deliveries(shared_session_factory, archive.id)
    sign_cards = [row for row in queued if row.card_type == CARD_SIGN]
    assert len(sign_cards) == 2
    for card in sign_cards:
        assert card.audience in ("employee", "company_trainer")
        payload = card.payload or {}
        assert payload["record_id"]
        assert payload["level_code"] == "company"

    # 再跑一轮：不重复建行、不重复排卡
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
    async with shared_session_factory() as db:
        archived = await repository.get_archive(db, archive.id)
        assert archived is not None
        await sign_flow.begin_signing(
            db,
            archive=archived,
            row=next(
                r
                for r in await repository.list_level_progress(db, archive.id)
                if r.level_code == "company"
            ),
            levels=await repository.list_level_progress(db, archive.id),
            at=now_fn(),
        )
        await db.commit()
    settings = await load_settings(db_session)

    stats = await sign_flow.build_sign_rows(shared_session_factory, client, settings)

    # 员工行照常建；培训师账号没解析——不建行、不发卡、也不算失败
    assert stats.rows_built == 1
    assert stats.failed == 0
    async with shared_session_factory() as db:
        records = await repository.list_sign_records(db, archive.id, level_code="company")
    by_role = {r.sign_role: r for r in records}
    assert by_role["educator"].bitable_record_id is None
    assert by_role["educator"].attempts == 0
    queued = await list_deliveries(shared_session_factory, archive.id)
    assert len([card for card in queued if card.card_type == CARD_SIGN]) == 1


async def test_build_failure_exhausts_and_flags(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
) -> None:
    fake, client, archive = await _sign_scene(
        db_session, shared_session_factory, archive_factory, tag="fail"
    )
    async with shared_session_factory() as db:
        archived = await repository.get_archive(db, archive.id)
        assert archived is not None
        await sign_flow.begin_signing(
            db,
            archive=archived,
            row=next(
                r
                for r in await repository.list_level_progress(db, archive.id)
                if r.level_code == "company"
            ),
            levels=await repository.list_level_progress(db, archive.id),
            at=now_fn(),
        )
        await db.commit()
    settings = await load_settings(db_session)
    failing: Any = _FailingCreate(client, "rejected")

    for _ in range(sign_flow.SIGN_MAX_ATTEMPTS):
        stats = await sign_flow.build_sign_rows(shared_session_factory, failing, settings)
    assert stats.exhausted >= 1
    async with shared_session_factory() as db:
        records = await repository.list_sign_records(db, archive.id, level_code="company")
        assert all(r.attempts == sign_flow.SIGN_MAX_ATTEMPTS for r in records)
        assert all(r.error is not None for r in records)
        refreshed = await repository.get_archive(db, archive.id)
        assert refreshed is not None
        # 同 code 组只留一条标记（M2 口径），指向其中一个失败点
        assert any(
            issue.get("code") == Issue.SIGN_ROW_NOT_BUILT.value
            for issue in (refreshed.issues or [])
        )


async def test_transport_failure_does_not_burn_attempts(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
) -> None:
    fake, client, archive = await _sign_scene(
        db_session, shared_session_factory, archive_factory, tag="net"
    )
    async with shared_session_factory() as db:
        archived = await repository.get_archive(db, archive.id)
        assert archived is not None
        await sign_flow.begin_signing(
            db,
            archive=archived,
            row=next(
                r
                for r in await repository.list_level_progress(db, archive.id)
                if r.level_code == "company"
            ),
            levels=await repository.list_level_progress(db, archive.id),
            at=now_fn(),
        )
        await db.commit()
    settings = await load_settings(db_session)
    broken: Any = _FailingCreate(client, "transport")

    stats = await sign_flow.build_sign_rows(shared_session_factory, broken, settings)

    assert stats.breaker_tripped is True
    assert stats.rows_built == 0
    async with shared_session_factory() as db:
        records = await repository.list_sign_records(db, archive.id, level_code="company")
        assert all(r.attempts == 0 for r in records)





# ── 手动重发签字卡 ──


async def _built_scene(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
    *,
    tag: str,
) -> tuple[FakeBitable, BitableClient, Any]:
    fake, client, archive = await _sign_scene(
        db_session, shared_session_factory, archive_factory, tag=tag
    )
    async with shared_session_factory() as db:
        archived = await repository.get_archive(db, archive.id)
        assert archived is not None
        await sign_flow.begin_signing(
            db,
            archive=archived,
            row=next(
                r
                for r in await repository.list_level_progress(db, archive.id)
                if r.level_code == "company"
            ),
            levels=await repository.list_level_progress(db, archive.id),
            at=now_fn(),
        )
        await db.commit()
    settings = await load_settings(db_session)
    await sign_flow.build_sign_rows(shared_session_factory, client, settings)
    return fake, client, archive


async def test_resend_queues_the_next_edition(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
    db_client: Any,
) -> None:
    _fake, _client, archive = await _built_scene(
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
    _fake, _client, archive = await _built_scene(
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
    """推送开关＝产生外部效果的总开关：关着时建行照做，但不授权、不排卡。"""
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

    assert stats.rows_built == 2  # 建行照做（写中转表不受推送开关约束）
    assert stats.cards_queued == 0  # 不排卡
    async with shared_session_factory() as db:
        records = {r.sign_role: r for r in await repository.list_sign_records(db, archive.id, level_code="company")}
    cards = await list_deliveries(shared_session_factory, archive.id)
    for record in records.values():
        assert record.bitable_record_id is not None  # 行建了
        assert record.granted_at is None  # 没授权
    assert not [card for card in cards if card.card_type == CARD_SIGN]
