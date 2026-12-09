"""终审归档与更正联动（M4，07 卡）：确认归档的硬条件与入档即固定、重置签字点、换人作废重签。

飞书用内存假件；点击用 card_actions 的假回调（test_card_actions_flow 的工具）。
"""

from __future__ import annotations

import json
import uuid
from datetime import date
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.time import now
from app.modules.safety import repository
from app.modules.safety.constants import (
    AUDIENCE_SAFETY_OFFICE,
    CARD_CERT_RESULT,
    CARD_FINAL,
    CARD_TRAINER_NOTICE,
    SIGN_CAPTURED,
    SIGN_ROW_PENDING,
    SIGN_VOIDED,
    STATUS_ARCHIVED,
    make_issue,
    sign_issue_field,
)
from app.modules.safety.models import SignRecord
from app.modules.safety.service import sign_flow
from app.modules.safety.service.base_access import setup_access
from app.modules.safety.service.change_log import Operator
from app.modules.safety.service.config import load_settings
from app.modules.safety.service.outbox import enqueue_card
from app.modules.safety.service.transit_sync import SessionFactory
from tests.modules.safety.conftest import make_test_user
from tests.modules.safety.fake_bitable import FakeBitable
from tests.modules.safety.test_base_access import bootstrapped, patched_client
from tests.modules.safety.test_card_actions_flow import DONE, REJECTED, click, process
from tests.modules.safety.test_card_sender import deliveries as list_deliveries

OPERATOR = Operator.from_user(make_test_user())
SAFETY_USER = "u_safety"


async def _seven_captured_scene(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
    *,
    tag: str,
) -> tuple[FakeBitable, Any, Any]:
    """授权方案＋档案三级完成＋七个签字点全部「已取证」＋终审卡已发（可点击）。"""
    fake = FakeBitable()
    client = await bootstrapped(db_session, fake)
    await setup_access(db_session, client, operator=OPERATOR)
    await repository.upsert_raw_settings(db_session, {"push.enabled": "true"})
    from tests.modules.safety.conftest import add_identity_user

    await add_identity_user(
        db_session, name="安环科张三", employee_no=f"SAFETY-{tag}", feishu_user_id=SAFETY_USER
    )
    archive = await archive_factory(
        tag=f"archive-{tag}",
        suffix="01",
        name="张三",
        level="team",
        extra={
            "feishu_user_id": "u_emp",
            "company_trainer_name": "许垚鹏",
            "company_trainer_feishu_user_id": "u_trainer",
            "department_trainer_name": "李安全",
            "department_trainer_feishu_user_id": "u_trainer",
            "team_trainer_name": "张班长",
            "team_trainer_feishu_user_id": "u_zhang",
            "department_manager_name": "王经理",
            "department_manager_feishu_user_id": "u_manager",
        },
    )
    async with shared_session_factory() as db:
        stored = await repository.get_archive(db, archive.id)
        assert stored is not None
        stored.overall_status = "待签上岗证"
        stored.approved_work_date = date(2026, 12, 8)
        for row in await repository.list_level_progress(db, archive.id):
            row.level_status = "已完成"
            row.level_completed_date = date(2026, 12, 1)
        await sign_flow.open_work_cert_point(db, stored, at=now())
        await db.commit()

    # 七个签字点全部「已取证」（取证机制的细节在 06 卡测，这里只造终审态）
    async with shared_session_factory() as db:
        points = [
            ("company", "educatee"),
            ("company", "educator"),
            ("department", "educatee"),
            ("department", "educator"),
            ("team", "educatee"),
            ("team", "educator"),
        ]
        for level_code, sign_role in points:
            db.add(
                SignRecord(
                    archive_id=archive.id,
                    level_code=level_code,
                    sign_role=sign_role,
                    signee_name="张三",
                    signee_feishu_user_id="u_emp",
                    status=SIGN_CAPTURED,
                )
            )
        work_cert = await repository.get_sign_record(
            db, archive.id, "work_cert", "manager"
        )
        assert work_cert is not None
        work_cert.status = SIGN_CAPTURED
        await db.commit()

    # 终审卡：入队＋标记已发（收件人安环科，给点击用的 message_id）
    async with shared_session_factory() as db:
        await enqueue_card(
            db,
            archive_id=archive.id,
            card_type=CARD_FINAL,
            audience=AUDIENCE_SAFETY_OFFICE,
            dedupe_key=f"final:{archive.id}",
            payload={"recipient": SAFETY_USER},
        )
        await db.commit()
    async with shared_session_factory() as db:
        cards = [
            card
            for card in await repository.list_card_deliveries(db, archive.id)
            if card.card_type == CARD_FINAL
        ]
        card = cards[0]
        card.recipient_feishu_user_id = SAFETY_USER
        card.status = "sent"
        card.message_id = f"om_final_{uuid.uuid4().hex[:8]}"
        await db.commit()
    return fake, client, archive


