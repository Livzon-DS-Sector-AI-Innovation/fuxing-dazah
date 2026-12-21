"""培训记录汇总（L3-02）：每一级的培训记录 = 线下培训日 + 线上学习条目。

口径（spec-L3.md）：
- 线上学习条目来自 ``learn_study_records``（按日聚合行），只统计挂**未撤回任务**
  的记录（Q7 甲）；撤回任务的学习记录只在工人端「学习记录」可见。
- 线下培训日来自级次行 ``scheduled_dates``（确认过的是「培训」，没确认的是「预选」）。
- 时间线：三级合在一起按日期升序，同日线下在前。
- 中转表的「线上培训」文案与导出明细都从这里的装配函数取数，不各自写 SQL。
线上时长一律分钟展示（不折算学时）。
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.safety.constants import (
    ASSIGNMENT_COMPLETED,
    ASSIGNMENT_RECALLED,
    LESSON_DOC,
    LEVEL_ORDER,
)
from app.modules.safety.models import (
    LearnAssignment,
    LearnLesson,
    LearnLessonProgress,
    LearnMedia,
    LearnSession,
    LearnStudyRecord,
    TrainingArchive,
    TrainingLevelProgress,
)
from app.modules.safety.service.learn_gate import pending_titles_by_archive_level
from app.modules.safety.service.progress import trainer_name

logger = logging.getLogger(__name__)

#: 教材每页的估算秒数（分母展示用，L2 同口径）
DOC_PAGE_ESTIMATE_SECONDS = 60.0


@dataclass(frozen=True, slots=True)
class OnlineEntry:
    """一条线上学习条目（某天、某任务、某小节的有效时长）。"""

    date: date
    level_code: str | None
    course_title: str
    lesson_title: str
    record_type: str  # video / doc
    studied_seconds: float
    is_required: bool
    course_completed: bool
    challenge_issued: int = 0
    challenge_passed: int = 0
    challenge_timeout: int = 0
    verification_method: str = "tap"  # face / tap（该任务有过人脸通过 →「人脸核验」）


@dataclass(frozen=True, slots=True)
class OfflineDay:
    """一个线下培训日（确认过＝培训；没确认＝预选）。"""

    date: date
    is_scheduled: bool  # True＝已确认排期（培训）；False＝只是预选（培训师还没确认）
    actual_hours: float | None
    trainer: str | None
    level_status: str


@dataclass(frozen=True, slots=True)
class LevelTrainingRecords:
    """一级的培训记录：线下日＋线上条目（各自按时间升序）。"""

    level_code: str
    offline_days: list[OfflineDay] = field(default_factory=list)
    online_entries: list[OnlineEntry] = field(default_factory=list)
    online_total_seconds: float = 0.0


@dataclass(frozen=True, slots=True)
class ArchiveTrainingRecords:
    """一份档案的培训记录汇总（接口响应与中转表/导出共用的底座）。"""

    levels: list[LevelTrainingRecords]
    timeline: list[dict[str, Any]]
    online_total_seconds: float
    required_pending_levels: list[str]
    required_pending_count: int = 0  # 未完成必修线上课的门数（总览「必修未完成 N 门」）


#: 分钟展示的四舍五入（round() 是银行家舍入，半分钟会舍向偶数）
def _minutes(seconds: float) -> int:
    return int(seconds / 60 + 0.5)


async def _archive_tasks_by_level(
    db: AsyncSession, archive: TrainingArchive
) -> dict[str, list[LearnAssignment]]:
    """这份档案的任务（未删除、未撤回），按挂的级次分组。"""
    rows = (
        (
            await db.execute(
                select(LearnAssignment)
                .where(
                    LearnAssignment.archive_id == archive.id,
                    LearnAssignment.is_deleted.is_(False),
                    LearnAssignment.status != ASSIGNMENT_RECALLED,
                )
                .order_by(LearnAssignment.created_at, LearnAssignment.id)
            )
        )
        .scalars()
        .all()
    )
    by_level: dict[str, list[LearnAssignment]] = {}
    for row in rows:
        key = row.archive_level or ""
        by_level.setdefault(key, []).append(row)
    return by_level


async def _completed_keys(
    db: AsyncSession, assignment_ids: Sequence[uuid.UUID]
) -> set[tuple[uuid.UUID, uuid.UUID]]:
    """这些任务里学完的（任务, 小节）键。"""
    if not assignment_ids:
        return set()
    rows = (
        await db.execute(
            select(LearnLessonProgress.assignment_id, LearnLessonProgress.lesson_id).where(
                LearnLessonProgress.assignment_id.in_(assignment_ids),
                LearnLessonProgress.completed.is_(True),
                LearnLessonProgress.is_deleted.is_(False),
            )
        )
    ).all()
    return {(row[0], row[1]) for row in rows}


async def _challenge_counts(
    db: AsyncSession, assignment_ids: Sequence[uuid.UUID]
) -> dict[uuid.UUID, tuple[int, int, int]]:
    """每个任务的验证计数（发出/通过/超时；会话表按任务求和）。"""
    if not assignment_ids:
        return {}
    rows = (
        await db.execute(
            select(
                LearnSession.assignment_id,
                func.sum(LearnSession.challenge_issued),
                func.sum(LearnSession.challenge_passed),
                func.sum(LearnSession.challenge_timeout),
            )
            .where(
                LearnSession.assignment_id.in_(assignment_ids),
                LearnSession.is_deleted.is_(False),
            )
            .group_by(LearnSession.assignment_id)
        )
    ).all()
    return {
        row[0]: (int(row[1] or 0), int(row[2] or 0), int(row[3] or 0)) for row in rows
    }


async def _face_passed_tasks(
    db: AsyncSession, assignment_ids: Sequence[uuid.UUID]
) -> set[uuid.UUID]:
    """有过人脸核验通过的任务（会话表 face_passed 求和 > 0）——「人脸核验」标签用。"""
    if not assignment_ids:
        return set()
    rows = (
        await db.execute(
            select(LearnSession.assignment_id)
            .where(
                LearnSession.assignment_id.in_(assignment_ids),
                LearnSession.face_passed > 0,
                LearnSession.is_deleted.is_(False),
            )
            .group_by(LearnSession.assignment_id)
        )
    ).all()
    return {row[0] for row in rows}


async def _course_totals(
    db: AsyncSession, course_ids: Sequence[uuid.UUID]
) -> dict[uuid.UUID, float]:
    """课程的估算总秒数：视频取时长、教材按页数估（分母展示用）。"""
    if not course_ids:
        return {}
    rows = (
        await db.execute(
            select(
                LearnLesson.course_id,
                LearnMedia.duration_seconds,
                LearnMedia.page_count,
                LearnLesson.lesson_type,
            )
            .join(LearnMedia, LearnMedia.id == LearnLesson.media_id, isouter=True)
            .where(
                LearnLesson.course_id.in_(course_ids),
                LearnLesson.is_deleted.is_(False),
            )
        )
    ).all()
    totals: dict[uuid.UUID, float] = {}
    for course_id, duration, page_count, lesson_type in rows:
        seconds = (
            float(duration or 0.0)
            if lesson_type != LESSON_DOC
            else float(page_count or 1) * DOC_PAGE_ESTIMATE_SECONDS
        )
        totals[course_id] = totals.get(course_id, 0.0) + seconds
    return totals


async def online_entries_by_level(
    db: AsyncSession, archive: TrainingArchive
) -> dict[str, list[OnlineEntry]]:
    """这份档案各级的线上学习条目（按日升序；只算未撤回任务，Q7 甲）。"""
    from app.modules.safety.service.learn_enroll import has_base_photo  # noqa: PLC0415

    tasks_by_level = await _archive_tasks_by_level(db, archive)
    all_tasks = [task for tasks in tasks_by_level.values() for task in tasks]
    if not all_tasks:
        return {}
    task_ids = [task.id for task in all_tasks]
    completed = await _completed_keys(db, task_ids)
    challenges = await _challenge_counts(db, task_ids)
    face_passed = await _face_passed_tasks(db, task_ids)
    # 核验方式＝有**当前有效**底照（照片库或自拍注册）且该任务人脸通过过（底照
    # 重置/删除后旧条目回落「点按」）
    face_enrolled = await has_base_photo(db, archive.employee_number)
    task_by_id = {task.id: task for task in all_tasks}

    rows = (
        await db.execute(
            select(
                LearnStudyRecord,
                LearnLesson.title,
            )
            .join(LearnLesson, LearnLesson.id == LearnStudyRecord.lesson_id)
            .where(
                LearnStudyRecord.assignment_id.in_(task_ids),
                LearnStudyRecord.is_deleted.is_(False),
                LearnLesson.is_deleted.is_(False),
            )
            .order_by(LearnStudyRecord.study_date, LearnStudyRecord.created_at)
        )
    ).all()
    entries: list[OnlineEntry] = []
    for record, lesson_title in rows:
        task = task_by_id[record.assignment_id]
        issued, passed, timeout = challenges.get(record.assignment_id, (0, 0, 0))
        entries.append(
            OnlineEntry(
                date=record.study_date,
                level_code=task.archive_level,
                course_title=task.course_title,
                lesson_title=lesson_title,
                record_type=record.record_type,
                studied_seconds=float(record.recorded_seconds),
                is_required=task.is_required,
                course_completed=(record.assignment_id, record.lesson_id) in completed,
                challenge_issued=issued,
                challenge_passed=passed,
                challenge_timeout=timeout,
                verification_method=(
                    "face" if face_enrolled and record.assignment_id in face_passed else "tap"
                ),
            )
        )
    by_level: dict[str, list[OnlineEntry]] = {}
    for entry in entries:
        by_level.setdefault(entry.level_code or "", []).append(entry)
    for level_entries in by_level.values():
        level_entries.sort(key=lambda item: item.date)
    return by_level


def offline_days_of(
    archive: TrainingArchive, row: TrainingLevelProgress | None
) -> list[OfflineDay]:
    """一级的线下培训日（预选或已确认；升序）。"""
    if row is None:
        return []
    days: list[date] = []
    for raw in row.scheduled_dates or []:
        try:
            days.append(date.fromisoformat(str(raw)))
        except ValueError:
            continue
    return [
        OfflineDay(
            date=day,
            is_scheduled=row.trainer_confirmed_at is not None,
            actual_hours=float(row.actual_hours) if row.actual_hours is not None else None,
            trainer=trainer_name(archive, row),
            level_status=row.level_status,
        )
        for day in sorted(days)
    ]


async def collect_training_records(
    db: AsyncSession, archive: TrainingArchive
) -> ArchiveTrainingRecords:
    """一份档案的培训记录：三级各自的线下日＋线上条目＋合并时间线。"""
    levels = {
        row.level_code: row
        for row in (
            await db.execute(
                select(TrainingLevelProgress).where(
                    TrainingLevelProgress.archive_id == archive.id,
                    TrainingLevelProgress.is_deleted.is_(False),
                )
            )
        ).scalars()
    }
    entries_by_level = await online_entries_by_level(db, archive)
    pending_titles = await pending_titles_by_archive_level(db, [archive.id])
    pending_by_level = pending_titles.get(archive.id) or {}
    pending_levels = sorted(pending_by_level.keys())
    pending_count = sum(len(titles) for titles in pending_by_level.values())

    level_records: list[LevelTrainingRecords] = []
    timeline: list[dict[str, Any]] = []
    for level in LEVEL_ORDER:
        code = level.value
        row = levels.get(code)
        offline = offline_days_of(archive, row)
        entries = entries_by_level.get(code, [])
        total = sum(entry.studied_seconds for entry in entries)
        level_records.append(
            LevelTrainingRecords(
                level_code=code,
                offline_days=offline,
                online_entries=entries,
                online_total_seconds=total,
            )
        )
        for day in offline:
            timeline.append(
                {
                    "kind": "offline",
                    "date": day.date.isoformat(),
                    "level_code": code,
                    "is_scheduled": day.is_scheduled,
                    "actual_hours": day.actual_hours,
                    "trainer": day.trainer,
                    "level_status": day.level_status,
                }
            )
        for entry in entries:
            timeline.append(
                {
                    "kind": "online",
                    "date": entry.date.isoformat(),
                    "level_code": code,
                    "course_title": entry.course_title,
                    "lesson_title": entry.lesson_title,
                    "record_type": entry.record_type,
                    "studied_seconds": entry.studied_seconds,
                    "is_required": entry.is_required,
                    "course_completed": entry.course_completed,
                    "challenge_issued": entry.challenge_issued,
                    "challenge_passed": entry.challenge_passed,
                    "challenge_timeout": entry.challenge_timeout,
                    "verification_method": entry.verification_method,
                }
            )
    # 同日线下在前；日期统一按本地自然日排序
    timeline.sort(key=lambda item: (item["date"], 0 if item["kind"] == "offline" else 1))
    return ArchiveTrainingRecords(
        levels=level_records,
        timeline=timeline,
        online_total_seconds=sum(item.online_total_seconds for item in level_records),
        required_pending_levels=pending_levels,
        required_pending_count=pending_count,
    )


# ── 中转表文案（L3-04 调用）──


def _texts_from_tasks(
    tasks_by_level: dict[str, list[LearnAssignment]],
    totals: dict[uuid.UUID, float],
    seconds_by_task: dict[uuid.UUID, float],
) -> dict[str, str]:
    """一级一列的文案正文（spec-L3.md「中转表字段文案」）：没有线上课留空串。

    首行「N 门（必修 M）· 已完成 K 门 · 累计 T 分钟」；每门一行
    「·课程名（必修）已完成 X 分钟」或「·课程名（选修）未完成 X/Y 分钟」
    （X/Y＝已学/课程估算总分钟；口径＝挂该档案该级、未撤回的任务）。
    """
    texts: dict[str, str] = {}
    for level in LEVEL_ORDER:
        tasks = tasks_by_level.get(level.value)
        if not tasks:
            texts[level.value] = ""
            continue
        required_count = sum(1 for task in tasks if task.is_required)
        done_count = sum(1 for task in tasks if task.status == ASSIGNMENT_COMPLETED)
        total_minutes = _minutes(sum(seconds_by_task.get(task.id, 0.0) for task in tasks))
        lines = [
            f"{len(tasks)} 门（必修 {required_count}）· 已完成 {done_count} 门 · 累计 {total_minutes} 分钟"
        ]
        for task in tasks:
            studied = seconds_by_task.get(task.id, 0.0)
            minutes = _minutes(studied)
            kind = "必修" if task.is_required else "选修"
            if task.status == ASSIGNMENT_COMPLETED:
                lines.append(f"·{task.course_title}（{kind}）已完成 {minutes} 分钟")
            else:
                budget = max(1, _minutes(totals.get(task.course_id, 0.0)))
                lines.append(f"·{task.course_title}（{kind}）未完成 {minutes}/{budget} 分钟")
        texts[level.value] = "\n".join(lines)
    return texts


async def online_texts_by_archives(
    db: AsyncSession, archives: Sequence[TrainingArchive]
) -> dict[uuid.UUID, dict[str, str]]:
    """每份档案每级的「线上培训」列文案（中转表同步批用；收已加载的档案行）。

    批内三次聚合（任务、课程估算、已学秒数），不逐档案重查。
    """
    if not archives:
        return {}
    archive_ids = [archive.id for archive in archives]
    rows = (
        (
            await db.execute(
                select(LearnAssignment)
                .where(
                    LearnAssignment.archive_id.in_(archive_ids),
                    LearnAssignment.is_deleted.is_(False),
                    LearnAssignment.status != ASSIGNMENT_RECALLED,
                )
                .order_by(LearnAssignment.created_at, LearnAssignment.id)
            )
        )
        .scalars()
        .all()
    )
    tasks_by_archive: dict[uuid.UUID, dict[str, list[LearnAssignment]]] = {}
    for row in rows:
        key = row.archive_level or ""
        tasks_by_archive.setdefault(row.archive_id or uuid.UUID(int=0), {}).setdefault(
            key, []
        ).append(row)
    all_tasks = list(rows)
    totals = await _course_totals(db, [task.course_id for task in all_tasks]) if all_tasks else {}
    seconds_by_task: dict[uuid.UUID, float] = {}
    if all_tasks:
        seconds_by_task = {
            row[0]: float(row[1] or 0.0)
            for row in (
                await db.execute(
                    select(
                        LearnStudyRecord.assignment_id,
                        func.sum(LearnStudyRecord.recorded_seconds),
                    )
                    .where(
                        LearnStudyRecord.assignment_id.in_([task.id for task in all_tasks]),
                        LearnStudyRecord.is_deleted.is_(False),
                    )
                    .group_by(LearnStudyRecord.assignment_id)
                )
            ).all()
        }
    result: dict[uuid.UUID, dict[str, str]] = {}
    for archive in archives:
        tasks_by_level = tasks_by_archive.get(archive.id, {})
        if not tasks_by_level:
            result[archive.id] = {level.value: "" for level in LEVEL_ORDER}
            continue
        result[archive.id] = _texts_from_tasks(tasks_by_level, totals, seconds_by_task)
    return result


async def online_texts_for_archive(
    db: AsyncSession, archive: TrainingArchive
) -> dict[str, str]:
    """单档案版的「线上培训」文案（与批量版同一套取数与拼装）。"""
    return (await online_texts_by_archives(db, [archive])).get(archive.id, {})
