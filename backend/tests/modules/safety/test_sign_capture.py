"""轮询取证与校验（M4，06 卡）：下载存图、三道校验、退回、放行、上岗证取证。

飞书用内存假件（FakeBitable）站在 HTTP 边界上模拟；签名图用程序合成的粗/细笔画
PNG（判定器夹具，同 test_sign_detect），文件存储落到 tmp_path（monkeypatch 本地根）。
"""

from __future__ import annotations

import hashlib
import io
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import file_storage
from app.core.time import APP_TZ, now
from app.modules.safety import repository
from app.modules.safety.constants import (
    AUDIENCE_SAFETY_OFFICE,
    CARD_FINAL,
    CARD_SIGN,
    CARD_TASK,
    LEVEL_PENDING_SIGN,
    SIGN_CAPTURED,
    SIGN_MISMATCHED,
    SIGN_PENDING_SIGN,
    Issue,
    make_issue,
    sign_issue_field,
)
from app.modules.safety.feishu.bitable_client import BitableClient
from app.modules.safety.models import ArchiveChangeLog, SignatureReturn
from app.modules.safety.service import sign_capture, sign_flow
from app.modules.safety.service.base_access import setup_access
from app.modules.safety.service.change_log import Operator
from app.modules.safety.service.config import load_settings
from app.modules.safety.service.sign_detect import analyze_signature
from app.modules.safety.service.transit_sync import SessionFactory
from tests.modules.safety.conftest import make_test_user
from tests.modules.safety.fake_bitable import FakeBitable
from tests.modules.safety.test_base_access import bootstrapped
from tests.modules.safety.test_card_sender import deliveries as list_deliveries

OPERATOR = Operator.from_user(make_test_user())
SIGNED_AT_MS = 1796717912000


def signature_png(stroke_width: int) -> bytes:
    """合成一张签名图：一横两竖，透明底。"""
    img = Image.new("LA", (240, 120), (0, 0))
    draw = ImageDraw.Draw(img)
    draw.line([(20, 60), (220, 60)], fill=(255, 255), width=stroke_width)
    draw.line([(60, 20), (60, 100)], fill=(255, 255), width=stroke_width)
    draw.line([(160, 20), (160, 100)], fill=(255, 255), width=stroke_width)
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


async def _no_sleep(_seconds: float) -> None:
    return None


async def _capture_scene(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
    *,
    tag: str,
    level: str = "company",
    manager_account: str | None = "u_manager",
) -> tuple[FakeBitable, BitableClient, Any]:
    """授权方案＋推送开着＋公司级两个签字点已建行已授权（可以开始签字）。"""
    fake = FakeBitable()
    client = await bootstrapped(db_session, fake)
    await setup_access(db_session, client, operator=OPERATOR)
    await repository.upsert_raw_settings(
        db_session,
        {
            "push.enabled": "true",
            "archive.gray_departments": '["M1TEST-部门"]',
        },
    )
    archive = await archive_factory(
        tag=f"capture-{tag}",
        suffix="01",
        name="张三",
        level=level,
        extra={
            "feishu_user_id": "u_emp",
            "company_trainer_feishu_user_id": "u_trainer",
            "department_trainer_feishu_user_id": "u_trainer",
            "team_trainer_feishu_user_id": "u_trainer",
            "department_manager_feishu_user_id": manager_account,
            "department_manager_name": "王经理",
        },
    )
    async with shared_session_factory() as db:
        stored = await repository.get_archive(db, archive.id)
        assert stored is not None
        if level == "work_cert":
            # 三级都已完成（上岗证点不挂在任何级次行上，直接开点）
            stored.overall_status = "待签上岗证"
            for row in await repository.list_level_progress(db, archive.id):
                row.level_status = "已完成"
                row.level_completed_date = now().date()
            await sign_flow.open_work_cert_point(db, stored, at=now())
        else:
            await sign_flow.begin_signing(
                db,
                archive=stored,
                row=next(
                    r
                    for r in await repository.list_level_progress(db, archive.id)
                    if r.level_code == level
                ),
                levels=await repository.list_level_progress(db, archive.id),
                at=now(),
            )
        await db.commit()
    settings = await load_settings(db_session)
    await sign_flow.build_sign_rows(shared_session_factory, client, settings)
    return fake, client, archive