async def test_confirm_archive_rejects_until_all_seven_captured(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
) -> None:
    fake, _client, archive = await _seven_captured_scene(
        db_session, shared_session_factory, archive_factory, tag="reject"
    )
    # 摘掉一个签字点的取证（上岗证点回待签）
    async with shared_session_factory() as db:
        from app.modules.safety.constants import SIGN_PENDING_SIGN

        records = await repository.list_sign_records(db, archive.id)
        work_cert = next(r for r in records if r.level_code == "work_cert")
        work_cert.status = SIGN_PENDING_SIGN
        await db.commit()
    async with shared_session_factory() as db:
        cards = [
            card
            for card in await repository.list_card_deliveries(db, archive.id)
            if card.card_type == CARD_FINAL
        ]
        delivery = cards[0]

    outcome = await process(
        shared_session_factory,
        click(delivery.message_id or "", user=SAFETY_USER, action="confirm_archive", token=str(delivery.id)),
    )

    assert outcome == REJECTED
    async with shared_session_factory() as db:
        stored = await repository.get_archive(db, archive.id)
        assert stored is not None
        assert stored.overall_status == "待签上岗证"  # 没归档


async def test_confirm_archive_fixes_and_notifies(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
) -> None:
    fake, client, archive = await _seven_captured_scene(
        db_session, shared_session_factory, archive_factory, tag="ok"
    )
    async with shared_session_factory() as db:
        cards = [
            card
            for card in await repository.list_card_deliveries(db, archive.id)
            if card.card_type == CARD_FINAL
        ]
        delivery = cards[0]

    outcome = await process(
        shared_session_factory,
        click(delivery.message_id or "", user=SAFETY_USER, action="confirm_archive", token=str(delivery.id)),
    )

    assert outcome == DONE
    async with shared_session_factory() as db:
        stored = await repository.get_archive(db, archive.id)
        cards = await repository.list_card_deliveries(db, archive.id)
        assert stored is not None
    assert stored.overall_status == STATUS_ARCHIVED
    assert stored.archived_at is not None
    assert stored.archived_by_name == "安环科张三"  # 操作人姓名查身份库（受众映射里没有安环科）
    result_cards = [c for c in cards if c.card_type == CARD_CERT_RESULT]
    notices = [c for c in cards if c.card_type == CARD_TRAINER_NOTICE]
    assert len(result_cards) == 1 and len(notices) == 3
    # 留痕：overall_status／archived_at／操作人各一条
    from tests.modules.safety.test_card_sender import change_logs

    logs = await change_logs(shared_session_factory, archive.id)
    archived_logs = [log for log in logs if log[1] in ("overall_status", "archived_at", "archived_by_name")]
    assert len(archived_logs) == 3
    # 再点一次：幂等（已归档）
    outcome = await process(
        shared_session_factory,
        click(delivery.message_id or "", user=SAFETY_USER, action="confirm_archive", token=str(delivery.id)),
    )
    assert outcome == DONE


async def test_archived_rejects_corrections(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
    db_client: Any,
) -> None:
    fake, _client, archive = await _seven_captured_scene(
        db_session, shared_session_factory, archive_factory, tag="frozen"
    )
    async with shared_session_factory() as db:
        stored = await repository.get_archive(db, archive.id)
        assert stored is not None
        stored.overall_status = STATUS_ARCHIVED
        await db.commit()

    res = await db_client.post(
        f"/api/v1/safety/archives/{archive.id}/corrections",
        json={"reason": "归档后想改", "fields": {"company_trainer_name": "李四"}},
    )
    assert res.status_code == 400
    assert "已归档" in res.json()["message"]


