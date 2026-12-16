"""建档后写中转表：档案入库并提交之后，再把人员档案表那一行（一人一行）写进飞书。

平台库是唯一真相：中转表写失败不回滚档案，只把出错信息记到档案上，下一轮扫描自动
重试还没同步的档案。没 bootstrap、没凭证时一次飞书请求都不发；传输类失败后本轮熔断，
剩下的下一轮再来。

同步过的档案之后有变化（确认培训时间、培训完成、考试、签字……）时，档案上会记一个
「待更新时间」；下一轮把这一行用批量更新接口改到最新，成功后才清掉。M6 起中转表只有
一张人员档案表（三表合一）：培训记录、七个签字、批准上岗日期全在一条记录里。
"""

from __future__ import annotations

import json
import logging
import uuid
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppException
from app.core.time import APP_TZ, now
from app.modules.safety import repository
from app.modules.safety.constants import LEVEL_NAMES, Level
from app.modules.safety.feishu.bitable_client import BitableClient, open_bitable
from app.modules.safety.feishu.client import FeishuError
from app.modules.safety.models import (
    SignRecord,
    TrainingArchive,
    TrainingLevelProgress,
)
from app.modules.safety.service import learn_archive_records, learn_gate
from app.modules.safety.service.config import SafetySettings, load_settings
from app.modules.safety.service.progress import todo_hint, trainer_name

logger = logging.getLogger(__name__)

#: 开会话的工厂：生产是 app.core.database.async_session_factory，测试可替换
type SessionFactory = Callable[[], AbstractAsyncContextManager[AsyncSession]]

#: 一轮最多同步多少份档案；每批多少份
MAX_SYNC_PER_ROUND = 200
SYNC_BATCH_SIZE = 20

NOT_READY_MESSAGE = (
    "中转表未初始化：请先调用 POST /safety/bitable/bootstrap 建好人员档案表并回写 id"
)

#: 人员档案表里不是文本的字段：其余都是文本字段，更新时写空字符串就是清空（真机验过）
_NON_TEXT_FIELDS = frozenset(
    {
        "入职日期",
        "公司级学时",
        "部门级学时",
        "班组级学时",
        "公司级完成日",
        "部门级完成日",
        "班组级完成日",
    }
)

_LEVEL_LABELS: dict[str, str] = {
    Level.COMPANY.value: "公司级",
    Level.DEPARTMENT.value: "部门级",
    Level.TEAM.value: "班组级",
}


@dataclass(slots=True)
class TransitStats:
    """一轮中转表同步的统计。"""

    synced: int = 0
    failed: int = 0
    breaker_tripped: bool = False


def _level_name(code: str | None) -> str | None:
    try:
        return LEVEL_NAMES[Level(code)] if code else None
    except ValueError:
        return None


def write_fields(fields: dict[str, Any], *, for_update: bool) -> dict[str, Any]:
    """新建时空字段不带；更新时文本字段写空字符串，把原来的值清掉。"""
    if not for_update:
        return {key: value for key, value in fields.items() if value is not None and value != ""}
    written: dict[str, Any] = {}
    for key, value in fields.items():
        if value is None or value == "":
            if key not in _NON_TEXT_FIELDS:
                written[key] = ""
        else:
            written[key] = value
    return written


def _timestamp(day: date | None) -> int | None:
    """日期 → 飞书日期字段的毫秒时间戳（按业务时区当天零点）。"""
    if day is None:
        return None
    return int(datetime(day.year, day.month, day.day, tzinfo=APP_TZ).timestamp() * 1000)


def _schedule_text(row: TrainingLevelProgress) -> str | None:
    """选中的培训日集合（升序 ISO 日期字符串数组）→ 文本字段里的 JSON；没预选为空。"""
    if not row.scheduled_dates:
        return None
    return json.dumps(row.scheduled_dates, ensure_ascii=False)


