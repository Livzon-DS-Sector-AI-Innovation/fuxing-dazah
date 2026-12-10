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
    SIGN_VOIDED,
    Issue,
    make_issue,
    sign_issue_field,
)
from app.modules.safety.feishu.bitable_client import BitableClient
from app.modules.safety.models import ArchiveChangeLog, SignatureReturn, SignRecord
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


async def test_a_corrupt_image_is_recorded_and_not_retried(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
    patch_cards: Any,
    storage_root: Path,
) -> None:
    """坏图：按取证失败记账（出错信息＋次数）、记住这条签名，同轮另一行照常取证。"""
    fake, client, archive = await _capture_scene(
        db_session, shared_session_factory, archive_factory, tag="corrupt"
    )
    settings = await load_settings(db_session)
    sign_table = settings.bitable_table_ids["sign"]
    records = await _records(shared_session_factory, archive.id)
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
        png=b"not-a-png",  # 损坏的图片字节
        signer_id="u_trainer",
        updated_at_ms=SIGNED_AT_MS,
    )

    stats = await _capture(shared_session_factory, client, fake)

    assert stats.captured == 1  # 手写的那行照常取证通过
    assert stats.errors >= 1 and stats.breaker_tripped is False
    records = await _records(shared_session_factory, archive.id)
    bad = records["educator"]
    assert bad.status == SIGN_PENDING_SIGN  # 没取证，也没回退级次
    assert bad.error is not None and "签名图" in bad.error
    assert bad.attempts == 1  # 失败记账
    assert bad.file_token and bad.signer_user_id == "u_trainer"  # 护栏记住了这条签名

    # 下一轮不再反复下载同一条坏图：把媒体字节丢掉再跑，报错不变（否则会变成取不到件）
    lost_token = fake.tables[sign_table]["records"][
        bad.bitable_record_id or ""
    ]["签字"][0]["file_token"]
    fake.medias.pop(lost_token)
    await _capture(shared_session_factory, client, fake)
    records = await _records(shared_session_factory, archive.id)
    assert records["educator"].error is not None
    assert "签名图" in records["educator"].error
    assert records["educator"].attempts == 1  # 没有重复记账

    # 坏图不静默（M5 整改 #3）：档案上挂「签名图无法读取」异常，卡片和页面看得到
    bad_field = sign_issue_field("company", "educator")
    async with shared_session_factory() as db:
        refreshed = await repository.get_archive(db, archive.id)
    assert refreshed is not None
    assert make_issue(Issue.SIGN_IMAGE_UNREADABLE, bad_field) in (refreshed.issues or [])

    # 本人重签（新 token、手写）：取证通过，异常摘掉
    fake.sign_record(
        settings.bitable_app_token,
        sign_table,
        bad.bitable_record_id or "",
        png=signature_png(3),
        signer_id="u_trainer",
        updated_at_ms=SIGNED_AT_MS + 60_000,
    )
    stats = await _capture(shared_session_factory, client, fake)
    assert stats.captured == 1
    records = await _records(shared_session_factory, archive.id)
    assert records["educator"].status == SIGN_CAPTURED
    async with shared_session_factory() as db:
        refreshed = await repository.get_archive(db, archive.id)
    assert refreshed is not None
    assert make_issue(Issue.SIGN_IMAGE_UNREADABLE, bad_field) not in (refreshed.issues or [])