async def _records(
    shared_session_factory: SessionFactory, archive_id: uuid.UUID, level: str = "company"
) -> dict[str, Any]:
    async with shared_session_factory() as db:
        records = await repository.list_sign_records(db, archive_id, level_code=level)
        return {r.sign_role: r for r in records}


async def _capture(
    shared_session_factory: SessionFactory, client: BitableClient, fake: FakeBitable
) -> sign_capture.CaptureStats:
    async with shared_session_factory() as db:
        settings = await load_settings(db)
    return await sign_capture.capture_signatures(
        shared_session_factory, client, settings, sleeper=_no_sleep
    )


async def test_handwritten_captures_and_releases(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
    patch_cards: Any,
    storage_root: Path,
) -> None:
    fake, client, archive = await _capture_scene(
        db_session, shared_session_factory, archive_factory, tag="ok"
    )
    settings = await load_settings(db_session)
    sign_table = settings.bitable_table_ids["sign"]
    records = await _records(shared_session_factory, archive.id)
    png = signature_png(3)
    for role, signer in (("educatee", "u_emp"), ("educator", "u_trainer")):
        fake.sign_record(
            settings.bitable_app_token,
            sign_table,
            records[role].bitable_record_id or "",
            png=png,
            signer_id=signer,
            updated_at_ms=SIGNED_AT_MS,
        )

    stats = await _capture(shared_session_factory, client, fake)

    assert (stats.captured, stats.levels_completed) == (2, 1)
    async with shared_session_factory() as db:
        stored = {r.sign_role: r for r in await repository.list_sign_records(db, archive.id, level_code="company")}
        levels = await repository.list_level_progress(db, archive.id)
        refreshed = await repository.get_archive(db, archive.id)
        cards = await repository.list_card_deliveries(db, archive.id)
    row = next(r for r in levels if r.level_code == "company")
    assert row.level_status == "已完成"
    assert row.level_completed_date is not None  # 完成日＝签字齐那天
    assert refreshed is not None and refreshed.current_level == "department"
    for role, signer in (("educatee", "u_emp"), ("educator", "u_trainer")):
        record = stored[role]
        assert record.status == SIGN_CAPTURED
        assert record.signer_user_id == signer
        assert record.signed_at is not None
        assert record.sha256 == hashlib.sha256(png).hexdigest()
        data = file_storage.read_object("safety", record.storage_key or "")
        assert data is not None and data[0] == png
    # 放行：部门级任务卡已排队
    assert any(card.card_type == CARD_TASK and card.level_code == "department" for card in cards)


async def test_same_signature_is_not_processed_twice(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
    patch_cards: Any,
    storage_root: Path,
) -> None:
    fake, client, archive = await _capture_scene(
        db_session, shared_session_factory, archive_factory, tag="same"
    )
    settings = await load_settings(db_session)
    records = await _records(shared_session_factory, archive.id)
    fake.sign_record(
        settings.bitable_app_token,
        settings.bitable_table_ids["sign"],
        records["educatee"].bitable_record_id or "",
        png=signature_png(3),
        signer_id="u_emp",
        updated_at_ms=SIGNED_AT_MS,
    )
    await _capture(shared_session_factory, client, fake)
    async with shared_session_factory() as db:
        logs = (
            (
                await db.execute(
                    select(ArchiveChangeLog).where(ArchiveChangeLog.archive_id == archive.id)
                )
            )
            .scalars()
            .all()
        )
    count = len(logs)

    stats = await _capture(shared_session_factory, client, fake)

    assert stats.captured == 0
    async with shared_session_factory() as db:
        logs_again = (
            (
                await db.execute(
                    select(ArchiveChangeLog).where(ArchiveChangeLog.archive_id == archive.id)
                )
            )
            .scalars()
            .all()
        )
    assert len(logs_again) == count  # 同一条签名不重复处理


