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
    SIGN_ROW_PENDING,
    SIGN_VOIDED,
    Issue,
)
from app.modules.safety.feishu.bitable_client import BitableClient
from app.modules.safety.feishu.client import FeishuError
from app.modules.safety.models import SignRecord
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


async def test_a_lost_create_response_adopts_the_existing_row(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
) -> None:
    """建行请求发出但响应丢了：重试前按（档案、级次、签字点）查到已有行，复用不重建。"""
    fake, client, archive = await _sign_scene(
        db_session, shared_session_factory, archive_factory, tag="adopt"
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
    sign_table = settings.bitable_table_ids["sign"]
    # 模拟上次请求已成功、响应丢失：行已经在签字表里，平台记录还不知道 record_id
    fake.tables[sign_table]["records"]["rec_lost"] = {
        "档案编号": archive.archive_no,
        "姓名": "张三",
        "级次": "公司级",
        "签字点": "受教育人",
        "应签人": [{"id": "u_emp"}],
    }

    stats = await sign_flow.build_sign_rows(shared_session_factory, client, settings)

    assert fake.calls("create_record") == 1  # 只真建了教育人那一行
    assert (stats.rows_built, stats.cards_queued) == (2, 2)  # 复用的行也算「建好」
    async with shared_session_factory() as db:
        records = {
            r.sign_role: r
            for r in await repository.list_sign_records(db, archive.id, level_code="company")
        }
    assert records["educatee"].bitable_record_id == "rec_lost"  # 复用已有行
    assert records["educatee"].status == SIGN_PENDING_SIGN
    assert records["educatee"].granted_at is not None
    assert fake.tables[sign_table]["records"].get("rec_lost") is not None  # 没有第二行


async def test_adopt_scans_past_the_first_page_and_matches_the_signer(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
) -> None:
    """建行查重翻页取全＋核对应签人：目标行在第二页也能认领；应签人不符的行不复用（M5 整改 #5）。"""
    fake, client, archive = await _sign_scene(
        db_session, shared_session_factory, archive_factory, tag="adoptpage"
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
    sign_table = settings.bitable_table_ids["sign"]
    # 101 行同（档案、级次、签字点）但应签人是别人的行——旧行删行失败留下的残迹；
    # 目标行（应签人相符）插在最后，落在第二页
    for n in range(101):
        fake.tables[sign_table]["records"][f"rec_wrong_{n}"] = {
            "档案编号": archive.archive_no,
            "姓名": "张三",
            "级次": "公司级",
            "签字点": "受教育人",
            "应签人": [{"id": "u_other"}],
        }
    fake.tables[sign_table]["records"]["rec_target"] = {
        "档案编号": archive.archive_no,
        "姓名": "张三",
        "级次": "公司级",
        "签字点": "受教育人",
        "应签人": [{"id": "u_emp"}],
    }

    stats = await sign_flow.build_sign_rows(shared_session_factory, client, settings)

    assert fake.calls("search") >= 2  # 翻页取全，没有停在第一页
    assert fake.calls("create_record") == 1  # 只真建了教育人那一行
    assert (stats.rows_built, stats.cards_queued) == (2, 2)
    async with shared_session_factory() as db:
        records = {
            r.sign_role: r
            for r in await repository.list_sign_records(db, archive.id, level_code="company")
        }
    assert records["educatee"].bitable_record_id == "rec_target"  # 认领的是应签人相符的那行


async def test_a_row_with_a_different_signer_is_not_adopted(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
) -> None:
    """旧行应签人不符：不复用，正常建新行（M5 整改 #5）。"""
    fake, client, archive = await _sign_scene(
        db_session, shared_session_factory, archive_factory, tag="adoptwrong"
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
    sign_table = settings.bitable_table_ids["sign"]
    fake.tables[sign_table]["records"]["rec_old_mgr"] = {
        "档案编号": archive.archive_no,
        "姓名": "张三",
        "级次": "公司级",
        "签字点": "受教育人",
        "应签人": [{"id": "u_former"}],  # 旧经理删行失败留下的行
    }

    stats = await sign_flow.build_sign_rows(shared_session_factory, client, settings)

    assert fake.calls("create_record") == 2  # 两行都真建了，旧行没被认领
    assert (stats.rows_built, stats.cards_queued) == (2, 2)
    async with shared_session_factory() as db:
        records = {
            r.sign_role: r
            for r in await repository.list_sign_records(db, archive.id, level_code="company")
        }
    assert records["educatee"].bitable_record_id != "rec_old_mgr"
    assert records["educatee"].bitable_record_id in fake.tables[sign_table]["records"]


async def test_a_failed_lookup_still_builds(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
) -> None:
    """建行查重失败：按「无已有行」处理，正常建行（M5 整改 #5）。"""
    fake, client, archive = await _sign_scene(
        db_session, shared_session_factory, archive_factory, tag="adoptfail"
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
    fake.fail_next("search", 1254290, times=5)

    stats = await sign_flow.build_sign_rows(shared_session_factory, client, settings)

    assert (stats.rows_built, stats.cards_queued) == (2, 2)


async def test_voided_rows_do_not_enter_the_build_batch(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
) -> None:
    """作废行不进建行批次：换人留下的旧行（已建行、没授权过）不再被授权、排卡（M5 整改 #1 连带缺陷）。"""
    fake, client, archive = await _sign_scene(
        db_session, shared_session_factory, archive_factory, tag="voidbuild"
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
    # 第一轮：推送关着建行——行建好、但没授权没排卡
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
    # 开推送再跑：作废行不该被授权、更不该领走签字卡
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
    assert certs["educatee"].granted_at is None  # 作废行没被授权
    assert certs["educator"].granted_at is not None  # 活行照常授权
    assert len(cards) == 1  # 只有教育人的卡；作废行没有领走版次
    assert (certs["educator"].card_edition or 0) == 1


async def test_orphaned_pending_rows_do_not_fill_the_build_batch(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
) -> None:
    """指向已删（或不存在）档案的「待建行」记录不进建行批次（开发库 24 条孤儿的教训）。"""
    fake, client, archive = await _sign_scene(
        db_session, shared_session_factory, archive_factory, tag="orphan"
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