async def test_a_failed_clear_is_retried_and_exhausts(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
    patch_cards: Any,
    storage_root: Path,
) -> None:
    """清除输入签字失败：不记护栏、不记退回，下一轮重试；用尽标异常（待补正卡由扫描跟上）。"""
    fake, client, archive = await _capture_scene(
        db_session, shared_session_factory, archive_factory, tag="clearfail"
    )
    settings = await load_settings(db_session)
    sign_table = settings.bitable_table_ids["sign"]
    records = await _records(shared_session_factory, archive.id)
    record = records["educatee"]
    fake.sign_record(
        settings.bitable_app_token,
        sign_table,
        record.bitable_record_id or "",
        png=signature_png(14),  # 粗印刷体
        signer_id="u_emp",
        updated_at_ms=SIGNED_AT_MS,
    )
    fake.fail_next("update_record", 1254040, times=1)  # 清除签字的操作失败一次

    first = await _capture(shared_session_factory, client, fake)

    assert first.errors >= 1
    records = await _records(shared_session_factory, archive.id)
    bad = records["educatee"]
    assert bad.status == SIGN_PENDING_SIGN
    assert bad.return_count == 0  # 清除没成功：这条签名不记账（护栏不认它）
    assert bad.attempts == 1 and bad.error is not None
    row = await client.get_record(settings.bitable_app_token, sign_table, record.bitable_record_id or "")
    assert "签字" in (row.get("fields") or {})  # 远端签名还在，下一轮会重试
    cards = await list_deliveries(shared_session_factory, archive.id)
    assert not [c for c in cards if c.card_type == CARD_SIGN and (c.payload or {}).get("reason")]

    # 重试成功：正常走完退回流程
    await _capture(shared_session_factory, client, fake)
    records = await _records(shared_session_factory, archive.id)
    recovered = records["educatee"]
    assert recovered.return_count == 1
    assert recovered.attempts == 0 and recovered.error is None
    row = await client.get_record(settings.bitable_app_token, sign_table, record.bitable_record_id or "")
    assert "签字" not in (row.get("fields") or {})

    # 连续失败到上限（重置场景后重签）：标异常、记住签名不再重试
    fake.sign_record(
        settings.bitable_app_token,
        sign_table,
        record.bitable_record_id or "",
        png=signature_png(14),
        signer_id="u_emp",
        updated_at_ms=SIGNED_AT_MS + 60_000,
    )
    fake.fail_next("update_record", 1254040, times=10)
    for _ in range(sign_flow.SIGN_MAX_ATTEMPTS):
        await _capture(shared_session_factory, client, fake)
    async with shared_session_factory() as db:
        refreshed = await repository.get_archive(db, archive.id)
        assert refreshed is not None
        assert make_issue(
            Issue.SIGN_TYPED_REJECTED, sign_issue_field("company", "educatee")
        ) in (refreshed.issues or [])
    records = await _records(shared_session_factory, archive.id)
    assert records["educatee"].attempts >= sign_flow.SIGN_MAX_ATTEMPTS
    assert records["educatee"].file_token  # 护栏已落库：下一轮不再重复下载重试
    attempts_before = records["educatee"].attempts
    await _capture(shared_session_factory, client, fake)
    records = await _records(shared_session_factory, archive.id)
    assert records["educatee"].attempts == attempts_before  # 不再递增


async def _signed_work_cert_scene(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
    patch_cards: Any,
    storage_root: Path,
    *,
    tag: str,
    approved_ms: int | None = None,
) -> tuple[FakeBitable, BitableClient, Any, Any]:
    """上岗证点已签、已取证、终审卡已发（可在此基础上做「取证后盯行」的改动）。"""
    fake, client, archive = await _capture_scene(
        db_session,
        shared_session_factory,
        archive_factory,
        tag=tag,
        level="work_cert",
        manager_account="u_manager",
    )
    settings = await load_settings(db_session)
    records = await _records(shared_session_factory, archive.id, level="work_cert")
    fake.sign_record(
        settings.bitable_app_token,
        settings.bitable_table_ids["sign"],
        records["manager"].bitable_record_id or "",
        png=signature_png(3),
        signer_id="u_manager",
        updated_at_ms=SIGNED_AT_MS,
    )
    if approved_ms is not None:
        fake.tables[settings.bitable_table_ids["sign"]]["records"][
            records["manager"].bitable_record_id or ""
        ]["批准上岗日期"] = approved_ms
    await _capture(shared_session_factory, client, fake)
    return fake, client, archive, records


async def test_work_cert_date_change_after_capture_is_picked_up(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
    patch_cards: Any,
    storage_root: Path,
) -> None:
    """上岗证取证后经理补填/改批准上岗日期：平台跟着更新并留痕（取证后只读盯行）。"""
    fake, client, archive, records = await _signed_work_cert_scene(
        db_session, shared_session_factory, archive_factory, patch_cards, storage_root, tag="wcwatch"
    )
    settings = await load_settings(db_session)
    sign_table = settings.bitable_table_ids["sign"]
    new_ms = 1799570312000  # 2026-12-15 附近
    fake.tables[sign_table]["records"][records["manager"].bitable_record_id or ""][
        "批准上岗日期"
    ] = new_ms

    await _capture(shared_session_factory, client, fake)

    async with shared_session_factory() as db:
        refreshed = await repository.get_archive(db, archive.id)
        logs = (
            (
                await db.execute(
                    select(ArchiveChangeLog).where(
                        ArchiveChangeLog.archive_id == archive.id,
                        ArchiveChangeLog.field_name == "approved_work_date",
                    )
                )
            )
            .scalars()
            .all()
        )
    from datetime import datetime as dt

    assert refreshed is not None
    assert refreshed.approved_work_date == dt.fromtimestamp(new_ms / 1000, tz=APP_TZ).date()
    assert len(logs) >= 2  # 取证时一条＋盯行更新一条
    records_now = await _records(shared_session_factory, archive.id, level="work_cert")
    assert records_now["manager"].status == SIGN_CAPTURED  # 修改人没变，不算不一致