async def test_typed_signature_is_cleared_and_returned(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
    patch_cards: Any,
    storage_root: Path,
) -> None:
    fake, client, archive = await _capture_scene(
        db_session, shared_session_factory, archive_factory, tag="typed"
    )
    settings = await load_settings(db_session)
    sign_table = settings.bitable_table_ids["sign"]
    records = await _records(shared_session_factory, archive.id)
    typed_png = signature_png(14)  # 粗印刷体：阈值 5.8 之上
    fake.sign_record(
        settings.bitable_app_token,
        sign_table,
        records["educatee"].bitable_record_id or "",
        png=typed_png,
        signer_id="u_emp",
        updated_at_ms=SIGNED_AT_MS,
    )

    stats = await _capture(shared_session_factory, client, fake)

    assert stats.returned == 1
    records = await _records(shared_session_factory, archive.id)
    record = records["educatee"]
    assert record.status == SIGN_PENDING_SIGN
    assert record.return_count == 1
    assert record.storage_key is None  # 正式签名图不算数
    # 退回记录里留了被清除的图
    async with shared_session_factory() as db:
        returns = (
            (
                await db.execute(
                    select(SignatureReturn).where(SignatureReturn.sign_record_id == record.id)
                )
            )
            .scalars()
            .all()
        )
    assert len(returns) == 1
    kept = file_storage.read_object("safety", returns[0].removed_storage_key or "")
    assert kept is not None and kept[0] == typed_png  # 被清除的图也留存
    # 飞书侧签名已清除
    row = await client.get_record(
        settings.bitable_app_token, sign_table, record.bitable_record_id or ""
    )
    assert "签字" not in (row.get("fields") or {})
    # 退回卡已排队（签字卡加原因行）
    cards = await list_deliveries(shared_session_factory, archive.id)
    return_cards = [
        card
        for card in cards
        if card.card_type == CARD_SIGN and (card.payload or {}).get("reason")
    ]
    assert len(return_cards) == 1

    # 本人手写重签：取证通过，退回次数保留
    fake.sign_record(
        settings.bitable_app_token,
        sign_table,
        record.bitable_record_id or "",
        png=signature_png(3),
        signer_id="u_emp",
        updated_at_ms=SIGNED_AT_MS + 60_000,
    )
    await _capture(shared_session_factory, client, fake)
    records = await _records(shared_session_factory, archive.id)
    assert records["educatee"].status == SIGN_CAPTURED
    assert records["educatee"].return_count == 1  # 历史保留


async def test_typed_returns_stop_at_limit(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
    patch_cards: Any,
    storage_root: Path,
) -> None:
    fake, client, archive = await _capture_scene(
        db_session, shared_session_factory, archive_factory, tag="limit"
    )
    settings = await load_settings(db_session)
    sign_table = settings.bitable_table_ids["sign"]
    records = await _records(shared_session_factory, archive.id)
    record = records["educatee"]
    for round_no in range(3):  # 上限 3：每次都签输入签字
        fake.sign_record(
            settings.bitable_app_token,
            sign_table,
            record.bitable_record_id or "",
            png=signature_png(14),
            signer_id="u_emp",
            updated_at_ms=SIGNED_AT_MS + round_no * 60_000,
        )
        await _capture(shared_session_factory, client, fake)

    records = await _records(shared_session_factory, archive.id)
    assert records["educatee"].return_count == 3
    async with shared_session_factory() as db:
        refreshed = await repository.get_archive(db, archive.id)
        assert refreshed is not None
        assert make_issue(
            Issue.SIGN_TYPED_REJECTED, sign_issue_field("company", "educatee")
        ) in (refreshed.issues or [])
    # 到上限后不再发退回卡：三轮共 2 张退回卡（第 3 轮只标异常）
    cards = await list_deliveries(shared_session_factory, archive.id)
    return_cards = [
        card
        for card in cards
        if card.card_type == CARD_SIGN and (card.payload or {}).get("reason")
    ]
    assert len(return_cards) == 2


