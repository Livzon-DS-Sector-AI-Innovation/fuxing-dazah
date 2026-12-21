"""学习台账（L4-05）：按人看进度、有效时长与核验结果；异常在这里处理。

状态定义（spec-L4.md）：未开始 / 进行中 / 已完成；已逾期（过截止未完成，
叠加显示）；已暂停（有暂停中的会话，带原因）；异常待处理（发生过人脸最终
失败或超时暂停、管理员还没「处理」）。撤回任务不进台账（已作废，历史在
工人端学习记录与档案里）。
姓名/部门显示走 HR 公开接口批量取（快照兜底）；筛选里的「部门」按 HR
归一部门匹配。
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppException
from app.core.time import APP_TZ
from app.modules.hr import public_api as hr
from app.modules.safety.constants import (
    ASSIGNMENT_COMPLETED,
    ASSIGNMENT_NOT_STARTED,
    ASSIGNMENT_OPEN_STATUSES,
    ASSIGNMENT_RECALLED,
    AUDIENCE_EMPLOYEE,
    CARD_CORRECTION,
    EVENT_FACE_FAILED,
    LESSON_DOC,
    LEVEL_NAMES,
)
from app.modules.safety.models import (
    LearnAssignment,
    LearnEvent,
    LearnSession,
    LearnSnapshot,
    LearnStudyRecord,
)
from app.modules.safety.service import learn_assignments, learn_gate
from app.modules.safety.service.change_log import Operator, record_change
from app.modules.safety.service.outbox import enqueue_card

#: 台账行上的级次显示（派生自正典 LEVEL_NAMES；通用课挂在当前级）
_LEVEL_LABELS: dict[str, str] = {
    level.value: name for level, name in LEVEL_NAMES.items()
} | {"common": "通用"}

ENTITY_LEARN_ASSIGNMENT = learn_assignments.ENTITY_LEARN_ASSIGNMENT


@dataclass(frozen=True, slots=True)
class LedgerFilters:
    """台账列表/导出共用的筛选（同一套口径）。"""

    department: str | None = None  # HR 归一部门名
    course_id: uuid.UUID | None = None
    status: str | None = None  # not_started/in_progress/completed/paused/abnormal/overdue/required_pending
    keyword: str | None = None  # 姓名 / 工号 / 课程名（任务快照上 ilike）
    study_from: datetime | None = None  # 最后学习时间下限（含）
    study_to: datetime | None = None  # 最后学习时间上限（不含）


def level_label(tag: str | None) -> str:
    return _LEVEL_LABELS.get(tag or "", tag or "—")


async def ledger_rows(
    db: AsyncSession, filters: LedgerFilters, *, page: int = 1, page_size: int = 20
) -> tuple[list[dict[str, Any]], int]:
    """台账列表一页：筛选 → 聚合 → 状态判定（纯函数拼装）。"""
    hr_briefs = {
        brief.employee_number: brief
        for brief in await hr.list_employees(db, statuses=hr.ACTIVE_STATUSES)
    }
    wanted_nos: set[str] | None = None
    if filters.department:
        normalized = hr.normalize_department(filters.department)
        wanted_nos = {
            no for no, brief in hr_briefs.items() if brief.department in {normalized, filters.department}
        }
        if not wanted_nos:
            return [], 0

    stmt = select(LearnAssignment).where(
        LearnAssignment.is_deleted.is_(False),
        LearnAssignment.status != ASSIGNMENT_RECALLED,
    )
    if filters.course_id is not None:
        stmt = stmt.where(LearnAssignment.course_id == filters.course_id)
    if wanted_nos is not None:
        stmt = stmt.where(LearnAssignment.employee_no.in_(wanted_nos))
    if filters.keyword:
        like = f"%{filters.keyword}%"
        stmt = stmt.where(
            LearnAssignment.employee_name.ilike(like)
            | LearnAssignment.employee_no.ilike(like)
            | LearnAssignment.course_title.ilike(like)
        )
    status = filters.status
    if status == "not_started":
        stmt = stmt.where(LearnAssignment.status == ASSIGNMENT_NOT_STARTED, LearnAssignment.started_at.is_(None))
    elif status == "in_progress":
        stmt = stmt.where(LearnAssignment.status.in_(ASSIGNMENT_OPEN_STATUSES))
    elif status == "completed":
        stmt = stmt.where(LearnAssignment.status == ASSIGNMENT_COMPLETED)
    elif status == "abnormal":
        stmt = stmt.where(
            LearnAssignment.abnormal_at.is_not(None), LearnAssignment.resolved_at.is_(None)
        )
    elif status == "required_pending":
        stmt = stmt.where(
            LearnAssignment.is_required.is_(True),
            LearnAssignment.status.in_(ASSIGNMENT_OPEN_STATUSES),
        )

    rows = (
        (
            await db.execute(
                stmt.order_by(LearnAssignment.updated_at.desc(), LearnAssignment.id)
            )
        )
        .scalars()
        .all()
    )
    assembled = await _assemble(db, rows, hr_briefs)

    # 后置筛选/排序：逾期、暂停、最后学习时间（这些要靠聚合结果判）
    if status == "overdue":
        assembled = [row for row in assembled if row["overdue"]]
    if status == "paused":
        assembled = [row for row in assembled if row["status"] == "paused"]
    if filters.study_from is not None:
        assembled = [
            row
            for row in assembled
            if row["last_study_at"] is not None and row["last_study_at"] >= filters.study_from
        ]
    if filters.study_to is not None:
        assembled = [
            row
            for row in assembled
            if row["last_study_at"] is not None and row["last_study_at"] < filters.study_to
        ]
    total = len(assembled)
    start = (page - 1) * page_size
    page_rows = assembled[start : start + page_size]
    # 内部比较用 datetime，出服务前统一转 ISO 串（带时区），HTTP/导出同一份
    for row in page_rows:
        studied = row["last_study_at"]
        row["last_study_at"] = studied.isoformat() if studied is not None else None
    return page_rows, total


async def ledger_filter_options(db: AsyncSession) -> dict[str, Any]:
    """台账筛选下拉的全量选项：出现过的部门（HR 归一名）与课程（不含已撤回任务）。

    部门口径与台账行显示一致：在职 HR 员工取归一部门，不在职的退回任务快照
    部门（同样归一）。课程取任务快照上的（id, 课程名），按课程名排序。
    """
    rows = (
        (
            await db.execute(
                select(
                    LearnAssignment.employee_no,
                    LearnAssignment.department,
                    LearnAssignment.course_id,
                    LearnAssignment.course_title,
                ).where(
                    LearnAssignment.is_deleted.is_(False),
                    LearnAssignment.status != ASSIGNMENT_RECALLED,
                )
            )
        )
        .all()
    )
    hr_briefs = {
        brief.employee_number: brief
        for brief in await hr.list_employees(db, statuses=hr.ACTIVE_STATUSES)
    }
    departments: set[str] = set()
    courses: dict[str, str] = {}
    for employee_no, snapshot_department, course_id, course_title in rows:
        brief = hr_briefs.get(employee_no)
        normalized = hr.normalize_department(
            brief.department if brief else snapshot_department
        )
        if normalized:
            departments.add(normalized)
        courses.setdefault(str(course_id), course_title)
    return {
        "departments": sorted(departments),
        "courses": [
            {"id": course_id, "title": courses[course_id]}
            for course_id in sorted(courses, key=lambda cid: courses[cid])
        ],
    }


async def _assemble(
    db: AsyncSession,
    rows: Sequence[LearnAssignment],
    hr_briefs: dict[str, hr.HrEmployeeBrief],
) -> list[dict[str, Any]]:
    """一批任务的台账行：进度、分类型时长、验证统计、暂停、异常、发卡、最后学习。"""
    if not rows:
        return []
    ids = [row.id for row in rows]
    counts = await learn_gate._lesson_counts(db, ids)
    seconds = await studied_seconds_by_type(db, ids)
    stats = await verification_stats(db, ids)
    paused_map = await _paused_sessions(db, ids, rows)
    card_status = await learn_assignments.card_status_by_assignment(db, ids)
    last_study = await _last_study_times(db, ids)
    face_enrolled = await _face_enrolled_nos(db, [row.employee_no for row in rows])
    moment = datetime.now(tz=APP_TZ)
    assembled: list[dict[str, Any]] = []
    for row in rows:
        brief = hr_briefs.get(row.employee_no)
        remaining, total_lessons = counts.get(row.id, (0, 0))
        done = max(total_lessons - remaining, 0)
        video_seconds, doc_seconds = seconds.get(row.id, (0.0, 0.0))
        stat = stats.get(row.id, {})
        paused = paused_map.get(row.id)
        abnormal = row.abnormal_at is not None and row.resolved_at is None
        base_status = row.status
        overdue = (
            row.deadline_at is not None
            and row.status != ASSIGNMENT_COMPLETED
            and row.deadline_at < moment
        )
        display_status = base_status
        if abnormal:
            display_status = "abnormal"
        elif paused is not None:
            display_status = "paused"
        assembled.append(
            {
                "id": str(row.id),
                "employee_no": row.employee_no,
                "employee_name": brief.name if brief else row.employee_name,
                "department": (brief.department if brief else None) or row.department,
                "course_id": str(row.course_id),
                "course_title": row.course_title,
                "level_tag": row.level_tag,
                "level_label": level_label(row.archive_level or row.level_tag),
                "is_required": row.is_required,
                "lesson_total": total_lessons,
                "lesson_done": done,
                "progress_percent": int(done / total_lessons * 100) if total_lessons else 0,
                "video_seconds": video_seconds,
                "doc_seconds": doc_seconds,
                "total_seconds": video_seconds + doc_seconds,
                "status": display_status,
                "base_status": base_status,
                "overdue": overdue,
                "paused_reason": (paused or {}).get("reason"),
                "deadline_at": row.deadline_at.isoformat() if row.deadline_at else None,
                "started_at": row.started_at.isoformat() if row.started_at else None,
                "completed_at": row.completed_at.isoformat() if row.completed_at else None,
                "face_issued": int(stat.get("face_issued", 0)),
                "face_passed": int(stat.get("face_passed", 0)),
                "face_failed": int(stat.get("face_failed", 0)),
                "face_enrolled": row.employee_no in face_enrolled,
                "tap_issued": int(stat.get("tap_issued", 0)),
                "tap_passed": int(stat.get("tap_passed", 0)),
                "tap_timeout": int(stat.get("tap_timeout", 0)),
                "card_status": card_status.get(row.id),
                "last_study_at": last_study.get(row.id),
                "abnormal_at": row.abnormal_at.isoformat() if row.abnormal_at else None,
                "abnormal_reason": row.abnormal_reason,
                "resolved_at": row.resolved_at.isoformat() if row.resolved_at else None,
            }
        )
    # 装配完成（排序保持查询序：updated_at 倒序）
    return assembled


async def studied_seconds_by_type(
    db: AsyncSession, assignment_ids: Sequence[uuid.UUID]
) -> dict[uuid.UUID, tuple[float, float]]:
    """每个任务的（视频有效秒, 教材有效秒）：按日聚合行分类型求和。"""
    if not assignment_ids:
        return {}
    rows = (
        await db.execute(
            select(
                LearnStudyRecord.assignment_id,
                LearnStudyRecord.record_type,
                func.sum(LearnStudyRecord.recorded_seconds),
            )
            .where(
                LearnStudyRecord.assignment_id.in_(assignment_ids),
                LearnStudyRecord.is_deleted.is_(False),
            )
            .group_by(LearnStudyRecord.assignment_id, LearnStudyRecord.record_type)
        )
    ).all()
    result: dict[uuid.UUID, tuple[float, float]] = {}
    for assignment_id, record_type, seconds in rows:
        video, doc = result.get(assignment_id, (0.0, 0.0))
        if record_type == LESSON_DOC:
            doc = float(seconds or 0.0)
        else:
            video = float(seconds or 0.0)
        result[assignment_id] = (video, doc)
    return result


async def verification_stats(
    db: AsyncSession, assignment_ids: Sequence[uuid.UUID]
) -> dict[uuid.UUID, dict[str, int]]:
    """每个任务的验证统计：点按（发出/通过/超时）来自会话聚合，人脸失败次数来自事件。"""
    if not assignment_ids:
        return {}
    result: dict[uuid.UUID, dict[str, int]] = {}
    session_rows = (
        await db.execute(
            select(
                LearnSession.assignment_id,
                func.sum(LearnSession.challenge_issued),
                func.sum(LearnSession.challenge_passed),
                func.sum(LearnSession.challenge_timeout),
                func.sum(LearnSession.face_issued),
                func.sum(LearnSession.face_passed),
            )
            .where(
                LearnSession.assignment_id.in_(assignment_ids),
                LearnSession.is_deleted.is_(False),
            )
            .group_by(LearnSession.assignment_id)
        )
    ).all()
    for assignment_id, tap_i, tap_p, tap_t, face_i, face_p in session_rows:
        result[assignment_id] = {
            "tap_issued": int(tap_i or 0),
            "tap_passed": int(tap_p or 0),
            "tap_timeout": int(tap_t or 0),
            "face_issued": int(face_i or 0),
            "face_passed": int(face_p or 0),
            "face_failed": 0,
        }
    event_rows = (
        await db.execute(
            select(LearnEvent.assignment_id, func.count())
            .where(
                LearnEvent.assignment_id.in_(assignment_ids),
                LearnEvent.event_type == EVENT_FACE_FAILED,
                LearnEvent.is_deleted.is_(False),
            )
            .group_by(LearnEvent.assignment_id)
        )
    ).all()
    for assignment_id, failed in event_rows:
        result.setdefault(assignment_id, {"face_failed": 0})["face_failed"] = int(failed)
    return result


async def _paused_sessions(
    db: AsyncSession, assignment_ids: Sequence[uuid.UUID], assignments: Sequence[LearnAssignment]
) -> dict[uuid.UUID, dict[str, Any]]:
    """每个任务暂停中的会话（至多一个）＋暂停原因（验证超时/人脸未通过/人脸超时）。

    人脸暂停的原因细分取任务上的 abnormal_reason（face_failed/face_timeout）；
    待处理异常已被「异常待处理」状态优先显示，这里的细分供「已暂停」的普通
    点按超时与已处理的异常行显示。
    """
    if not assignment_ids:
        return {}
    abnormal_by_id = {row.id: row.abnormal_reason for row in assignments}
    rows = (
        await db.execute(
            select(LearnSession)
            .where(
                LearnSession.assignment_id.in_(assignment_ids),
                LearnSession.status == "paused",
                LearnSession.is_deleted.is_(False),
            )
            .order_by(LearnSession.started_at.desc(), LearnSession.id)
        )
    ).scalars()
    picked: dict[uuid.UUID, LearnSession] = {}
    for session in rows:
        picked.setdefault(session.assignment_id, session)
    from app.modules.safety.constants import CHALLENGE_FACE  # noqa: PLC0415

    result: dict[uuid.UUID, dict[str, Any]] = {}
    for assignment_id, session in picked.items():
        if session.challenge_type == CHALLENGE_FACE:
            reason = abnormal_by_id.get(assignment_id) or "face_failed"
        else:
            reason = "challenge_timeout"
        result[assignment_id] = {"session_id": str(session.id), "reason": reason}
    return result


async def _face_enrolled_nos(
    db: AsyncSession, employee_nos: Sequence[str]
) -> set[str]:
    """这批人里有**有效**底照（自拍注册或照片库照片）的工号集合（台账列态用）。"""
    from app.modules.safety.models import LearnFaceProfile  # noqa: PLC0415
    from app.modules.safety.service import learn_face_library  # noqa: PLC0415

    if not employee_nos:
        return set()
    profile_rows = (
        await db.execute(
            select(LearnFaceProfile.employee_no).where(
                LearnFaceProfile.employee_no.in_(employee_nos),
                LearnFaceProfile.is_deleted.is_(False),
            )
        )
    ).all()
    enrolled = {row[0] for row in profile_rows}
    enrolled |= await learn_face_library.live_photo_nos(db, employee_nos)
    return enrolled


async def _last_study_times(
    db: AsyncSession, assignment_ids: Sequence[uuid.UUID]
) -> dict[uuid.UUID, datetime | None]:
    """每个任务的最后学习时间（会话最后一拍；没有会话为 None）。

    返回 aware ``datetime``（列是 timestamptz），与 ``LedgerFilters.study_from`` /
    ``study_to`` 同类型可比；对外输出（HTTP/导出）由调用方再转 ISO 串。
    """
    if not assignment_ids:
        return {}
    rows = (
        await db.execute(
            select(
                LearnSession.assignment_id,
                func.max(LearnSession.last_heartbeat_at),
            )
            .where(
                LearnSession.assignment_id.in_(assignment_ids),
                LearnSession.is_deleted.is_(False),
            )
            .group_by(LearnSession.assignment_id)
        )
    ).all()
    return {row[0]: row[1] for row in rows}


async def ledger_detail(db: AsyncSession, assignment_id: uuid.UUID) -> dict[str, Any] | None:
    """记录详情：任务信息＋每节进度＋事件时间线＋验证统计＋抓拍缩略引用。

    状态口径与列表一致（异常/暂停优先显示），并补上暂停原因、异常原因与
    处理时间（这些在任务行上，基础详情不含）。
    """
    detail = await learn_assignments.assignment_detail(db, assignment_id)
    if detail is None:
        return None
    assignment_row = await learn_assignments.get_assignment(db, assignment_id)
    assert assignment_row is not None  # 基础详情能取到，任务行必然在
    events = (
        (
            await db.execute(
                select(LearnEvent)
                .where(
                    LearnEvent.assignment_id == assignment_id,
                    LearnEvent.is_deleted.is_(False),
                )
                .order_by(LearnEvent.created_at, LearnEvent.id)
                .limit(200)
            )
        )
        .scalars()
        .all()
    )
    snapshots = (
        (
            await db.execute(
                select(
                    LearnSnapshot.id,
                    LearnSnapshot.kind,
                    LearnSnapshot.result,
                    LearnSnapshot.score,
                    LearnSnapshot.created_at,
                    LearnSnapshot.object_key,
                )
                .where(
                    LearnSnapshot.assignment_id == assignment_id,
                    LearnSnapshot.is_deleted.is_(False),
                )
                .order_by(LearnSnapshot.created_at.desc(), LearnSnapshot.id)
                .limit(50)
            )
        )
        .all()
    )
    stats = await verification_stats(db, [assignment_id])
    paused_map = await _paused_sessions(db, [assignment_id], [assignment_row])
    paused_reason = (paused_map.get(assignment_id) or {}).get("reason")
    abnormal = assignment_row.abnormal_at is not None and assignment_row.resolved_at is None
    display_status = detail["status"]
    if abnormal:
        display_status = "abnormal"
    elif paused_reason is not None:
        display_status = "paused"
    return {
        **detail,
        "status": display_status,
        "paused_reason": paused_reason,
        "abnormal_at": assignment_row.abnormal_at.isoformat() if assignment_row.abnormal_at else None,
        "abnormal_reason": assignment_row.abnormal_reason,
        "resolved_at": assignment_row.resolved_at.isoformat() if assignment_row.resolved_at else None,
        "events": [
            {
                "event_type": event.event_type,
                "detail": event.detail,
                "created_at": event.created_at.isoformat(),
            }
            for event in events
        ],
        "snapshots": [
            {
                "id": str(row[0]),
                "kind": row[1],
                "result": row[2],
                "score": row[3],
                "created_at": row[4].isoformat(),
                "has_image": bool(row[5]),
            }
            for row in snapshots
        ],
        "verification": stats.get(assignment_id, {}),
    }


async def remind_assignment(
    db: AsyncSession, assignment_id: uuid.UUID, *, operator: Operator, moment: datetime
) -> bool:
    """催办：立刻给员工本人发一条学习提醒（带「我的学习」入口说明）；返回是否入队。"""
    assignment = await learn_assignments.get_assignment(db, assignment_id)
    if assignment is None:
        raise AppException(status_code=404, message="学习任务不存在")
    if assignment.status in (ASSIGNMENT_COMPLETED, ASSIGNMENT_RECALLED):
        raise AppException(status_code=409, message="这个任务已完成或已撤回，不需要催办")
    if not assignment.recipient_feishu_user_id:
        raise AppException(status_code=409, message="这个人没有平台账号，发不出提醒")
    queued = await enqueue_card(
        db,
        archive_id=assignment.archive_id,
        card_type=CARD_CORRECTION,
        audience=AUDIENCE_EMPLOYEE,
        dedupe_key=f"learn_remind:{assignment.id}:{moment.strftime('%Y%m%d%H%M')}",
        payload={
            "title": "学习提醒",
            "lines": [
                f"您有一门线上安全课还没学完：《{assignment.course_title}》。",
                (
                    f"截止时间：{assignment.deadline_at.astimezone(APP_TZ).strftime('%Y-%m-%d')}。"
                    if assignment.deadline_at
                    else "请在培训期内尽快完成。"
                ),
                "在飞书工作台打开「在线安全学习」（/learn）即可继续学习。",
            ],
            "recipient": assignment.recipient_feishu_user_id,
        },
    )
    await record_change(
        db,
        archive_id=assignment.archive_id,
        entity=ENTITY_LEARN_ASSIGNMENT,
        entity_id=str(assignment.id),
        field_name="remind",
        old_value=None,
        new_value=f"催办《{assignment.course_title}》",
        operator=operator,
        reason="学习台账操作",
    )
    await db.flush()
    return queued.created


async def resolve_abnormal(
    db: AsyncSession, assignment_id: uuid.UUID, *, operator: Operator, moment: datetime
) -> dict[str, Any]:
    """处理异常：落 resolved_at（异常时间与原因保留作历史）；留痕。"""
    assignment = await learn_assignments.get_assignment(db, assignment_id)
    if assignment is None:
        raise AppException(status_code=404, message="学习任务不存在")
    if assignment.abnormal_at is None or assignment.resolved_at is not None:
        raise AppException(status_code=409, message="这个任务没有待处理的异常")
    assignment.resolved_at = moment
    await db.flush()
    refreshed = (
        await db.execute(
            select(LearnAssignment)
            .where(LearnAssignment.id == assignment_id)
            .execution_options(populate_existing=True)
        )
    ).scalar_one()
    await record_change(
        db,
        archive_id=assignment.archive_id,
        entity=ENTITY_LEARN_ASSIGNMENT,
        entity_id=str(assignment_id),
        field_name="resolve",
        old_value=assignment.abnormal_reason,
        new_value="已处理",
        operator=operator,
        reason="学习台账操作",
    )
    await db.flush()
    return {
        "id": str(refreshed.id),
        "status": refreshed.status,
        "abnormal_at": refreshed.abnormal_at.isoformat() if refreshed.abnormal_at else None,
        "abnormal_reason": refreshed.abnormal_reason,
        "resolved_at": refreshed.resolved_at.isoformat() if refreshed.resolved_at else None,
    }


# ── 导出 Excel ──


def _as_app_tz(value: datetime) -> datetime:
    """DB/ISO 时间 → 应用时区（naive 值按应用时区补，不依赖机器本地时区）。"""
    return value.replace(tzinfo=APP_TZ) if value.tzinfo is None else value.astimezone(APP_TZ)


def _fmt_export_date(value: str | None) -> str:
    """ISO 时间串 → 北京时间日期（Excel 单元格格式；空值给空串）。"""
    if not value:
        return ""
    return _as_app_tz(datetime.fromisoformat(value)).strftime("%Y-%m-%d")


def _fmt_export_datetime(value: str | None) -> str:
    """ISO 时间串 → 北京时间「YYYY-MM-DD HH:MM:SS」（Excel 单元格格式；空值给空串）。"""
    if not value:
        return ""
    return _as_app_tz(datetime.fromisoformat(value)).strftime("%Y-%m-%d %H:%M:%S")


EXPORT_HEADERS = [
    "姓名", "工号", "部门", "课程", "必修/选修", "级次", "进度",
    "每节完成情况", "视频有效(分钟)", "教材有效(分钟)", "累计(分钟)",
    "截止时间", "状态", "人脸核验", "点按验证", "发卡状态", "最后学习时间",
]


def export_row(row: dict[str, Any]) -> list[Any]:
    """一行台账 → 一行 Excel（状态带逾期叠加；核验列按 spec 文案）。"""
    lessons = f"{row['lesson_done']}/{row['lesson_total']} 节"
    status_text = {
        "not_started": "未开始",
        "in_progress": "进行中",
        "completed": "已完成",
        "paused": "已暂停",
        "abnormal": "异常待处理",
    }.get(row["status"], row["status"])
    if row["overdue"] and row["status"] != "completed":
        status_text += "·已逾期"
    face = (
        f"{row['face_passed']}/{row['face_issued']} 通过"
        if row["face_issued"] > 0
        else ("N 次未通过" if row["face_failed"] > 0 else "—")
    )
    tap = (
        f"通过 {row['tap_passed']}/发出 {row['tap_issued']}/超时 {row['tap_timeout']}"
        if row["tap_issued"] > 0
        else "—"
    )
    return [
        row["employee_name"],
        row["employee_no"],
        row["department"] or "",
        row["course_title"],
        "必修" if row["is_required"] else "选修",
        row["level_label"],
        f"{row['progress_percent']}%",
        lessons,
        round(row["video_seconds"] / 60),
        round(row["doc_seconds"] / 60),
        round(row["total_seconds"] / 60),
        _fmt_export_date(row["deadline_at"]),
        status_text,
        face,
        tap,
        row["card_status"] or "",
        _fmt_export_datetime(row["last_study_at"]),
    ]


def export_workbook(rows: list[dict[str, Any]]) -> Any:
    """台账行 → openpyxl 工作簿（列与筛选同口径；调用方转下载响应）。"""
    from openpyxl import Workbook  # noqa: PLC0415

    from app.modules.safety.service.learn_xlsx import write_sheet  # noqa: PLC0415

    wb = Workbook()
    ws = wb.active
    assert ws is not None  # 新建工作簿必有活动表
    ws.title = "学习台账"
    write_sheet(ws, EXPORT_HEADERS, [export_row(row) for row in rows])
    return wb