async def test_sign_reset_voids_and_rebuilds(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
    db_client: Any,
) -> None:
    """更正接口重置签字点：旧行作废（删行）、新点待建行，版次接着走。"""
    fake = FakeBitable()
    client = await bootstrapped(db_session, fake)
    await setup_access(db_session, client, operator=OPERATOR)
    await repository.upsert_raw_settings(db_session, {"push.enabled": "true"})
    archive = await archive_factory(
        tag="signreset",
        suffix="01",
        name="张三",
        extra={"feishu_user_id": "u_emp", "company_trainer_feishu_user_id": "u_trainer"},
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
            at=now(),
        )
        await db.commit()
    settings = await load_settings_for(db_session)
    await sign_flow.build_sign_rows(shared_session_factory, client, settings)
    async with shared_session_factory() as db:
        records = {r.sign_role: r for r in await repository.list_sign_records(db, archive.id, level_code="company")}
        old_row_id = records["educatee"].bitable_record_id
        old_edition = records["educatee"].card_edition
        assert old_edition == 1  # 首版卡已排

    with patched_client(client):
        res = await db_client.post(
            f"/api/v1/safety/archives/{archive.id}/corrections",
            json={
                "reason": "签字点异常，重置",
                "sign_resets": [{"level_code": "company", "sign_role": "educatee"}],
            },
        )
    assert res.status_code == 200, res.text

    async with shared_session_factory() as db:
        company_records = await repository.list_sign_records(
            db, archive.id, level_code="company"
        )
    educator = [r for r in company_records if r.sign_role == "educatee"]
    assert len(educator) == 2  # 旧记录作废留档＋新记录待建行
    assert {r.status for r in educator} == {SIGN_VOIDED, SIGN_ROW_PENDING}
    new_record = next(r for r in educator if r.status == SIGN_ROW_PENDING)
    assert new_record.card_edition == old_edition  # 版次接着走，不撞旧卡的键
    # 飞书侧旧行已删
    sign_table = settings.bitable_table_ids["sign"]
    assert old_row_id not in fake.tables[sign_table]["records"]


async def test_trainer_rename_voids_captured_and_rewinds_level(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
    db_client: Any,
) -> None:
    """更正换培训师：已取证的签字也作废、该级回「待签字」，新培训师重建重签。"""
    fake = FakeBitable()
    client = await bootstrapped(db_session, fake)
    await setup_access(db_session, client, operator=OPERATOR)
    await repository.upsert_raw_settings(db_session, {"push.enabled": "true"})
    archive = await archive_factory(
        tag="rename",
        suffix="01",
        name="张三",
        extra={"feishu_user_id": "u_emp", "company_trainer_feishu_user_id": "u_old"},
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
            at=now(),
        )
        await db.commit()
    settings = await load_settings_for(db_session)
    await sign_flow.build_sign_rows(shared_session_factory, client, settings)
    # 两个点都「已取证」→ 级次已完成（取证细节在 06 卡测，这里直接置态走放行）
    from app.modules.safety.service.sign_capture import complete_signed_level

    async with shared_session_factory() as db:
        records = await repository.list_sign_records(db, archive.id, level_code="company")
        for r in records:
            r.status = SIGN_CAPTURED
        stored = await repository.get_archive(db, archive.id)
        assert stored is not None
        levels = await repository.list_level_progress(db, archive.id)
        row = next(r for r in levels if r.level_code == "company")
        await complete_signed_level(db, archive=stored, row=row, levels=levels, at=now())
        await db.commit()
    async with shared_session_factory() as db:
        row = next(
            r for r in await repository.list_level_progress(db, archive.id) if r.level_code == "company"
        )
        assert row.level_status == "已完成"

    with patched_client(client):
        res = await db_client.post(
            f"/api/v1/safety/archives/{archive.id}/corrections",
            json={"reason": "换公司级培训师", "fields": {"company_trainer_name": "新师傅"}},
        )
    assert res.status_code == 200, res.text

    async with shared_session_factory() as db:
        records = await repository.list_sign_records(db, archive.id, level_code="company")
    educator = [r for r in records if r.sign_role == "educator"]
    assert {r.status for r in educator} == {SIGN_VOIDED, SIGN_ROW_PENDING}
    async with shared_session_factory() as db:
        row = next(
            r for r in await repository.list_level_progress(db, archive.id) if r.level_code == "company"
        )
    assert row.level_status == "待签字"  # 该级回「待签字」，等新培训师重签
    # 受教育人的签字没动
    educatee = [r for r in records if r.sign_role == "educatee"]
    assert {r.status for r in educatee} == {SIGN_CAPTURED}


async def load_settings_for(db: AsyncSession) -> Any:
    return await load_settings(db)


# ── 待补正卡的签字触发（08 卡）──


async def test_sign_issues_queue_correction_cards(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
) -> None:
    from app.modules.safety.constants import Issue
    from app.modules.safety.service.correction_cards import queue_correction_cards

    fake = FakeBitable()
    await bootstrapped(db_session, fake)
    await repository.upsert_raw_settings(db_session, {"push.enabled": "true"})
    from tests.modules.safety.conftest import add_hr_employee, add_identity_user

    await add_hr_employee(
        db_session,
        department="M1TEST-signissue-部门",
        position="安全员",
        number="M1T-signissue-HR",
        name="王安环",
    )
    await add_identity_user(
        db_session, name="王安环", employee_no="M1T-signissue-HR", feishu_user_id="u_office"
    )
    archive = await archive_factory(
        tag="signissue",
        suffix="01",
        name="张三",
        issues=[
            make_issue(Issue.SIGN_ROW_NOT_BUILT, sign_issue_field("company", "educatee")),
            make_issue(Issue.SIGN_MISMATCHED, sign_issue_field("company", "educator")),
        ],
    )
    async with shared_session_factory() as db:
        stored = await repository.get_archive(db, archive.id)
        assert stored is not None
        await repository.upsert_raw_settings(
            db,
            {
                "archive.gray_departments": json.dumps(
                    [stored.department], ensure_ascii=False
                ),
                "correction.recipient_name": "王安环",
            },
        )
        await db.commit()

    stats = await queue_correction_cards(shared_session_factory)

    assert stats.queued >= 2
    cards = await list_deliveries(shared_session_factory, archive.id)
    corrections = [card for card in cards if card.card_type == "correction"]
    keys = {card.dedupe_key for card in corrections}
    assert any("SIGN_ROW_NOT_BUILT" in key for key in keys)
    assert any("SIGN_MISMATCHED" in key for key in keys)

    # 再跑一轮：同一异常不重复提醒
    stats_again = await queue_correction_cards(shared_session_factory)
    assert stats_again.queued == 0