async def test_modifier_mismatch_marks_and_recovers(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
    patch_cards: Any,
    storage_root: Path,
) -> None:
    fake, client, archive = await _capture_scene(
        db_session, shared_session_factory, archive_factory, tag="mismatch"
    )
    settings = await load_settings(db_session)
    sign_table = settings.bitable_table_ids["sign"]
    records = await _records(shared_session_factory, archive.id)
    record = records["educatee"]
    fake.sign_record(
        settings.bitable_app_token,
        sign_table,
        record.bitable_record_id or "",
        png=signature_png(3),
        signer_id="u_trainer",  # 不是应签人
        signer_name="许垚鹏",
        updated_at_ms=SIGNED_AT_MS,
    )

    stats = await _capture(shared_session_factory, client, fake)

    assert stats.mismatched == 1
    records = await _records(shared_session_factory, archive.id)
    assert records["educatee"].status == SIGN_MISMATCHED
    async with shared_session_factory() as db:
        refreshed = await repository.get_archive(db, archive.id)
        assert refreshed is not None
        assert make_issue(
            Issue.SIGN_MISMATCHED, sign_issue_field("company", "educatee")
        ) in (refreshed.issues or [])
    # 平台没动这一行：签名还在
    row = await client.get_record(
        settings.bitable_app_token, sign_table, record.bitable_record_id or ""
    )
    assert "签字" in (row.get("fields") or {})

    # 应签人本人重签（修改人变回本人）→ 下一轮自动重新校验通过
    fake.sign_record(
        settings.bitable_app_token,
        sign_table,
        record.bitable_record_id or "",
        png=signature_png(3),
        signer_id="u_emp",
        updated_at_ms=SIGNED_AT_MS + 120_000,
    )
    stats = await _capture(shared_session_factory, client, fake)
    assert stats.captured >= 1
    records = await _records(shared_session_factory, archive.id)
    assert records["educatee"].status == SIGN_CAPTURED


async def test_tampered_row_is_flagged(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
    patch_cards: Any,
    storage_root: Path,
) -> None:
    fake, client, archive = await _capture_scene(
        db_session, shared_session_factory, archive_factory, tag="tamper"
    )
    settings = await load_settings(db_session)
    sign_table = settings.bitable_table_ids["sign"]
    records = await _records(shared_session_factory, archive.id)
    record = records["educatee"]
    fake.sign_record(
        settings.bitable_app_token,
        sign_table,
        record.bitable_record_id or "",
        png=signature_png(3),
        signer_id="u_emp",
        updated_at_ms=SIGNED_AT_MS,
    )
    # 签完之后改了行上的「级次」
    fake.tables[sign_table]["records"][record.bitable_record_id or ""]["级次"] = "班组级"

    stats = await _capture(shared_session_factory, client, fake)

    assert stats.mismatched == 1
    records = await _records(shared_session_factory, archive.id)
    assert records["educatee"].status == SIGN_MISMATCHED
    assert records["educatee"].error is not None and "级次被改" in (records["educatee"].error or "")


async def test_uncertain_verdict_is_captured_with_flag(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
    patch_cards: Any,
    storage_root: Path,
) -> None:
    fake, client, archive = await _capture_scene(
        db_session, shared_session_factory, archive_factory, tag="uncertain"
    )
    settings = await load_settings(db_session)
    sign_table = settings.bitable_table_ids["sign"]
    records = await _records(shared_session_factory, archive.id)
    png = signature_png(5)
    measured = analyze_signature(png)["stroke_width"]
    # 阈值压到实测值上方 0.5、带宽 1.0：样本落进不确定带
    async with shared_session_factory() as db:
        await repository.upsert_raw_settings(
            db,
            {
                "sign.typed_stroke_threshold": f"{measured + 0.5:.3f}",
                "sign.typed_uncertain_band": "1.0",
            },
        )
        await db.commit()
    fake.sign_record(
        settings.bitable_app_token,
        sign_table,
        records["educatee"].bitable_record_id or "",
        png=png,
        signer_id="u_emp",
        updated_at_ms=SIGNED_AT_MS,
    )

    stats = await _capture(shared_session_factory, client, fake)

    assert stats.captured == 1
    records = await _records(shared_session_factory, archive.id)
    assert records["educatee"].status == SIGN_CAPTURED
    assert records["educatee"].uncertain is True  # 按手写放行＋标「判定不确定」