async def test_work_cert_modifier_change_after_capture_marks_mismatch(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
    patch_cards: Any,
    storage_root: Path,
) -> None:
    """取证后行的修改人变成了别人：标「不一致」＋异常，批准日期不动。"""
    fake, client, archive, records = await _signed_work_cert_scene(
        db_session, shared_session_factory, archive_factory, patch_cards, storage_root, tag="wcmod"
    )
    settings = await load_settings(db_session)
    sign_table = settings.bitable_table_ids["sign"]
    fake.tables[sign_table]["records"][records["manager"].bitable_record_id or ""]["修改人"] = [
        {"id": "u_hacker", "name": "黑客", "type": "user"}
    ]

    await _capture(shared_session_factory, client, fake)

    records_now = await _records(shared_session_factory, archive.id, level="work_cert")
    assert records_now["manager"].status == SIGN_MISMATCHED
    async with shared_session_factory() as db:
        refreshed = await repository.get_archive(db, archive.id)
        assert refreshed is not None
        assert make_issue(
            Issue.SIGN_MISMATCHED, sign_issue_field("work_cert", "manager")
        ) in (refreshed.issues or [])


async def test_final_card_withheld_until_tampered_point_recovers(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
    patch_cards: Any,
    storage_root: Path,
) -> None:
    """发终审卡前复核六个点：有点被改就扣发＋标异常；本人重签恢复后自动（重）发。"""
    fake, client, archive = await _capture_scene(
        db_session, shared_session_factory, archive_factory, tag="recheck"
    )
    settings = await load_settings(db_session)
    sign_table = settings.bitable_table_ids["sign"]
    # 三级完成走不了：这里直接造「待签上岗证」态——公司级两点＋上岗证点，其余两级存量
    async with shared_session_factory() as db:
        stored = await repository.get_archive(db, archive.id)
        assert stored is not None
        stored.overall_status = "待签上岗证"
        for row in await repository.list_level_progress(db, archive.id):
            row.level_status = "已完成"
            row.level_completed_date = now().date()
        await sign_flow.open_work_cert_point(db, stored, at=now())
        await db.commit()
    settings = await load_settings(db_session)
    await sign_flow.build_sign_rows(shared_session_factory, client, settings)
    records = await _records(shared_session_factory, archive.id, level="company")
    wc = await _records(shared_session_factory, archive.id, level="work_cert")
    for role, signer in (("educatee", "u_emp"), ("educator", "u_trainer")):
        fake.sign_record(
            settings.bitable_app_token, sign_table, records[role].bitable_record_id or "",
            png=signature_png(3), signer_id=signer, updated_at_ms=SIGNED_AT_MS,
        )
    fake.sign_record(
        settings.bitable_app_token, sign_table, wc["manager"].bitable_record_id or "",
        png=signature_png(3), signer_id="u_manager", updated_at_ms=SIGNED_AT_MS,
    )
    # 取证之前，公司级教育人的行被人改了修改人
    fake.tables[sign_table]["records"][records["educator"].bitable_record_id or ""]["修改人"] = [
        {"id": "u_hacker", "name": "黑客", "type": "user"}
    ]

    await _capture(shared_session_factory, client, fake)

    async with shared_session_factory() as db:
        cards = await repository.list_card_deliveries(db, archive.id)
        refreshed = await repository.get_archive(db, archive.id)
    assert not [c for c in cards if c.card_type == CARD_FINAL]  # 终审卡被扣发
    tampered = await _records(shared_session_factory, archive.id, level="company")
    assert tampered["educator"].status == SIGN_MISMATCHED
    assert refreshed is not None
    assert make_issue(
        Issue.SIGN_MISMATCHED, sign_issue_field("company", "educator")
    ) in (refreshed.issues or [])

    # 本人重签恢复（新 token、新时间）：取证通过 → 复核通过 → 终审卡自动发出
    fake.sign_record(
        settings.bitable_app_token, sign_table, records["educator"].bitable_record_id or "",
        png=signature_png(3), signer_id="u_trainer", updated_at_ms=SIGNED_AT_MS + 60_000,
    )
    await _capture(shared_session_factory, client, fake)

    async with shared_session_factory() as db:
        cards = await repository.list_card_deliveries(db, archive.id)
        recovered = await repository.list_sign_records(db, archive.id, level_code="company")
    assert [c for c in cards if c.card_type == CARD_FINAL]
    educator = next(r for r in recovered if r.sign_role == "educator")
    assert educator.status == SIGN_CAPTURED