def person_fields(
    archive: TrainingArchive,
    levels: list[TrainingLevelProgress],
    *,
    for_update: bool = False,
    sign_records: list[SignRecord] | None = None,
    exam_summaries: dict[str, str] | None = None,
    online_texts: dict[str, str] | None = None,
    learn_pending_titles: dict[str, list[str]] | None = None,
) -> dict[str, Any]:
    """人员档案表一行的字段值（一人一行），与档案、三级进度一致。

    考核结果来自最新一场考试（exam_summaries），没考过为空；学时/完成日/培训师
    按级各一列；「培训日」列存选中的天集合（JSON 文本）。
    online_texts 是各级「线上培训」列的文案（L3-04，调用方批量取好传入；
    没有线上课的级写空串）。
    learn_pending_titles 是各级未完成必修课名（推卷门槛开着时传，影响「待办提示」）。
    """
    summaries = exam_summaries or {}
    online = online_texts or {}
    by_code = {row.level_code: row for row in levels}
    status = {row.level_code: row.level_status for row in levels}
    fields: dict[str, Any] = {
        "档案编号": archive.archive_no,
        "姓名": archive.name,
        "部门": archive.department,
        "岗位": archive.position,
        "入职日期": _timestamp(archive.hire_date),
        "当前级次": _level_name(archive.current_level),
        "总状态": archive.overall_status,
        "待办提示": todo_hint(
            archive, levels, sign_records=sign_records, learn_pending_titles=learn_pending_titles
        ),
    }
    for code, label in _LEVEL_LABELS.items():
        row = by_code.get(code)
        summary = summaries.get(code)
        fields[f"{label}培训日"] = _schedule_text(row) if row is not None else None
        fields[f"{label}状态"] = status.get(code)
        fields[f"{label}培训师"] = trainer_name(archive, row) if row is not None else None
        if row is not None:
            hours: Decimal | None = row.actual_hours
            fields[f"{label}学时"] = float(hours) if hours is not None else None
            fields[f"{label}完成日"] = _timestamp(row.level_completed_date)
        else:
            fields[f"{label}学时"] = None
            fields[f"{label}完成日"] = None
        fields[f"{label}考核"] = summary
        fields[f"{label}线上培训"] = online.get(code) or ""
    return write_fields(fields, for_update=for_update)


def _record_ids(created: list[dict[str, Any]], expected: int, what: str) -> list[str]:
    """batch_create 的返回按请求顺序对应；条数对不上按失败处理。"""
    ids = [str(record.get("record_id") or "") for record in created]
    if len(ids) != expected or not all(ids):
        raise FeishuError(f"写{what}", None, f"返回 {len(ids)} 条记录，与请求的 {expected} 条对不上")
    return ids


async def _save_progress_ids(
    session_factory: SessionFactory, items: list[tuple[uuid.UUID, str]]
) -> None:
    async with session_factory() as db:
        by_id = dict(items)
        for row in await repository.get_archives_by_ids(db, list(by_id)):
            row.transit_progress_record_id = by_id[row.id]
        await db.commit()


async def _mark_synced(
    session_factory: SessionFactory, marks: dict[uuid.UUID, datetime | None]
) -> int:
    """同步成功后收尾，返回其中一行已落地的份数（＝本批真正同步成功的数量）。

    marks 是同步开始时读到的「待更新时间」；收尾只对它还没变的档案生效，
    所以调用方要原样传进来，同步期间又有变化的档案留到下一轮。
    """
    if not marks:
        return 0
    async with session_factory() as db:
        complete = [
            row.id
            for row in await repository.get_archives_by_ids(db, list(marks))
            if row.transit_progress_record_id
        ]
        await repository.finish_transit_sync(
            db, {archive_id: marks[archive_id] for archive_id in complete}, at=now()
        )
        await db.commit()
        return len(complete)


async def _mark_error(
    session_factory: SessionFactory, batch_ids: list[uuid.UUID], message: str
) -> None:
    async with session_factory() as db:
        for row in await repository.get_archives_by_ids(db, batch_ids):
            # 出错信息没变就不写：未配置时每轮扫描都会走到这里，别白更新一行
            if row.transit_sync_error != message:
                row.transit_sync_error = message
        await db.commit()


