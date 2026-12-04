"""建档后写中转表（service/transit_sync.py）：进度总表 1 行＋进度级次表 3 行。

平台库是唯一真相：中转表写失败不回滚档案，只把出错信息记到档案上，下一轮自动重试；
没 bootstrap、没凭证时一次飞书请求都不发；传输类失败后本轮熔断。
飞书用内存假件（FakeBitable）站在 HTTP 边界上模拟。
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Sequence
from unittest.mock import patch

import httpx
from sqlalchemy import inspect as sqlalchemy_inspect
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppException
from app.core.time import now
from app.modules.safety.feishu.bitable_client import BitableClient
from app.modules.safety.feishu.client import FeishuClient
from app.modules.safety.models import TrainingArchive
from app.modules.safety.repository import get_archive, list_level_progress
from app.modules.safety.schemas import BootstrapIn
from app.modules.safety.service import transit_sync
from app.modules.safety.service.archive_scan import ArchiveScanner
from app.modules.safety.service.bitable_bootstrap import bootstrap
from app.modules.safety.service.change_log import Operator
from app.modules.safety.service.config import SafetySettings, load_settings
from app.modules.safety.service.transit_sync import sync_pending
from tests.modules.safety.conftest import (
    ArchiveFactory,
    SessionFactory,
    add_hr_employee,
    enable_auto_archive,
    unique_tag,
)
from tests.modules.safety.fake_bitable import FakeBitable

LEVEL_CODES = ("company", "department", "team")
LEVEL_NAMES_IN_ROW = ("公司级", "部门级", "班组级")


async def mock_client(fake: FakeBitable) -> BitableClient:
    """睡等替换为空操作：熔断用例里客户端会重试三次，不能真等。"""

    async def no_sleep(seconds: float) -> None:
        return None

    feishu = FeishuClient(
        app_id="cli_test",
        app_secret="s",
        http=httpx.AsyncClient(transport=fake.transport()),
        sleep=no_sleep,
    )
    return BitableClient(feishu)


async def bootstrapped(
    db: AsyncSession,
) -> tuple[FakeBitable, BitableClient, SafetySettings]:
    """建好中转表（假飞书）并把 id 写进配置，返回假件、客户端与配置。"""
    fake = FakeBitable()
    client = await mock_client(fake)
    await bootstrap(
        db, payload=BootstrapIn(create_base=True), operator=Operator.system(), client=client
    )
    return fake, client, await load_settings(db)


async def make_archives(archive_factory: ArchiveFactory, count: int) -> list[TrainingArchive]:
    tag = unique_tag()
    return [
        await archive_factory(tag=tag, suffix=f"{index:03d}") for index in range(count)
    ]


def ids(archives: Sequence[TrainingArchive]) -> list[uuid.UUID]:
    return [archive.id for archive in archives]


def numbers(archives: Sequence[TrainingArchive]) -> set[str]:
    return {archive.archive_no for archive in archives}


def stored_rows(
    fake: FakeBitable, table_id: str, wanted: set[str]
) -> dict[str, dict[str, object]]:
    """假表里档案编号落在 wanted 内的记录：record_id → fields。"""
    return {
        record_id: fields
        for record_id, fields in fake.tables[table_id]["records"].items()
        if fields.get("档案编号") in wanted
    }


async def batch_create_sizes(fake: FakeBitable) -> list[int]:
    sizes = []
    for request in fake.requests:
        if request.url.path.endswith("/records/batch_create"):
            body: dict[str, list[dict[str, object]]] = json.loads(request.content)
            sizes.append(len(body["records"]))
    return sizes


async def errors_of(db: AsyncSession, archives: Sequence[TrainingArchive]) -> list[str | None]:
    rows = [await get_archive(db, archive.id) for archive in archives]
    assert all(row is not None for row in rows)
    return [row.transit_sync_error for row in rows if row is not None]


async def archive_id_by_number(db: AsyncSession, employee_number: str) -> uuid.UUID:
    stmt = select(TrainingArchive.id).where(TrainingArchive.employee_number == employee_number)
    return (await db.execute(stmt)).scalar_one()


def expected_progress_row(archive: TrainingArchive, **overrides: object) -> dict[str, object]:
    row: dict[str, object] = {
        "档案编号": archive.archive_no,
        "姓名": archive.name,
        "部门": archive.department,
        "岗位": "萃取操作工",
        "当前级次": "公司级",
        "总状态": "待启动",
        "公司级状态": "待启动",
        "部门级状态": "待启动",
        "班组级状态": "待启动",
    }
    return row | overrides


# ── 正常写入 ──


async def test_writes_one_progress_row_and_three_level_rows_then_marks_synced(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: ArchiveFactory,
) -> None:
    fake, client, settings = await bootstrapped(db_session)
    trainer = await archive_factory(
        tag=unique_tag(), suffix="A", extra={"department_trainer_name": "M1TEST-安全员"}
    )
    plain = await archive_factory(tag=unique_tag(), suffix="B")
    wanted = numbers([trainer, plain])

    stats = await sync_pending(
        shared_session_factory, client=client, archive_ids=ids([trainer, plain])
    )

    assert (stats.synced, stats.failed, stats.breaker_tripped) == (2, 0, False)

    progress_rows = stored_rows(fake, settings.bitable_table_ids["progress"], wanted)
    level_rows = stored_rows(fake, settings.bitable_table_ids["level"], wanted)
    progress_id_by_no = {str(f["档案编号"]): rid for rid, f in progress_rows.items()}
    level_id_by_key = {
        (str(f["档案编号"]), str(f["级次"])): rid for rid, f in level_rows.items()
    }
    # 主表每人 1 行、共 9 个字段（待办提示为空不带），值与档案一致
    progress_by_no = {str(f["档案编号"]): f for f in progress_rows.values()}
    assert progress_by_no == {
        trainer.archive_no: expected_progress_row(trainer),
        plain.archive_no: expected_progress_row(plain),
    }
    assert all("待办提示" not in fields for fields in progress_rows.values())
    # 级次表每人 3 行；部门级培训师有就带、没有不带；学时/考核/完成日为空不带
    assert set(level_id_by_key) == {(no, name) for no in wanted for name in LEVEL_NAMES_IN_ROW}
    by_key = {(f["档案编号"], f["级次"]): f for f in level_rows.values()}
    assert by_key[(trainer.archive_no, "部门级")] == {
        "档案编号": trainer.archive_no,
        "姓名": trainer.name,
        "级次": "部门级",
        "状态": "待启动",
        "培训师": "M1TEST-安全员",
    }
    assert "培训师" not in by_key[(plain.archive_no, "部门级")]
    assert all(not {"实际学时", "考核结果", "本级完成日"} & set(f) for f in by_key.values())

    for archive in (trainer, plain):
        row = await get_archive(db_session, archive.id)
        assert row is not None
        assert row.transit_progress_record_id == progress_id_by_no[archive.archive_no]
        assert row.transit_level_record_ids == {
            code: level_id_by_key[(archive.archive_no, name)]
            for code, name in zip(LEVEL_CODES, LEVEL_NAMES_IN_ROW, strict=True)
        }
        assert row.transit_synced_at is not None
        assert row.transit_sync_error is None


async def test_archives_are_synced_in_batches_of_twenty(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: ArchiveFactory,
) -> None:
    fake, client, _settings = await bootstrapped(db_session)
    archives = await make_archives(archive_factory, 45)

    stats = await sync_pending(shared_session_factory, client=client, archive_ids=ids(archives))

    assert (stats.synced, stats.failed) == (45, 0)
    # 每批先主表后级次表：主表 20/20/5，级次 60/60/15
    assert await batch_create_sizes(fake) == [20, 60, 20, 60, 5, 15]
    assert await errors_of(db_session, archives) == [None] * 45


# ── 失败不回滚档案 ──


async def test_write_failure_keeps_archive_and_levels_then_next_round_recovers(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: ArchiveFactory,
) -> None:
    fake, client, _settings = await bootstrapped(db_session)
    archives = await make_archives(archive_factory, 2)
    fake.fail_next("batch_create", 1254045)

    failed = await sync_pending(shared_session_factory, client=client, archive_ids=ids(archives))

    assert (failed.synced, failed.failed, failed.breaker_tripped) == (0, 2, False)
    assert len(await list_level_progress(db_session, archives[0].id)) == 3  # 档案与三行进度仍在
    for archive in archives:
        row = await get_archive(db_session, archive.id)
        assert row is not None
        assert row.transit_synced_at is None
        assert "1254045" in (row.transit_sync_error or "")
        assert row.transit_progress_record_id is None

    recovered = await sync_pending(
        shared_session_factory, client=client, archive_ids=ids(archives)
    )

    assert (recovered.synced, recovered.failed) == (2, 0)
    assert await errors_of(db_session, archives) == [None, None]
    assert fake.calls("batch_create") == 3  # 失败 1 次＋成功后主表、级次表各 1 次


async def test_level_table_failure_then_retry_adds_only_level_rows(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: ArchiveFactory,
) -> None:
    fake, client, settings = await bootstrapped(db_session)
    archives = await make_archives(archive_factory, 2)
    fake.fail_next("batch_create", 1254045, skip=1)  # 主表成功，级次表失败
    wanted = numbers(archives)

    first = await sync_pending(shared_session_factory, client=client, archive_ids=ids(archives))

    assert (first.synced, first.failed) == (0, 2)
    assert len(stored_rows(fake, settings.bitable_table_ids["progress"], wanted)) == 2
    assert stored_rows(fake, settings.bitable_table_ids["level"], wanted) == {}
    row = await get_archive(db_session, archives[0].id)
    assert row is not None
    assert row.transit_progress_record_id is not None  # 主表 record_id 已回写
    assert row.transit_level_record_ids is None
    assert "1254045" in (row.transit_sync_error or "")
    assert row.transit_synced_at is None

    second = await sync_pending(
        shared_session_factory, client=client, archive_ids=ids(archives)
    )

    assert (second.synced, second.failed) == (2, 0)
    assert await batch_create_sizes(fake) == [2, 6, 6]  # 主表 1 次；级次表失败 1 次、重试 1 次
    assert len(stored_rows(fake, settings.bitable_table_ids["progress"], wanted)) == 2  # 主表没重复建行
    assert len(stored_rows(fake, settings.bitable_table_ids["level"], wanted)) == 6


# ── 未配置：不外呼 ──


async def test_without_bootstrap_records_config_error_without_any_request(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: ArchiveFactory,
) -> None:
    fake = FakeBitable()
    archives = await make_archives(archive_factory, 2)

    stats = await sync_pending(
        shared_session_factory, client=await mock_client(fake), archive_ids=ids(archives)
    )

    assert (stats.synced, stats.failed) == (0, 2)
    assert fake.requests == []
    assert all("bootstrap" in (error or "") for error in await errors_of(db_session, archives))

    # 再跑一轮：出错信息没变就不该再写（未配置时每 15 分钟都会走到这里）
    await sync_pending(
        shared_session_factory, client=await mock_client(fake), archive_ids=ids(archives)
    )
    for archive in archives:
        row = await get_archive(db_session, archive.id)
        assert row is not None
        history = sqlalchemy_inspect(row).attrs.transit_sync_error.history
        assert not history.has_changes() and not history.deleted


async def test_without_credentials_records_error_without_any_request(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: ArchiveFactory,
) -> None:
    fake, _client, _settings = await bootstrapped(db_session)
    requests_after_bootstrap = len(fake.requests)
    archives = await make_archives(archive_factory, 2)

    with patch.object(
        transit_sync,
        "open_bitable",
        side_effect=AppException(message="未配置安全模块飞书应用凭证：请设置环境变量"),
    ):
        stats = await sync_pending(shared_session_factory, archive_ids=ids(archives))

    assert (stats.synced, stats.failed) == (0, 2)
    assert len(fake.requests) == requests_after_bootstrap  # 没有任何新的飞书请求
    assert all("凭证" in (error or "") for error in await errors_of(db_session, archives))


async def test_already_synced_archives_are_left_alone(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: ArchiveFactory,
) -> None:
    fake = FakeBitable()
    synced = await archive_factory(
        tag=unique_tag(),
        suffix="S",
        extra={"transit_synced_at": now(), "transit_progress_record_id": "recOld"},
    )

    stats = await sync_pending(
        shared_session_factory, client=await mock_client(fake), archive_ids=ids([synced])
    )

    assert (stats.synced, stats.failed) == (0, 0)
    assert fake.requests == []
    row = await get_archive(db_session, synced.id)
    assert row is not None
    assert row.transit_progress_record_id == "recOld"


# ── 熔断 ──


async def test_transport_failure_trips_the_breaker_for_the_rest_of_the_round(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: ArchiveFactory,
) -> None:
    fake, client, _settings = await bootstrapped(db_session)
    archives = await make_archives(archive_factory, 25)  # 20 ＋ 5 两批
    fake.fail_transport("batch_create")

    stats = await sync_pending(shared_session_factory, client=client, archive_ids=ids(archives))

    assert (stats.synced, stats.failed, stats.breaker_tripped) == (0, 20, True)
    assert fake.calls("batch_create") == 3  # 第一批的 3 次尝试；第二批没有再发
    errors = await errors_of(db_session, archives)
    assert all("网络异常" in (error or "") for error in errors[:20])
    assert errors[20:] == [None] * 5  # 没轮到的不动


async def test_business_failure_does_not_trip_the_breaker(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: ArchiveFactory,
) -> None:
    fake, client, _settings = await bootstrapped(db_session)
    archives = await make_archives(archive_factory, 25)
    fake.fail_next("batch_create", 1254045)  # 只有第一批的主表那一次失败

    stats = await sync_pending(shared_session_factory, client=client, archive_ids=ids(archives))

    assert (stats.synced, stats.failed, stats.breaker_tripped) == (5, 20, False)
    assert await batch_create_sizes(fake) == [20, 5, 15]  # 第一批主表失败；第二批（5 人）照常写完


# ── 扫描器接上中转表 ──


async def test_scan_builds_then_syncs_transit(
    db_session: AsyncSession, shared_session_factory: SessionFactory
) -> None:
    fake, client, settings = await bootstrapped(db_session)
    dept = f"M1TEST-{unique_tag()}-一车间"
    number = await add_hr_employee(db_session, department=dept)
    await enable_auto_archive(db_session, gray_departments=[dept])

    stats = await ArchiveScanner(shared_session_factory, bitable=client).run()

    assert (stats.built, stats.transit_synced, stats.transit_failed) == (1, 1, 0)
    archive_no = f"2026-{number}"
    progress_rows = stored_rows(fake, settings.bitable_table_ids["progress"], {archive_no})
    assert list(progress_rows.values()) == [
        {
            "档案编号": archive_no,
            "姓名": f"M1TEST-{number}",
            "部门": dept,
            "岗位": "萃取操作工",
            "当前级次": "公司级",
            "总状态": "待启动",
            "公司级状态": "待启动",
            "部门级状态": "待启动",
            "班组级状态": "待启动",
        }
    ]
    assert len(stored_rows(fake, settings.bitable_table_ids["level"], {archive_no})) == 3


async def test_scan_without_bootstrap_still_builds_and_flags_transit(
    db_session: AsyncSession, shared_session_factory: SessionFactory
) -> None:
    dept = f"M1TEST-{unique_tag()}-一车间"
    number = await add_hr_employee(db_session, department=dept)
    await enable_auto_archive(db_session, gray_departments=[dept])

    stats = await ArchiveScanner(shared_session_factory).run()

    assert (stats.built, stats.transit_synced, stats.transit_failed) == (1, 0, 1)
    row = await get_archive(db_session, await archive_id_by_number(db_session, number))
    assert row is not None
    assert row.transit_synced_at is None
    assert "bootstrap" in (row.transit_sync_error or "")