async def test_final_card_retried_after_transient_read_failure(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
    patch_cards: Any,
    storage_root: Path,
) -> None:
    """复核时飞书读失败：本轮不发卡、不标异常；下一轮恢复自动补发且只有一张（M5 整改 #2）。"""
    fake, client, archive = await _capture_scene(
        db_session, shared_session_factory, archive_factory, tag="recheckretry"
    )
    settings = await load_settings(db_session)
    sign_table = settings.bitable_table_ids["sign"]
    await sign_flow.build_sign_rows(shared_session_factory, client, settings)
    # 造「待签上岗证」态：公司级两点＋上岗证点，其余两级存量
    async with shared_session_factory() as db:
        stored = await repository.get_archive(db, archive.id)
        assert stored is not None
        stored.overall_status = "待签上岗证"
        for row in await repository.list_level_progress(db, archive.id):
            row.level_status = "已完成"
            row.level_completed_date = now().date()
        await sign_flow.open_work_cert_point(db, stored, at=now())
        await db.commit()
    settings = await load_settings(db_session)
    await sign_flow.build_sign_rows(shared_session_factory, client, settings)
    records = await _records(shared_session_factory, archive.id, level="company")
    wc = await _records(shared_session_factory, archive.id, level="work_cert")
    # 三个点都签了（行上的证据与即将写入的存证一致，跳过真实取证路径）
    for role, signer in (("educatee", "u_emp"), ("educator", "u_trainer")):
        fake.sign_record(
            settings.bitable_app_token, sign_table, records[role].bitable_record_id or "",
            png=signature_png(3), signer_id=signer, updated_at_ms=SIGNED_AT_MS,
        )
    fake.sign_record(
        settings.bitable_app_token, sign_table, wc["manager"].bitable_record_id or "",
        png=signature_png(3), signer_id="u_manager", updated_at_ms=SIGNED_AT_MS,
    )
    signed_at = sign_capture._ms_to_datetime(SIGNED_AT_MS)
    assert signed_at is not None
    async with shared_session_factory() as db:
        for role, signer in (("educatee", "u_emp"), ("educator", "u_trainer")):
            row = fake.tables[sign_table]["records"][records[role].bitable_record_id or ""]
            rec = await repository.get_sign_record_by_id(db, records[role].id)
            assert rec is not None
            rec.status = SIGN_CAPTURED
            rec.file_token = row["签字"][0]["file_token"]
            rec.signer_user_id = signer
            rec.signed_at = signed_at
        row = fake.tables[sign_table]["records"][wc["manager"].bitable_record_id or ""]
        rec = await repository.get_sign_record_by_id(db, wc["manager"].id)
        assert rec is not None
        rec.status = SIGN_CAPTURED
        rec.file_token = row["签字"][0]["file_token"]
        rec.signer_user_id = "u_manager"
        rec.signed_at = signed_at
        await db.commit()

    # 第 1 轮：补发出口的复核两读失败（盯行那一次放行）——读失败不算不一致
    fake.fail_next("get_record", 999, skip=1, times=2)
    await _capture(shared_session_factory, client, fake)

    async with shared_session_factory() as db:
        cards = await repository.list_card_deliveries(db, archive.id)
        refreshed = await repository.get_archive(db, archive.id)
        recs = await repository.list_sign_records(db, archive.id)
    assert not [c for c in cards if c.card_type == CARD_FINAL]  # 本轮扣发
    live = [r for r in recs if r.status != SIGN_VOIDED]
    assert all(r.status == SIGN_CAPTURED for r in live)  # 没被标「不一致」
    assert refreshed is not None
    assert not [i for i in (refreshed.issues or []) if i.get("code") == Issue.SIGN_MISMATCHED.value]

    # 下一轮飞书恢复：待终审的档案由补发出口拿到卡，且只有一张
    stats = await _capture(shared_session_factory, client, fake)
    assert stats.final_retries == 1
    async with shared_session_factory() as db:
        cards = await repository.list_card_deliveries(db, archive.id)
    assert len([c for c in cards if c.card_type == CARD_FINAL]) == 1

    # 已发过终审卡的档案不会再被补发路径多发
    await _capture(shared_session_factory, client, fake)
    async with shared_session_factory() as db:
        cards = await repository.list_card_deliveries(db, archive.id)
    assert len([c for c in cards if c.card_type == CARD_FINAL]) == 1