async def test_work_cert_capture_writes_date_and_queues_final_card(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
    patch_cards: Any,
    storage_root: Path,
) -> None:
    fake, client, archive = await _capture_scene(
        db_session,
        shared_session_factory,
        archive_factory,
        tag="wc",
        level="work_cert",
        manager_account="u_manager",
    )
    settings = await load_settings(db_session)
    sign_table = settings.bitable_table_ids["sign"]
    records = await _records(shared_session_factory, archive.id, level="work_cert")
    record = records["manager"]
    approved_ms = 1796718000000
    fake.sign_record(
        settings.bitable_app_token,
        sign_table,
        record.bitable_record_id or "",
        png=signature_png(3),
        signer_id="u_manager",
        updated_at_ms=SIGNED_AT_MS,
    )
    # 部门经理在同一行填了批准上岗日期
    fake.tables[sign_table]["records"][record.bitable_record_id or ""]["批准上岗日期"] = approved_ms

    stats = await _capture(shared_session_factory, client, fake)

    assert stats.work_certs_signed == 1
    async with shared_session_factory() as db:
        refreshed = await repository.get_archive(db, archive.id)
        cards = await repository.list_card_deliveries(db, archive.id)
    assert refreshed is not None
    from datetime import datetime as dt

    expected = dt.fromtimestamp(approved_ms / 1000, tz=APP_TZ).date()
    assert refreshed.approved_work_date == expected
    final_cards = [card for card in cards if card.card_type == CARD_FINAL]
    assert len(final_cards) == 1
    assert final_cards[0].audience == AUDIENCE_SAFETY_OFFICE


async def test_work_cert_date_defaults_to_signed_date(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
    patch_cards: Any,
    storage_root: Path,
) -> None:
    fake, client, archive = await _capture_scene(
        db_session,
        shared_session_factory,
        archive_factory,
        tag="wcdate",
        level="work_cert",
    )
    settings = await load_settings(db_session)
    records = await _records(shared_session_factory, archive.id, level="work_cert")
    fake.sign_record(
        settings.bitable_app_token,
        settings.bitable_table_ids["sign"],
        records["manager"].bitable_record_id or "",
        png=signature_png(3),
        signer_id="u_manager",
        updated_at_ms=SIGNED_AT_MS,  # 没填批准上岗日期
    )

    await _capture(shared_session_factory, client, fake)

    async with shared_session_factory() as db:
        refreshed = await repository.get_archive(db, archive.id)
    assert refreshed is not None
    expected = datetime.fromtimestamp(SIGNED_AT_MS / 1000, tz=APP_TZ).date()
    assert refreshed.approved_work_date == expected  # 空则用签字那天


async def test_download_failure_does_not_break_the_round(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
    patch_cards: Any,
    storage_root: Path,
) -> None:
    fake, client, archive = await _capture_scene(
        db_session, shared_session_factory, archive_factory, tag="dlfail"
    )
    settings = await load_settings(db_session)
    sign_table = settings.bitable_table_ids["sign"]
    records = await _records(shared_session_factory, archive.id)
    # 两行都签了；其中一行的附件字节被假件丢掉（下载 404）
    fake.sign_record(
        settings.bitable_app_token,
        sign_table,
        records["educatee"].bitable_record_id or "",
        png=signature_png(3),
        signer_id="u_emp",
        updated_at_ms=SIGNED_AT_MS,
    )
    fake.sign_record(
        settings.bitable_app_token,
        sign_table,
        records["educator"].bitable_record_id or "",
        png=signature_png(3),
        signer_id="u_trainer",
        updated_at_ms=SIGNED_AT_MS,
    )
    lost_token = fake.tables[sign_table]["records"][
        records["educator"].bitable_record_id or ""
    ]["签字"][0]["file_token"]
    fake.medias.pop(lost_token)

    stats = await _capture(shared_session_factory, client, fake)

    assert stats.errors >= 1
    assert stats.breaker_tripped is False  # 业务失败不熔断
    records = await _records(shared_session_factory, archive.id)
    assert records["educatee"].status == SIGN_CAPTURED  # 另一行照常取证
    assert records["educator"].status == LEVEL_PENDING_SIGN or records[
        "educator"
    ].status == SIGN_PENDING_SIGN
    assert records["educator"].error is not None
