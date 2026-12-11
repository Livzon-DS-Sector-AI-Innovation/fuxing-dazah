"""建档后写中转表（service/transit_sync.py）：人员档案表一人一行。

平台库是唯一真相：中转表写失败不回滚档案，只把出错信息记到档案上，下一轮自动重试；
没 bootstrap、没凭证时一次飞书请求都不发；传输类失败后本轮熔断。
飞书用内存假件（FakeBitable）站在 HTTP 边界上模拟。
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Sequence
from datetime import date, datetime, timedelta
from typing import Any
from unittest.mock import patch

import httpx
from sqlalchemy import inspect as sqlalchemy_inspect
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppException
from app.core.time import APP_TZ, now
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
    """假表里这份档案唯一的那一行（人员档案表一人一行）。"""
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


def ts(day: date) -> int:
    """日期 → 飞书日期字段的毫秒时间戳（与 transit_sync._timestamp 同口径）。"""
    return int(datetime(day.year, day.month, day.day, tzinfo=APP_TZ).timestamp() * 1000)


def expected_person_row(archive: TrainingArchive, **overrides: object) -> dict[str, object]:
    """新建人员档案行该有的字段（None/空值不带；状态三列在、其余级次列为空不带）。"""
    row: dict[str, object] = {
        "档案编号": archive.archive_no,
        "姓名": archive.name,
        "部门": archive.department,
        "岗位": "萃取操作工",
        "入职日期": ts(archive.hire_date),
        "当前级次": "公司级",
        "总状态": "待启动",
        "公司级状态": "待启动",
        "部门级状态": "待启动",
        "班组级状态": "待启动",
        "待办提示": "等公司级培训任务卡送达",
    }
    return row | overrides


# ── 正常写入 ──


async def test_writes_one_person_row_per_archive_then_marks_synced(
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

    person_table = settings.bitable_table_ids["person"]
    rows = stored_rows(fake, person_table, wanted)
    record_id_by_no = {str(f["档案编号"]): rid for rid, f in rows.items()}
    # 一人一行：每份档案一条记录，值与档案一致；部门级培训师有就带、没有不带
    by_no = {str(f["档案编号"]): f for f in rows.values()}
    assert by_no == {
        trainer.archive_no: expected_person_row(trainer, 部门级培训师="M1TEST-安全员"),
        plain.archive_no: expected_person_row(plain),
    }
    assert "部门级培训师" not in by_no[plain.archive_no]
    # 学时/考核/完成日/培训日此刻都为空，不带
    assert all(
        not {"公司级学时", "公司级考核", "公司级完成日", "公司级培训日"} & set(f)
        for f in rows.values()
    )

    for archive in (trainer, plain):
        row = await get_archive(db_session, archive.id)
        assert row is not None
        assert row.transit_progress_record_id == record_id_by_no[archive.archive_no]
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
    # 一人一行：一个批量新建请求一批（20/20/5），没有级次表的第二波
    assert await batch_create_sizes(fake) == [20, 20, 5]
    assert await errors_of(db_session, archives) == [None] * 45


# ── 失败不回滚档案 ──


async def test_write_failure_keeps_archive_then_next_round_recovers(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: ArchiveFactory,
) -> None:
    fake, client, _settings = await bootstrapped(db_session)
    archives = await make_archives(archive_factory, 2)
    fake.fail_next("batch_create", 1254045)

    failed = await sync_pending(shared_session_factory, client=client, archive_ids=ids(archives))

    assert (failed.synced, failed.failed, failed.breaker_tripped) == (0, 2, False)
    assert len(await list_level_progress(db_session, archives[0].id)) == 3  # 档案与三级进度仍在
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
    assert fake.calls("batch_create") == 2  # 失败 1 次＋成功 1 次（一批 2 条）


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
    updated: list[list[str]] = []
    for request in fake.requests[since:]:
        if request.url.path.endswith("/records/batch_update"):
            body: dict[str, list[dict[str, object]]] = json.loads(request.content)
            updated.append([str(record["record_id"]) for record in body["records"]])
    return updated


async def test_changed_archive_updates_its_existing_row(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: ArchiveFactory,
) -> None:
    fake, client, settings = await bootstrapped(db_session)
    archive = await archive_factory(tag=unique_tag(), suffix="U")
    await sync_pending(shared_session_factory, client=client, archive_ids=ids([archive]))
    person_table = settings.bitable_table_ids["person"]
    (person_id,) = stored_rows(fake, person_table, numbers([archive]))

    await mark_changed(db_session, archive)
    stats = await sync_pending(shared_session_factory, client=client, archive_ids=ids([archive]))

    assert (stats.synced, stats.failed) == (1, 0)
    # 没有新建行；一次批量更新改的就是那一行
    assert fake.calls("batch_create") == 1
    assert updated_record_ids(fake) == [[person_id]]
    # 空文本列以空串清空、被假件弹出：行上只剩有值的列
    assert one_row(fake, person_table, archive) == expected_person_row(
        archive,
        总状态="引导中",
        公司级状态="待约课",
        公司级培训师="许垚鹏",
        待办提示="等公司级培训师（许垚鹏）约课",
    )
    row = await get_archive(db_session, archive.id)
    assert row is not None
    assert row.transit_dirty_at is None  # 同步成功才清
    assert row.transit_sync_error is None

    # 不欠了：再跑一轮什么都不做
    again = await sync_pending(shared_session_factory, client=client, archive_ids=ids([archive]))
    assert (again.synced, again.failed) == (0, 0)
    assert fake.calls("batch_update") == 1


async def test_update_clears_a_text_field_that_became_empty(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: ArchiveFactory,
) -> None:
    fake, client, settings = await bootstrapped(db_session)
    archive = await archive_factory(tag=unique_tag(), suffix="C")
    await sync_pending(shared_session_factory, client=client, archive_ids=ids([archive]))
    person_table = settings.bitable_table_ids["person"]
    assert one_row(fake, person_table, archive)["待办提示"] == "等公司级培训任务卡送达"

    # 没有待办了：文本字段写空字符串，把原来的提示清掉
    with patch.object(transit_sync, "todo_hint", return_value=None):
        await mark_changed(db_session, archive)
        await sync_pending(shared_session_factory, client=client, archive_ids=ids([archive]))

    row = one_row(fake, person_table, archive)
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
    person_table = settings.bitable_table_ids["person"]
    fake.fail_next("batch_update", 1254045)

    failed = await sync_pending(shared_session_factory, client=client, archive_ids=ids([archive]))

    assert (failed.synced, failed.failed, failed.breaker_tripped) == (0, 1, False)
    row = await get_archive(db_session, archive.id)
    assert row is not None
    assert row.transit_dirty_at is not None  # 还欠着
    assert "1254045" in (row.transit_sync_error or "")
    assert (
        one_row(fake, person_table, archive)["总状态"] == "待启动"
    )  # 中转表还是旧值，平台状态不受影响

    recovered = await sync_pending(
        shared_session_factory, client=client, archive_ids=ids([archive])
    )

    assert (recovered.synced, recovered.failed) == (1, 0)
    row = await get_archive(db_session, archive.id)
    assert row is not None
    assert row.transit_dirty_at is None
    assert row.transit_sync_error is None
    assert one_row(fake, person_table, archive)["总状态"] == "引导中"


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
        """人员行更新完的那一刻，档案又被改了一次（像并发的卡片回调）。"""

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
            if table_id == settings.bitable_table_ids["person"]:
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
    # 这一轮只给新档案建行（一人一行：1 条）
    assert await batch_create_sizes(fake, since=requests_before) == [1]
    # 只更新有变化的那份档案的一行
    row = await get_archive(db_session, changed.id)
    assert row is not None
    assert updated_record_ids(fake, since=requests_before) == [
        [row.transit_progress_record_id or ""]
    ]
    assert fake.calls("batch_update") == 1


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
    fake.fail_next("batch_create", 1254045)  # 只有第一批那一次失败

    stats = await sync_pending(shared_session_factory, client=client, archive_ids=ids(archives))

    assert (stats.synced, stats.failed, stats.breaker_tripped) == (5, 20, False)
    assert await batch_create_sizes(fake) == [20, 5]  # 第一批失败；第二批（5 人）照常写完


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
    person_rows = stored_rows(fake, settings.bitable_table_ids["person"], {archive_no})
    (fields,) = list(person_rows.values())
    prefill_from = date(2026, 12, 1)  # 入职日＝预选起点
    assert fields == {
        "档案编号": archive_no,
        "姓名": f"M1TEST-{number}",
        "部门": dept,
        "岗位": "萃取操作工",
        "入职日期": ts(prefill_from),
        "当前级次": "公司级",
        "总状态": "待启动",
        "公司级状态": "待确认时间",
        "部门级状态": "待确认时间",
        "班组级状态": "待确认时间",
        "公司级培训日": json.dumps([prefill_from.isoformat()], ensure_ascii=False),
        "部门级培训日": json.dumps(
            [(prefill_from + timedelta(days=offset)).isoformat() for offset in (1, 2)],
            ensure_ascii=False,
        ),
        "班组级培训日": json.dumps(
            [(prefill_from + timedelta(days=offset)).isoformat() for offset in range(3, 9)],
            ensure_ascii=False,
        ),
        "待办提示": "等公司级培训师确定培训时间",
    }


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