async def test_watch_ignores_archived_archives(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
    patch_cards: Any,
    storage_root: Path,
) -> None:
    """入档即固定：已归档档案的上岗证行再被改，平台不跟（不再复核）。"""
    fake, client, archive, records = await _signed_work_cert_scene(
        db_session, shared_session_factory, archive_factory, patch_cards, storage_root, tag="wcdone"
    )
    settings = await load_settings(db_session)
    sign_table = settings.bitable_table_ids["sign"]
    async with shared_session_factory() as db:
        stored = await repository.get_archive(db, archive.id)
        assert stored is not None
        stored.overall_status = "已归档"
        await db.commit()
    fake.tables[sign_table]["records"][records["manager"].bitable_record_id or ""][
        "批准上岗日期"
    ] = 1799570312000
    fake.tables[sign_table]["records"][records["manager"].bitable_record_id or ""]["修改人"] = [
        {"id": "u_hacker", "name": "黑客", "type": "user"}
    ]

    await _capture(shared_session_factory, client, fake)

    async with shared_session_factory() as db:
        refreshed = await repository.get_archive(db, archive.id)
    from datetime import datetime as dt

    assert refreshed is not None
    assert refreshed.approved_work_date == dt.fromtimestamp(SIGNED_AT_MS / 1000, tz=APP_TZ).date()
    records_now = await _records(shared_session_factory, archive.id, level="work_cert")
    assert records_now["manager"].status == SIGN_CAPTURED  # 不标不一致


async def test_one_captured_point_does_not_release_the_level(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
    patch_cards: Any,
    storage_root: Path,
) -> None:
    """一个签字点签完不放行：本级两个点都取证才完成（验收第 15 条的直接测试）。"""
    fake, client, archive = await _capture_scene(
        db_session, shared_session_factory, archive_factory, tag="onept"
    )
    settings = await load_settings(db_session)
    sign_table = settings.bitable_table_ids["sign"]
    records = await _records(shared_session_factory, archive.id)
    fake.sign_record(
        settings.bitable_app_token,
        sign_table,
        records["educatee"].bitable_record_id or "",
        png=signature_png(3),
        signer_id="u_emp",
        updated_at_ms=SIGNED_AT_MS,
    )

    stats = await _capture(shared_session_factory, client, fake)

    assert stats.captured == 1 and stats.levels_completed == 0  # 教育人没签，不放行
    async with shared_session_factory() as db:
        level_rows = await repository.list_level_progress(db, archive.id)
        records_list = await repository.list_sign_records(db, archive.id, level_code="company")
    row = next(r for r in level_rows if r.level_code == "company")
    assert row.level_status == LEVEL_PENDING_SIGN  # 还停在待签字
    records_now = {r.sign_role: r for r in records_list}
    assert records_now["educatee"].status == SIGN_CAPTURED
    assert records_now["educator"].status == SIGN_PENDING_SIGN


def test_row_content_check_covers_all_four_fields() -> None:
    """行内容校验四个字段逐一命中：档案编号、级次、签字点、应签人（验收第 15 条）。"""
    from app.modules.safety.service.sign_capture import _row_content_problem

    record = SignRecord(
        archive_id=uuid.uuid4(),
        level_code="company",
        sign_role="educatee",
        signee_feishu_user_id="u_emp",
    )
    clean = {
        "档案编号": "2026-M1T-x",
        "级次": ["公司级"],
        "签字点": ["受教育人"],
        "应签人": [{"id": "u_emp"}],
    }
    assert _row_content_problem(record, dict(clean), archive_no="2026-M1T-x") is None
    no = _row_content_problem(record, dict(clean, 档案编号="2026-M1T-y"), archive_no="2026-M1T-x")
    assert no is not None and "档案编号被改" in no
    level = _row_content_problem(record, dict(clean, 级次=["部门级"]), archive_no="2026-M1T-x")
    assert level is not None and "级次被改" in level
    point = _row_content_problem(record, dict(clean, 签字点=["教育人"]), archive_no="2026-M1T-x")
    assert point is not None and "签字点被改" in point
    signee = _row_content_problem(
        record, dict(clean, 应签人=[{"id": "u_other"}]), archive_no="2026-M1T-x"
    )
    assert signee is not None and "应签人被改" in signee