async def _sync_batch(
    session_factory: SessionFactory,
    bitable: BitableClient,
    settings: SafetySettings,
    batch_ids: list[uuid.UUID],
    exam_summaries: dict[uuid.UUID, dict[str, str]],
) -> int:
    """同步一批：缺行的建行、带着「待更新」的档案改已有的行；失败原样抛给调用方。

    返回本批同步成功的份数。
    """
    async with session_factory() as db:
        archives = await repository.get_archives_by_ids(db, batch_ids)
        levels = await repository.load_level_progress_map(db, [row.id for row in archives])
        sign_records = await repository.load_sign_records_map(db, [row.id for row in archives])
        # 同步开始时读到的「待更新时间」：收尾时它还是这个值才算同步完
        marks = {row.id: row.transit_dirty_at for row in archives}
        # L3-04「线上培训」列与 L3-07 待办提示：批内一次取齐（线上内容每天最多同步一次，
        # 不追求实时——学习侧按天置脏；settings 由调用方传入，批内不重读）
        online_texts = await learn_archive_records.online_texts_by_archives(db, archives)
        learn_titles = (
            await learn_gate.pending_titles_by_archive_level(db, batch_ids)
            if settings.learn_gate_required
            else {}
        )
    app_token = settings.bitable_app_token
    person_table = settings.bitable_table_ids["person"]

    person_ids = {row.id: row.transit_progress_record_id or "" for row in archives}
    missing = [row for row in archives if not person_ids[row.id]]
    if missing:
        created = await bitable.batch_create_records(
            app_token,
            person_table,
            [
                person_fields(
                    row,
                    levels.get(row.id, []),
                    sign_records=sign_records.get(row.id),
                    exam_summaries=exam_summaries.get(row.id),
                    online_texts=online_texts.get(row.id),
                    learn_pending_titles=learn_titles.get(row.id),
                )
                for row in missing
            ],
        )
        ids = _record_ids(created, len(missing), "人员档案表")
        added = dict(zip((row.id for row in missing), ids, strict=True))
        await _save_progress_ids(session_factory, list(added.items()))
        person_ids |= added

    # 同步开始时就带着「待更新」的档案：已有的行改成最新
    changed = [row for row in archives if marks[row.id] is not None]
    person_updates = [
        {
            "record_id": person_ids[row.id],
            "fields": person_fields(
                row,
                levels.get(row.id, []),
                for_update=True,
                sign_records=sign_records.get(row.id),
                exam_summaries=exam_summaries.get(row.id),
                online_texts=online_texts.get(row.id),
                learn_pending_titles=learn_titles.get(row.id),
            ),
        }
        for row in changed
        if person_ids[row.id]
    ]
    if person_updates:
        await bitable.batch_update_records(app_token, person_table, person_updates)
    return await _mark_synced(session_factory, marks)


async def sync_pending(
    session_factory: SessionFactory,
    *,
    client: BitableClient | None = None,
    archive_ids: list[uuid.UUID] | None = None,
    limit: int = MAX_SYNC_PER_ROUND,
) -> TransitStats:
    """把还没同步、或同步过后又有变化的档案写进中转表（每批 ≤20 份）；
    任何失败都不影响已入库的档案。"""
    stats = TransitStats()
    async with session_factory() as db:
        pending = await repository.list_transit_pending(db, limit=limit, archive_ids=archive_ids)
        settings = await load_settings(db)
    if not pending:
        return stats
    pending_ids = [row.id for row in pending]

    # 考核结果来自场次表：每份档案取一次最新成绩摘要，随人员档案行一起写
    async with session_factory() as db:
        exam_summaries = {
            row.id: await repository.latest_exam_summaries(db, row.id) for row in pending
        }

    if not settings.transit_ready:
        await _mark_error(session_factory, pending_ids, NOT_READY_MESSAGE)
        stats.failed = len(pending_ids)
        return stats
    bitable = client
    if bitable is None:
        try:
            bitable = open_bitable()
        except AppException as exc:  # 凭证缺失：不外呼，只记错
            await _mark_error(session_factory, pending_ids, exc.message)
            stats.failed = len(pending_ids)
            return stats

    for start in range(0, len(pending_ids), SYNC_BATCH_SIZE):
        batch_ids = pending_ids[start : start + SYNC_BATCH_SIZE]
        try:
            stats.synced += await _sync_batch(
                session_factory, bitable, settings, batch_ids, exam_summaries
            )
        except FeishuError as exc:
            await _mark_error(session_factory, batch_ids, str(exc))
            stats.failed = len(batch_ids)
            if exc.code is None:  # 传输类失败：本轮熔断，剩下的下一轮再来
                stats.breaker_tripped = True
                logger.warning("safety 中转表同步熔断：%s", exc)
                break
        except Exception as exc:  # noqa: BLE001 — 中转表出任何问题都不能牵连档案
            await _mark_error(session_factory, batch_ids, f"{type(exc).__name__}: {exc}")
            stats.failed = len(batch_ids)
            stats.breaker_tripped = True
            logger.exception("safety 中转表同步异常，本轮停止")
            break
    return stats
