"""建档后写中转表（service/transit_sync.py）：进度总表 1 行＋进度级次表 3 行。

平台库是唯一真相：中转表写失败不回滚档案，只把出错信息记到档案上，下一轮自动重试；
没 bootstrap、没凭证时一次飞书请求都不发；传输类失败后本轮熔断。
飞书用内存假件（FakeBitable）站在 HTTP 边界上模拟。
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Sequence
from datetime import datetime
from typing import Any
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


def fake_feishu_client(fake: FakeBitable) -> FeishuClient:
    """连着假件的飞书客户端：睡等替换为空操作（熔断用例里会重试三次，不能真等）。"""

    async def no_sleep(seconds: float) -> None:
        return None

    return FeishuClient(
        app_id="cli_test",
        app_secret="s",
        http=httpx.AsyncClient(transport=fake.transport()),
        sleep=no_sleep,
    )


async def mock_client(fake: FakeBitable) -> BitableClient:
    return BitableClient(fake_feishu_client(fake))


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


async def batch_create_sizes(fake: FakeBitable, since: int = 0) -> list[int]:
    """每次批量新建请求带了几条记录；since 限定只看第几个请求之后的。"""
    sizes = []
    for request in fake.requests[since:]:
        if request.url.path.endswith("/records/batch_create"):
            body: dict[str, list[dict[str, object]]] = json.loads(request.content)
            sizes.append(len(body["records"]))
    return sizes


def one_row(fake: FakeBitable, table_id: str, archive: TrainingArchive) -> dict[str, object]:
    """假表里这份档案唯一的那一行（主表用）。"""
    rows = list(stored_rows(fake, table_id, numbers([archive])).values())
    assert len(rows) == 1
    return rows[0]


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
        "待办提示": "等公司级培训任务卡送达",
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
    # 主表每人 1 行、10 个字段（含待办提示），值与档案一致
    progress_by_no = {str(f["档案编号"]): f for f in progress_rows.values()}
    assert progress_by_no == {
        trainer.archive_no: expected_progress_row(trainer),
        plain.archive_no: expected_progress_row(plain),
    }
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


# ── 同步过后有变化：更新已有的行 ──


async def mark_changed(db: AsyncSession, archive: TrainingArchive) -> None:
    """模拟任务卡送达：公司级变「待约课」、总状态变「引导中」，并标记中转表待更新。"""
    row = await get_archive(db, archive.id)
    assert row is not None
    row.overall_status = "引导中"
    for level in await list_level_progress(db, archive.id):
        if level.level_code == "company":
            level.level_status = "待约课"
            level.trainer_confirmed_name = "许垚鹏"
    row.transit_dirty_at = now()
    await db.flush()


def updated_record_ids(fake: FakeBitable, since: int = 0) -> list[list[str]]:
    """每次批量更新请求改了哪些 record_id；since 限定只看第几个请求之后的。"""
    ids: list[list[str]] = []
    for request in fake.requests[since:]:
        if request.url.path.endswith("/records/batch_update"):
            body: dict[str, list[dict[str, object]]] = json.loads(request.content)
            ids.append([str(record["record_id"]) for record in body["records"]])
    return ids


async def test_changed_archive_updates_its_existing_rows(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: ArchiveFactory,
) -> None:
    fake, client, settings = await bootstrapped(db_session)
    archive = await archive_factory(tag=unique_tag(), suffix="U")
    await sync_pending(shared_session_factory, client=client, archive_ids=ids([archive]))
    progress_table = settings.bitable_table_ids["progress"]
    level_table = settings.bitable_table_ids["level"]
    wanted = numbers([archive])
    (progress_id,) = stored_rows(fake, progress_table, wanted)
    level_ids = list(stored_rows(fake, level_table, wanted))
    assert len(level_ids) == 3

    await mark_changed(db_session, archive)
    stats = await sync_pending(shared_session_factory, client=client, archive_ids=ids([archive]))

    assert (stats.synced, stats.failed) == (1, 0)
    # 没有新建行；主表一次、级次表一次批量更新
    assert fake.calls("batch_create") == 2
    assert sorted(map(sorted, updated_record_ids(fake))) == [[progress_id], sorted(level_ids)]
    assert one_row(fake, progress_table, archive) == expected_progress_row(
        archive,
        总状态="引导中",
        公司级状态="待约课",
        待办提示="等公司级培训师（许垚鹏）约课",
    )
    by_level = {
        fields["级次"]: fields for fields in stored_rows(fake, level_table, wanted).values()
    }
    assert by_level["公司级"] == {
        "档案编号": archive.archive_no,
        "姓名": archive.name,
        "级次": "公司级",
        "状态": "待约课",
        "培训师": "许垚鹏",
    }
    assert [by_level[name]["状态"] for name in ("部门级", "班组级")] == ["待启动", "待启动"]
    row = await get_archive(db_session, archive.id)
    assert row is not None
    assert row.transit_dirty_at is None  # 同步成功才清
    assert row.transit_sync_error is None

    # 不欠了：再跑一轮什么都不做
    again = await sync_pending(shared_session_factory, client=client, archive_ids=ids([archive]))
    assert (again.synced, again.failed) == (0, 0)
    assert fake.calls("batch_update") == 2


async def test_update_clears_a_text_field_that_became_empty(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: ArchiveFactory,
) -> None:
    fake, client, settings = await bootstrapped(db_session)
    archive = await archive_factory(tag=unique_tag(), suffix="C")
    await sync_pending(shared_session_factory, client=client, archive_ids=ids([archive]))
    progress_table = settings.bitable_table_ids["progress"]
    assert one_row(fake, progress_table, archive)["待办提示"] == "等公司级培训任务卡送达"

    # 没有待办了：文本字段写空字符串，把原来的提示清掉
    with patch.object(transit_sync, "todo_hint", return_value=None):
        await mark_changed(db_session, archive)
        await sync_pending(shared_session_factory, client=client, archive_ids=ids([archive]))

    row = one_row(fake, progress_table, archive)
    assert "待办提示" not in row
    assert row["总状态"] == "引导中"


async def test_update_failure_keeps_the_archive_pending_and_next_round_recovers(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: ArchiveFactory,
) -> None:
    fake, client, settings = await bootstrapped(db_session)
    archive = await archive_factory(tag=unique_tag(), suffix="F")
    await sync_pending(shared_session_factory, client=client, archive_ids=ids([archive]))
    await mark_changed(db_session, archive)
    progress_table = settings.bitable_table_ids["progress"]
    fake.fail_next("batch_update", 1254045)

    failed = await sync_pending(shared_session_factory, client=client, archive_ids=ids([archive]))

    assert (failed.synced, failed.failed, failed.breaker_tripped) == (0, 1, False)
    row = await get_archive(db_session, archive.id)
    assert row is not None
    assert row.transit_dirty_at is not None  # 还欠着
    assert "1254045" in (row.transit_sync_error or "")
    assert (
        one_row(fake, progress_table, archive)["总状态"] == "待启动"
    )  # 中转表还是旧值，平台状态不受影响

    recovered = await sync_pending(
        shared_session_factory, client=client, archive_ids=ids([archive])
    )

    assert (recovered.synced, recovered.failed) == (1, 0)
    row = await get_archive(db_session, archive.id)
    assert row is not None
    assert row.transit_dirty_at is None
    assert row.transit_sync_error is None
    assert one_row(fake, progress_table, archive)["总状态"] == "引导中"


async def test_a_change_made_while_syncing_is_not_marked_as_synced(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: ArchiveFactory,
) -> None:
    fake, client, settings = await bootstrapped(db_session)
    archive = await archive_factory(tag=unique_tag(), suffix="R")
    await sync_pending(shared_session_factory, client=client, archive_ids=ids([archive]))
    await mark_changed(db_session, archive)
    later: datetime | None = None

    class EditingClient(BitableClient):
        """主表更新完的那一刻，档案又被改了一次（像并发的卡片回调）。"""

        async def batch_update_records(
            self,
            app_token: str,
            table_id: str,
            records: list[dict[str, Any]],
            *,
            user_id_type: str | None = None,
        ) -> list[dict[str, Any]]:
            nonlocal later
            result = await super().batch_update_records(
                app_token, table_id, records, user_id_type=user_id_type
            )
            if table_id == settings.bitable_table_ids["progress"]:
                async with shared_session_factory() as db:
                    current = await get_archive(db, archive.id)
                    assert current is not None
                    later = now()
                    current.transit_dirty_at = later
                    await db.commit()
            return result

    stats = await sync_pending(
        shared_session_factory,
        client=EditingClient(fake_feishu_client(fake)),
        archive_ids=ids([archive]),
    )

    assert (stats.synced, stats.failed) == (1, 0)
    row = await get_archive(db_session, archive.id)
    assert row is not None
    assert later is not None and row.transit_dirty_at == later  # 那次变化没被抹掉

    # 下一轮把它同步上去
    again = await sync_pending(shared_session_factory, client=client, archive_ids=ids([archive]))
    assert (again.synced, again.failed) == (1, 0)
    row = await get_archive(db_session, archive.id)
    assert row is not None
    assert row.transit_dirty_at is None


async def test_a_batch_with_new_and_changed_archives_creates_some_rows_and_updates_others(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: ArchiveFactory,
) -> None:
    fake, client, _settings = await bootstrapped(db_session)
    fresh, changed = await make_archives(archive_factory, 2)
    await sync_pending(shared_session_factory, client=client, archive_ids=ids([changed]))
    await mark_changed(db_session, changed)
    requests_before = len(fake.requests)

    stats = await sync_pending(
        shared_session_factory, client=client, archive_ids=ids([fresh, changed])
    )

    assert (stats.synced, stats.failed) == (2, 0)
    # 这一轮只给新档案建行：主表 1 行、级次表 3 行
    assert await batch_create_sizes(fake, since=requests_before) == [1, 3]
    # 只更新有变化的那个档案的 4 行
    row = await get_archive(db_session, changed.id)
    assert row is not None
    assert sorted(map(sorted, updated_record_ids(fake, since=requests_before))) == sorted(
        [[row.transit_progress_record_id or ""], list((row.transit_level_record_ids or {}).values())]
    )
    assert fake.calls("batch_update") == 2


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
            "待办提示": "等公司级培训任务卡送达",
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