async def test_sign_card_is_updated_in_place_after_capture(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
    patch_cards: Any,
    storage_root: Path,
) -> None:
    """取证通过：该点的签字卡原地更新成「已签字（时间）」、按钮消失（验收第 3 条）。"""
    import json as json_mod

    from tests.modules.safety.fake_feishu import FakeFeishu

    card_fake = FakeFeishu()
    patch_cards(card_fake)
    fake, client, archive = await _capture_scene(
        db_session, shared_session_factory, archive_factory, tag="inplace"
    )
    settings = await load_settings(db_session)
    sign_table = settings.bitable_table_ids["sign"]
    records = await _records(shared_session_factory, archive.id)
    # 建行步已排的两张签字卡都已送达（带 message_id，可以原地更新）
    async with shared_session_factory() as db:
        cards = [
            card
            for card in await repository.list_card_deliveries(db, archive.id)
            if card.card_type == "sign"
        ]
        assert len(cards) == 2
        for row in cards:
            role = (row.payload or {}).get("sign_role")
            row.status = "sent"
            row.sent_at = now()
            row.message_id = f"om_sign_{role}"
            row.recipient_feishu_user_id = "u_emp" if role == "educatee" else "u_trainer"
        await db.commit()
    # 假飞书里登记这两条消息（update 路由按 message_id 找）
    for role in ("educatee", "educator"):
        card_fake.messages[f"om_sign_{role}"] = {
            "receive_id": "u_emp" if role == "educatee" else "u_trainer",
            "card": {},
            "updates": [],
        }
    fake.sign_record(
        settings.bitable_app_token,
        sign_table,
        records["educatee"].bitable_record_id or "",
        png=signature_png(3),
        signer_id="u_emp",
        updated_at_ms=SIGNED_AT_MS,
    )

    stats = await _capture(shared_session_factory, client, fake)

    assert stats.captured == 1
    updated = card_fake.messages["om_sign_educatee"]["updates"]
    assert updated, "已取证的签字卡应被原地更新"
    body = json_mod.dumps(updated[-1], ensure_ascii=False)
    assert "已签字" in body
    assert "签字时间" in body
    assert "去签字" not in body  # 按钮消失，不会再误点重签
    assert card_fake.messages["om_sign_educator"]["updates"] == []  # 没签的卡不动


async def test_work_cert_card_is_updated_in_place_after_capture(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
    patch_cards: Any,
    storage_root: Path,
) -> None:
    """上岗证卡取证后也原地更新成「已签字」、按钮消失（M5 顺手修 4）。"""
    import json as json_mod

    from tests.modules.safety.fake_feishu import FakeFeishu

    card_fake = FakeFeishu()
    patch_cards(card_fake)
    fake, client, archive = await _capture_scene(
        db_session,
        shared_session_factory,
        archive_factory,
        tag="wcinplace",
        level="work_cert",
    )
    settings = await load_settings(db_session)
    sign_table = settings.bitable_table_ids["sign"]
    await sign_flow.build_sign_rows(shared_session_factory, client, settings)
    wc = await _records(shared_session_factory, archive.id, level="work_cert")
    async with shared_session_factory() as db:
        cards = [
            card
            for card in await repository.list_card_deliveries(db, archive.id)
            if card.card_type == "work_cert"
        ]
        assert len(cards) == 1
        cards[0].status = "sent"
        cards[0].sent_at = now()
        cards[0].message_id = "om_wc_1"
        cards[0].recipient_feishu_user_id = "u_manager"
        await db.commit()
    card_fake.messages["om_wc_1"] = {"receive_id": "u_manager", "card": {}, "updates": []}
    fake.sign_record(
        settings.bitable_app_token,
        sign_table,
        wc["manager"].bitable_record_id or "",
        png=signature_png(3),
        signer_id="u_manager",
        updated_at_ms=SIGNED_AT_MS,
    )

    stats = await _capture(shared_session_factory, client, fake)

    assert stats.work_certs_signed == 1
    updated = card_fake.messages["om_wc_1"]["updates"]
    assert updated, "已取证的上岗证卡应被原地更新"
    body = json_mod.dumps(updated[-1], ensure_ascii=False)
    assert "已签字" in body
    assert "上岗证" in body
    assert "签字时间" in body
    assert "去签字" not in body  # 按钮消失
