"""轮询取证与校验（M4→M6）：下载存图、校验、退回、放行、上岗证取证。

M6 一人一行：取证读人员档案表的那一行，签字附件按点各占一个字段（person_sign_field）；
修改人/最后更新时间是行级字段，不再按点归属——签字人身份靠人员档案表的字段级权限
把关，平台侧的「不一致」靠行内容校验（档案编号/姓名）与 token 比对（盯行/复核）。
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
    CARD_SIGN,
    LEVEL_PENDING_SIGN,
    SIGN_CAPTURED,
    SIGN_MISMATCHED,
    SIGN_PENDING_SIGN,
    STATUS_ARCHIVED,
    STATUS_PENDING_WORK_CERT,
    Issue,
    make_issue,
    person_sign_field,
    sign_issue_field,
)
from app.modules.safety.feishu.bitable_client import BitableClient
from app.modules.safety.models import ArchiveChangeLog, SignatureReturn
from app.modules.safety.service import sign_capture, sign_flow
from app.modules.safety.service.base_access import setup_access
from app.modules.safety.service.change_log import Operator
from app.modules.safety.service.config import SafetySettings, load_settings
from app.modules.safety.service.sign_detect import analyze_signature
from app.modules.safety.service.transit_sync import SessionFactory
from tests.modules.safety.conftest import make_test_user
from tests.modules.safety.fake_bitable import FakeBitable
from tests.modules.safety.test_base_access import bootstrapped
from tests.modules.safety.test_card_sender import deliveries as list_deliveries

OPERATOR = Operator.from_user(make_test_user())
SIGNED_AT_MS = 1796717912000

#: 公司级两个签字点与上岗证点在人员档案行上的签字字段
FIELD_EDUCATEE = person_sign_field("company", "educatee")
FIELD_EDUCATOR = person_sign_field("company", "educator")
FIELD_MANAGER = person_sign_field("work_cert", "manager")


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
    """授权方案＋推送开着＋人员档案行已建＋本级签字点已挂行已授权（可以开始签字）。"""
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
    # 人员档案行（M6 一人一行：由中转表同步步建好；测试里直接预建）
    created = await client.batch_create_records(
        settings.bitable_app_token,
        settings.bitable_table_ids["person"],
        [{"档案编号": archive.archive_no, "姓名": "张三"}],
    )
    archive.transit_progress_record_id = str(created[0]["record_id"])
    await db_session.flush()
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


def _sign_point(
    fake: FakeBitable,
    settings: SafetySettings,
    record: Any,
    *,
    png: bytes,
    signer_id: str,
    updated_at_ms: int = SIGNED_AT_MS,
) -> None:
    """当事人在人员档案行上签了一个点（写对应签字字段＋行级修改人/最后更新时间）。"""
    fake.sign_record(
        settings.bitable_app_token,
        settings.bitable_table_ids["person"],
        record.bitable_record_id or "",
        png=png,
        field_name=person_sign_field(record.level_code, record.sign_role),
        signer_id=signer_id,
        updated_at_ms=updated_at_ms,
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
    records = await _records(shared_session_factory, archive.id)
    png = signature_png(3)

    # 员工先签：只取证这一个点，不放行
    _sign_point(fake, settings, records["educatee"], png=png, signer_id="u_emp")
    stats = await _capture(shared_session_factory, client, fake)
    assert (stats.captured, stats.levels_completed) == (1, 0)

    # 培训师再签：两点齐 → 级次完成、放行部门级
    _sign_point(
        fake, settings, records["educator"], png=png, signer_id="u_trainer",
        updated_at_ms=SIGNED_AT_MS + 60_000,
    )
    stats = await _capture(shared_session_factory, client, fake)
    assert (stats.captured, stats.levels_completed) == (1, 1)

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
        assert record.signer_user_id == signer  # 取证那一刻行上的修改人
        assert record.signed_at is not None
        assert record.sha256 == hashlib.sha256(png).hexdigest()
        data = file_storage.read_object("safety", record.storage_key or "")
        assert data is not None and data[0] == png
    # 放行：M6 起部门级的确定培训时间卡在确认链路里排过，完成不再重排
    assert not [card for card in cards if card.level_code == "department"]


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
    _sign_point(fake, settings, records["educatee"], png=signature_png(3), signer_id="u_emp")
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
    records = await _records(shared_session_factory, archive.id)
    typed_png = signature_png(14)  # 粗印刷体：阈值 5.8 之上
    _sign_point(fake, settings, records["educatee"], png=typed_png, signer_id="u_emp")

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
    # 飞书侧签名已清除（那个字段空了）
    row = await client.get_record(
        settings.bitable_app_token,
        settings.bitable_table_ids["person"],
        record.bitable_record_id or "",
    )
    assert FIELD_EDUCATEE not in (row.get("fields") or {})
    # 退回卡已排队（签字卡加原因行）
    cards = await list_deliveries(shared_session_factory, archive.id)
    return_cards = [
        card
        for card in cards
        if card.card_type == CARD_SIGN and (card.payload or {}).get("reason")
    ]
    assert len(return_cards) == 1

    # 本人手写重签：取证通过，退回次数保留
    _sign_point(
        fake, settings, record, png=signature_png(3), signer_id="u_emp",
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
    records = await _records(shared_session_factory, archive.id)
    record = records["educatee"]
    for round_no in range(3):  # 上限 3：每次都签输入签字
        _sign_point(
            fake, settings, record, png=signature_png(14), signer_id="u_emp",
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


async def test_tampered_row_is_flagged(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
    patch_cards: Any,
    storage_root: Path,
) -> None:
    """行上平台写的内容被改（档案编号）：标「不一致」＋异常，平台不动那一行。"""
    fake, client, archive = await _capture_scene(
        db_session, shared_session_factory, archive_factory, tag="tamper"
    )
    settings = await load_settings(db_session)
    records = await _records(shared_session_factory, archive.id)
    record = records["educatee"]
    _sign_point(fake, settings, record, png=signature_png(3), signer_id="u_emp")
    # 签完之后改了行上的「档案编号」
    fake.tables[settings.bitable_table_ids["person"]]["records"][
        record.bitable_record_id or ""
    ]["档案编号"] = "2026-M1T-别的档案"

    stats = await _capture(shared_session_factory, client, fake)

    assert stats.mismatched == 1
    records = await _records(shared_session_factory, archive.id)
    assert records["educatee"].status == SIGN_MISMATCHED
    assert records["educatee"].error is not None and "档案编号被改" in (records["educatee"].error or "")
    # 平台没动这一行：签名还在
    row = await client.get_record(
        settings.bitable_app_token,
        settings.bitable_table_ids["person"],
        record.bitable_record_id or "",
    )
    assert FIELD_EDUCATEE in (row.get("fields") or {})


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
    _sign_point(fake, settings, records["educatee"], png=png, signer_id="u_emp")

    stats = await _capture(shared_session_factory, client, fake)

    assert stats.captured == 1
    records = await _records(shared_session_factory, archive.id)
    assert records["educatee"].status == SIGN_CAPTURED
    assert records["educatee"].uncertain is True  # 按手写放行＋标「判定不确定」


async def test_work_cert_capture_writes_date_and_auto_archives(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
    patch_cards: Any,
    storage_root: Path,
) -> None:
    """上岗证点取证＝最后一个条件：批准上岗日期落库，档案当场自动归档（存量口径）。"""
    fake, client, archive = await _capture_scene(
        db_session,
        shared_session_factory,
        archive_factory,
        tag="wc",
        level="work_cert",
        manager_account="u_manager",
    )
    settings = await load_settings(db_session)
    records = await _records(shared_session_factory, archive.id, level="work_cert")
    record = records["manager"]
    approved_ms = 1796718000000
    _sign_point(fake, settings, record, png=signature_png(3), signer_id="u_manager")
    # 部门经理在同一行填了批准上岗日期
    fake.tables[settings.bitable_table_ids["person"]]["records"][
        record.bitable_record_id or ""
    ]["批准上岗日期"] = approved_ms

    stats = await _capture(shared_session_factory, client, fake)

    assert stats.work_certs_signed == 1
    async with shared_session_factory() as db:
        refreshed = await repository.get_archive(db, archive.id)
        cards = await repository.list_card_deliveries(db, archive.id)
        logs = (
            (
                await db.execute(
                    select(ArchiveChangeLog).where(
                        ArchiveChangeLog.archive_id == archive.id,
                        ArchiveChangeLog.field_name.in_(
                            ("overall_status", "archived_at", "archived_by_name")
                        ),
                    )
                )
            )
            .scalars()
            .all()
        )
    assert refreshed is not None
    from datetime import datetime as dt

    expected = dt.fromtimestamp(approved_ms / 1000, tz=APP_TZ).date()
    assert refreshed.approved_work_date == expected
    # 自动归档：不发任何卡；逐字段留痕
    assert refreshed.overall_status == STATUS_ARCHIVED
    assert refreshed.archived_at is not None
    assert refreshed.archived_by_name == "系统自动归档"
    assert {log.field_name for log in logs} == {"overall_status", "archived_at", "archived_by_name"}
    assert not [card for card in cards if card.card_type in ("final", "cert_result", "trainer_notice")]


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
    _sign_point(fake, settings, records["manager"], png=signature_png(3), signer_id="u_manager")

    await _capture(shared_session_factory, client, fake)

    async with shared_session_factory() as db:
        refreshed = await repository.get_archive(db, archive.id)
    assert refreshed is not None
    expected = datetime.fromtimestamp(SIGNED_AT_MS / 1000, tz=APP_TZ).date()
    assert refreshed.approved_work_date == expected  # 空则用签字那天
    assert refreshed.overall_status == STATUS_ARCHIVED  # 条件齐，归档了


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
    records = await _records(shared_session_factory, archive.id)
    # 两个点都签了；其中教育人那次的附件字节被假件丢掉（下载 404）
    _sign_point(fake, settings, records["educatee"], png=signature_png(3), signer_id="u_emp")
    _sign_point(fake, settings, records["educator"], png=signature_png(3), signer_id="u_trainer")
    lost_token = fake.tables[settings.bitable_table_ids["person"]]["records"][
        records["educator"].bitable_record_id or ""
    ][FIELD_EDUCATOR][0]["file_token"]
    fake.medias.pop(lost_token)

    stats = await _capture(shared_session_factory, client, fake)

    assert stats.errors >= 1
    assert stats.breaker_tripped is False  # 业务失败不熔断
    records = await _records(shared_session_factory, archive.id)
    assert records["educatee"].status == SIGN_CAPTURED  # 另一个点照常取证
    assert records["educator"].status == SIGN_PENDING_SIGN
    assert records["educator"].error is not None


async def test_a_corrupt_image_is_recorded_and_not_retried(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
    patch_cards: Any,
    storage_root: Path,
) -> None:
    """坏图：按取证失败记账（出错信息＋次数）、记住这条签名，同轮另一个点照常取证。"""
    fake, client, archive = await _capture_scene(
        db_session, shared_session_factory, archive_factory, tag="corrupt"
    )
    settings = await load_settings(db_session)
    records = await _records(shared_session_factory, archive.id)
    _sign_point(fake, settings, records["educatee"], png=signature_png(3), signer_id="u_emp")
    _sign_point(fake, settings, records["educator"], png=b"not-a-png", signer_id="u_trainer")

    stats = await _capture(shared_session_factory, client, fake)

    assert stats.captured == 1  # 手写的那个点照常取证通过
    assert stats.errors >= 1 and stats.breaker_tripped is False
    records = await _records(shared_session_factory, archive.id)
    bad = records["educator"]
    assert bad.status == SIGN_PENDING_SIGN  # 没取证，也没回退级次
    assert bad.error is not None and "签名图" in bad.error
    assert bad.attempts == 1  # 失败记账
    assert bad.file_token and bad.signer_user_id == "u_trainer"  # 护栏记住了这条签名

    # 下一轮不再反复下载同一条坏图：把媒体字节丢掉再跑，报错不变（否则会变成取不到件）
    lost_token = fake.tables[settings.bitable_table_ids["person"]]["records"][
        bad.bitable_record_id or ""
    ][FIELD_EDUCATOR][0]["file_token"]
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

    # 重签（新 token、手写）：取证通过，异常摘掉
    _sign_point(
        fake, settings, bad, png=signature_png(3), signer_id="u_trainer",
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
    records = await _records(shared_session_factory, archive.id)
    record = records["educatee"]
    _sign_point(fake, settings, record, png=signature_png(14), signer_id="u_emp")
    fake.fail_next("update_record", 1254040, times=1)  # 清除签字的操作失败一次

    first = await _capture(shared_session_factory, client, fake)

    assert first.errors >= 1
    records = await _records(shared_session_factory, archive.id)
    bad = records["educatee"]
    assert bad.status == SIGN_PENDING_SIGN
    assert bad.return_count == 0  # 清除没成功：这条签名不记账（护栏不认它）
    assert bad.attempts == 1 and bad.error is not None
    row = await client.get_record(
        settings.bitable_app_token,
        settings.bitable_table_ids["person"],
        record.bitable_record_id or "",
    )
    assert FIELD_EDUCATEE in (row.get("fields") or {})  # 远端签名还在，下一轮会重试
    cards = await list_deliveries(shared_session_factory, archive.id)
    assert not [c for c in cards if c.card_type == CARD_SIGN and (c.payload or {}).get("reason")]

    # 重试成功：正常走完退回流程
    await _capture(shared_session_factory, client, fake)
    records = await _records(shared_session_factory, archive.id)
    recovered = records["educatee"]
    assert recovered.return_count == 1
    assert recovered.attempts == 0 and recovered.error is None
    row = await client.get_record(
        settings.bitable_app_token,
        settings.bitable_table_ids["person"],
        record.bitable_record_id or "",
    )
    assert FIELD_EDUCATEE not in (row.get("fields") or {})

    # 连续失败到上限（重置场景后重签）：标异常、记住签名不再重试
    _sign_point(
        fake, settings, record, png=signature_png(14), signer_id="u_emp",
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
    _sign_point(fake, settings, records["manager"], png=signature_png(3), signer_id="u_manager")
    if approved_ms is not None:
        fake.tables[settings.bitable_table_ids["person"]]["records"][
            records["manager"].bitable_record_id or ""
        ]["批准上岗日期"] = approved_ms
    await _capture(shared_session_factory, client, fake)
    return fake, client, archive, records


async def test_work_cert_date_change_after_archive_is_ignored(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
    patch_cards: Any,
    storage_root: Path,
) -> None:
    """入档即固定：归档后经理再改批准上岗日期，平台不跟（不再盯行）。"""
    fake, client, archive, records = await _signed_work_cert_scene(
        db_session, shared_session_factory, archive_factory, patch_cards, storage_root, tag="wcwatch"
    )
    settings = await load_settings(db_session)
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
    assert refreshed is not None
    assert refreshed.overall_status == STATUS_ARCHIVED  # 场景里条件齐，取证当场归档
    assert len(logs) == 1  # 只有取证那一条
    old_date = refreshed.approved_work_date

    # 归档后再改日期：平台不动
    fake.tables[settings.bitable_table_ids["person"]]["records"][
        records["manager"].bitable_record_id or ""
    ]["批准上岗日期"] = 1799570312000
    await _capture(shared_session_factory, client, fake)

    async with shared_session_factory() as db:
        refreshed = await repository.get_archive(db, archive.id)
        logs_after = (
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
    assert refreshed is not None
    assert refreshed.approved_work_date == old_date
    assert len(logs_after) == 1
    records_now = await _records(shared_session_factory, archive.id, level="work_cert")
    assert records_now["manager"].status == SIGN_CAPTURED  # 不标不一致


async def test_watch_syncs_dates_while_archive_is_withheld(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
    patch_cards: Any,
    storage_root: Path,
) -> None:
    """归档被扣住的窗口里（还有点没取证）：经理改批准上岗日期，盯行跟着同步并留痕。"""
    fake, client, archive = await _capture_scene(
        db_session,
        shared_session_factory,
        archive_factory,
        tag="wcwatch2",
        level="work_cert",
    )
    settings = await load_settings(db_session)
    # 扣住归档：公司级回「待签字」（它的两个点还没取证）
    async with shared_session_factory() as db:
        levels = await repository.list_level_progress(db, archive.id)
        next(r for r in levels if r.level_code == "company").level_status = LEVEL_PENDING_SIGN
        await db.commit()
    records = await _records(shared_session_factory, archive.id, level="work_cert")
    approved_ms = 1796718000000
    _sign_point(fake, settings, records["manager"], png=signature_png(3), signer_id="u_manager")
    fake.tables[settings.bitable_table_ids["person"]]["records"][
        records["manager"].bitable_record_id or ""
    ]["批准上岗日期"] = approved_ms
    await _capture(shared_session_factory, client, fake)

    from datetime import datetime as dt

    async with shared_session_factory() as db:
        refreshed = await repository.get_archive(db, archive.id)
    assert refreshed is not None
    assert refreshed.overall_status != STATUS_ARCHIVED  # 条件没齐，归档扣住
    assert refreshed.approved_work_date == dt.fromtimestamp(approved_ms / 1000, tz=APP_TZ).date()

    # 扣住的窗口里经理改了日期：取证后的只读盯行跟档案同步并留痕
    new_ms = 1799570312000
    fake.tables[settings.bitable_table_ids["person"]]["records"][
        records["manager"].bitable_record_id or ""
    ]["批准上岗日期"] = new_ms
    stats = await _capture(shared_session_factory, client, fake)

    assert stats.watch_date_updates == 1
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
    assert refreshed is not None
    assert refreshed.approved_work_date == dt.fromtimestamp(new_ms / 1000, tz=APP_TZ).date()
    assert len(logs) >= 2  # 取证时一条＋盯行更新一条
    records_now = await _records(shared_session_factory, archive.id, level="work_cert")
    assert records_now["manager"].status == SIGN_CAPTURED


async def test_work_cert_token_swap_after_archive_is_ignored(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
    patch_cards: Any,
    storage_root: Path,
) -> None:
    """入档即固定：归档后行上的签名被换（token 对不上存证），平台不动、不标不一致。"""
    fake, client, archive, records = await _signed_work_cert_scene(
        db_session, shared_session_factory, archive_factory, patch_cards, storage_root, tag="wcmod"
    )
    settings = await load_settings(db_session)
    record = records["manager"]
    async with shared_session_factory() as db:
        archived = await repository.get_archive(db, archive.id)
    assert archived is not None
    assert archived.overall_status == STATUS_ARCHIVED  # 场景里已自动归档
    old_date = archived.approved_work_date
    # 别人在那一行换了张签名（新 token）
    fake.sign_record(
        settings.bitable_app_token,
        settings.bitable_table_ids["person"],
        record.bitable_record_id or "",
        png=signature_png(6),
        field_name=FIELD_MANAGER,
        signer_id="u_hacker",
        updated_at_ms=SIGNED_AT_MS + 120_000,
    )

    await _capture(shared_session_factory, client, fake)

    records_now = await _records(shared_session_factory, archive.id, level="work_cert")
    assert records_now["manager"].status == SIGN_CAPTURED  # 不标不一致（入档即固定）
    async with shared_session_factory() as db:
        refreshed = await repository.get_archive(db, archive.id)
        assert refreshed is not None
        assert refreshed.approved_work_date == old_date  # 批准日期不动
        assert not [
            i for i in (refreshed.issues or []) if i.get("code") == Issue.SIGN_MISMATCHED.value
        ]


async def test_auto_archive_withheld_until_swapped_signature_recovers(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
    patch_cards: Any,
    storage_root: Path,
) -> None:
    """自动归档的条件没齐（有点被换图标了不一致）：档案停在待签上岗证；恢复后当场归档。"""
    fake, client, archive = await _capture_scene(
        db_session, shared_session_factory, archive_factory, tag="recheck"
    )
    settings = await load_settings(db_session)
    records = await _records(shared_session_factory, archive.id, level="company")
    # 员工与培训师签公司级两点，先取证
    _sign_point(fake, settings, records["educatee"], png=signature_png(3), signer_id="u_emp")
    _sign_point(fake, settings, records["educator"], png=signature_png(3), signer_id="u_trainer")
    await _capture(shared_session_factory, client, fake)
    # 再造「待签上岗证」态：三级都完成、开上岗证点（存量口径）
    async with shared_session_factory() as db:
        stored = await repository.get_archive(db, archive.id)
        assert stored is not None
        stored.overall_status = "待签上岗证"
        for row in await repository.list_level_progress(db, archive.id):
            row.level_status = "已完成"
            row.level_completed_date = now().date()
        await sign_flow.open_work_cert_point(db, stored, at=now())
        # 扣住归档的窗口：教育人那点被退回待重签（比如判定为输入签字）
        wc_rows = await repository.list_sign_records(db, archive.id, level_code="company")
        next(r for r in wc_rows if r.sign_role == "educator").status = SIGN_PENDING_SIGN
        await db.commit()
    settings = await load_settings(db_session)
    await sign_flow.build_sign_rows(shared_session_factory, client, settings)
    wc = await _records(shared_session_factory, archive.id, level="work_cert")
    # 部门经理签上岗证点 → 取证入口查自动归档条件 → 教育人还没取证，不归档
    _sign_point(fake, settings, wc["manager"], png=signature_png(3), signer_id="u_manager")
    await _capture(shared_session_factory, client, fake)

    async with shared_session_factory() as db:
        refreshed = await repository.get_archive(db, archive.id)
    assert refreshed is not None
    assert refreshed.overall_status == STATUS_PENDING_WORK_CERT  # 归档被扣住
    pending = await _records(shared_session_factory, archive.id, level="company")
    assert pending["educator"].status == SIGN_PENDING_SIGN

    # 重签恢复（新 token、手写）：取证通过 → 条件齐 → 当场自动归档
    _sign_point(
        fake, settings, records["educator"], png=signature_png(3), signer_id="u_trainer",
        updated_at_ms=SIGNED_AT_MS + 60_000,
    )
    await _capture(shared_session_factory, client, fake)

    async with shared_session_factory() as db:
        refreshed = await repository.get_archive(db, archive.id)
        recovered = await repository.list_sign_records(db, archive.id, level_code="company")
    assert refreshed is not None and refreshed.overall_status == STATUS_ARCHIVED
    educator = next(r for r in recovered if r.sign_role == "educator")
    assert educator.status == SIGN_CAPTURED


async def test_watch_ignores_archived_archives(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: Any,
    patch_cards: Any,
    storage_root: Path,
) -> None:
    """入档即固定：已归档档案的人员行再被改，平台不跟（不再复核）。"""
    fake, client, archive, records = await _signed_work_cert_scene(
        db_session, shared_session_factory, archive_factory, patch_cards, storage_root, tag="wcdone"
    )
    settings = await load_settings(db_session)
    async with shared_session_factory() as db:
        stored = await repository.get_archive(db, archive.id)
        assert stored is not None
        stored.overall_status = "已归档"
        await db.commit()
    fake.tables[settings.bitable_table_ids["person"]]["records"][
        records["manager"].bitable_record_id or ""
    ]["批准上岗日期"] = 1799570312000
    fake.tables[settings.bitable_table_ids["person"]]["records"][
        records["manager"].bitable_record_id or ""
    ][FIELD_MANAGER] = [
        {
            "file_token": "fil_swap",
            "name": "签字_换.png",
            "size": 10,
            "type": "image/png",
            "url": "https://open.feishu.cn/open-apis/drive/v1/medias/fil_swap/download",
            "tmp_url": "",
        }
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
    records = await _records(shared_session_factory, archive.id)
    _sign_point(fake, settings, records["educatee"], png=signature_png(3), signer_id="u_emp")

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


def test_row_content_check_covers_the_platform_owned_fields() -> None:
    """行内容校验逐项命中：档案编号被改、姓名被清空（M6 一人一行：行上平台写的就这两列）。"""
    from app.modules.safety.service.sign_capture import _row_content_problem

    clean = {"档案编号": "2026-M1T-x", "姓名": "张三"}
    assert _row_content_problem(dict(clean), archive_no="2026-M1T-x") is None
    no = _row_content_problem(dict(clean, 档案编号="2026-M1T-y"), archive_no="2026-M1T-x")
    assert no is not None and "档案编号被改" in no
    name = _row_content_problem(dict(clean, 姓名=""), archive_no="2026-M1T-x")
    assert name is not None and "姓名被清空" in name
    # 行上没带姓名列（老行）不算问题
    assert _row_content_problem({"档案编号": "2026-M1T-x"}, archive_no="2026-M1T-x") is None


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
    records = await _records(shared_session_factory, archive.id)
    # 挂行步已排的两张签字卡都已送达（带 message_id，可以原地更新）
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
    _sign_point(fake, settings, records["educatee"], png=signature_png(3), signer_id="u_emp")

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
    _sign_point(fake, settings, wc["manager"], png=signature_png(3), signer_id="u_manager")

    stats = await _capture(shared_session_factory, client, fake)

    assert stats.work_certs_signed == 1
    updated = card_fake.messages["om_wc_1"]["updates"]
    assert updated, "已取证的上岗证卡应被原地更新"
    body = json_mod.dumps(updated[-1], ensure_ascii=False)
    assert "已签字" in body
    assert "上岗证" in body
    assert "签字时间" in body
    assert "去签字" not in body  # 按钮消失