# ── 详情接口与签名图读取（09 卡）──


async def test_detail_includes_sign_records_and_image(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
    db_client: Any,
    storage_root: Any,
    patch_cards: Any,
) -> None:
    from app.core import file_storage

    fake = FakeBitable()
    await bootstrapped(db_session, fake)
    archive = await archive_factory(
        tag="detail",
        suffix="01",
        name="张三",
        extra={"feishu_user_id": "u_emp"},
    )
    storage_key = f"signatures/{archive.id}/{uuid.uuid4()}/tok.png"
    png = b"\x89PNG fake bytes"
    file_storage.store_object("safety", storage_key, png, "image/png")
    async with shared_session_factory() as db:
        stored = await repository.get_archive(db, archive.id)
        assert stored is not None
        db.add(
            SignRecord(
                archive_id=archive.id,
                level_code="company",
                sign_role="educatee",
                signee_name="张三",
                status=SIGN_CAPTURED,
                storage_key=storage_key,
                uncertain=True,
            )
        )
        await db.commit()

    res = await db_client.get(f"/api/v1/safety/archives/{archive.id}")
    assert res.status_code == 200
    sign_records = res.json()["data"]["sign_records"]
    assert len(sign_records) == 1
    assert sign_records[0]["status"] == "已取证"
    assert sign_records[0]["uncertain"] is True
    assert res.json()["data"]["archived_by_name"] is None

    # 签名图：原图字节
    sid = sign_records[0]["id"]
    res = await db_client.get(f"/api/v1/safety/archives/{archive.id}/signatures/{sid}/image")
    assert res.status_code == 200
    assert res.content == png

    # 没有签名图的记录 → 404；别的档案的记录 → 404
    res = await db_client.get(
        f"/api/v1/safety/archives/{archive.id}/signatures/{uuid.uuid4()}/image"
    )
    assert res.status_code == 404


async def test_final_card_carries_the_confirm_button(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
    patch_cards: Any,
) -> None:
    """终审卡（排卡后的产物）必须带「确认归档」按钮＋投递标识——归档动作的入口。"""
    import json as json_mod

    from app.modules.safety.service.card_builder import build_card

    fake = FakeBitable()
    await bootstrapped(db_session, fake)
    await repository.upsert_raw_settings(db_session, {"push.enabled": "true"})
    archive = await archive_factory(
        tag="finalbtn", suffix="01", name="张三", level="team", extra={"feishu_user_id": "u_emp"}
    )
    async with shared_session_factory() as db:
        stored = await repository.get_archive(db, archive.id)
        assert stored is not None
        stored.overall_status = "待签上岗证"
        for row in await repository.list_level_progress(db, archive.id):
            row.level_status = "已完成"
        await sign_flow.open_work_cert_point(db, stored, at=now())
        await db.commit()
    settings = await load_settings_for(db_session)
    # 直接造终审卡的出口行（排卡逻辑在 05/06 卡测过）
    from app.modules.safety.service.outbox import enqueue_card, final_key

    async with shared_session_factory() as db:
        await enqueue_card(
            db,
            archive_id=archive.id,
            card_type=CARD_FINAL,
            audience=AUDIENCE_SAFETY_OFFICE,
            dedupe_key=final_key(archive.id),
            payload={"recipient": "u_office", "levels_line": "x", "signs_line": "s"},
        )
        await db.commit()
        cards = [
            card
            for card in await repository.list_card_deliveries(db, archive.id)
            if card.card_type == CARD_FINAL
        ]
        delivery = cards[0]
        levels = await repository.list_level_progress(db, archive.id)

    card = build_card(delivery, stored, levels, settings)
    text = json_mod.dumps(card, ensure_ascii=False)
    assert "confirm_archive" in text
    assert str(delivery.id) in text  # 投递标识在按钮 value 里
    assert "确认归档" in text
