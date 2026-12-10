"""停滞判定纯函数（M5，08 卡）：每个情形一正一反、从第一张卡算起、终审不催、管线取第一个。

不碰数据库：全部用模型实例直接构造输入。
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID

from app.core.time import APP_TZ
from app.modules.safety.constants import (
    AUDIENCE_COMPANY_TRAINER,
    AUDIENCE_DEPT_MANAGER,
    AUDIENCE_DEPT_TRAINER,
    AUDIENCE_EMPLOYEE,
    AUDIENCE_SAFETY_OFFICE,
    LEVEL_PENDING_RESULT,
    LEVEL_PENDING_SCHEDULE,
    LEVEL_PENDING_SIGN,
    LEVEL_PENDING_START,
    LEVEL_TRAINING,
    SIGN_CAPTURED,
    SIGN_PENDING_SIGN,
)
from app.modules.safety.models import (
    CardDelivery,
    ExamSession,
    SignRecord,
    TrainingArchive,
    TrainingLevelProgress,
)
from app.modules.safety.service.config import SafetySettings
from app.modules.safety.service.followup_detect import (
    SITUATION_COMPLETE_NOT_CONFIRMED,
    SITUATION_EXAM_NOT_TAKEN,
    SITUATION_NO_EXAM,
    SITUATION_SIGN_PENDING,
    SITUATION_TASK_NOT_SCHEDULED,
    SITUATION_TEAM_CONFIRM,
    SITUATION_UNREACHED,
    SITUATION_WORK_CERT_PENDING,
    first_stuck_case,
    score_fetch_error_case,
    wait_text,
)

ARCHIVE_ID = UUID(int=0x5E7)
NOW = datetime(2026, 12, 20, 12, 0, tzinfo=APP_TZ)
SETTINGS = SafetySettings()  # 全默认阈值：1/2/2/5 天、48h、3 天、1h、48h、48h


def _archive(**extra: Any) -> TrainingArchive:
    fields: dict[str, Any] = {
        "archive_no": "2026-M5T-1",
        "employee_number": "M5T-1",
        "name": "张三",
        "department": "M5TEST-部门",
        "position": "萃取操作工",
        "hire_date": date(2026, 12, 1),
        "overall_status": "引导中",
        "current_level": "company",
    }
    fields.update(extra)
    return TrainingArchive(**fields)


def _level(code: str, status: str, **extra: Any) -> TrainingLevelProgress:
    return TrainingLevelProgress(
        archive_id=ARCHIVE_ID, level_code=code, level_status=status, required_hours=8, **extra
    )


def _delivery(
    card_type: str,
    audience: str,
    *,
    level_code: str | None = None,
    status: str = "sent",
    sent_at: datetime | None = None,
    created_at: datetime | None = None,
) -> CardDelivery:
    return CardDelivery(
        archive_id=ARCHIVE_ID,
        card_type=card_type,
        audience=audience,
        level_code=level_code,
        dedupe_key=f"t:{card_type}:{level_code}",
        status=status,
        sent_at=sent_at,
        created_at=created_at or sent_at,
    )


def _session(level: str = "company", status: str = "待作答") -> ExamSession:
    return ExamSession(
        archive_id=ARCHIVE_ID, level_code=level, session_no=1, token="tok", status=status
    )


def _sign(level: str, role: str, *, status: str = SIGN_PENDING_SIGN, granted: bool = True) -> SignRecord:
    return SignRecord(
        archive_id=ARCHIVE_ID,
        level_code=level,
        sign_role=role,
        status=status,
        granted_at=NOW - timedelta(days=30) if granted else None,
    )


def _detect(archive: TrainingArchive, **kwargs: Any) -> Any:
    return first_stuck_case(
        archive,
        kwargs.get("levels", []),
        kwargs.get("deliveries", []),
        kwargs.get("sessions", []),
        kwargs.get("sign_records", []),
        SETTINGS,
        NOW,
    )


# ── 触达失败 ──


def test_unreachable_employee_card_after_a_day_reminds_dept_trainer() -> None:
    card = _delivery(
        "welcome", "employee", status="unreachable", created_at=NOW - timedelta(days=2)
    )
    case = _detect(_archive(), deliveries=[card])
    assert case is not None and case.situation == SITUATION_UNREACHED
    assert case.audience == AUDIENCE_DEPT_TRAINER


def test_freshly_unreachable_card_does_not_fire() -> None:
    card = _delivery(
        "welcome", "employee", status="unreachable", created_at=NOW - timedelta(hours=2)
    )
    assert _detect(_archive(), deliveries=[card]) is None


def test_unreachable_trainer_card_is_not_the_unreached_case() -> None:
    card = _delivery(
        "task", "company_trainer", status="unreachable", created_at=NOW - timedelta(days=5)
    )
    assert _detect(_archive(), deliveries=[card]) is None  # 触达失败只看员工卡


# ── 没约课 ──


def test_task_card_ignored_for_two_days_reminds_trainer() -> None:
    card = _delivery("task", "company_trainer", level_code="company", sent_at=NOW - timedelta(days=3))
    case = _detect(_archive(), levels=[_level("company", LEVEL_PENDING_SCHEDULE)], deliveries=[card])
    assert case is not None and case.situation == SITUATION_TASK_NOT_SCHEDULED
    assert case.audience == AUDIENCE_COMPANY_TRAINER
    assert wait_text(case.since, NOW, case.situation) == "已等待 3 天"


def test_fresh_task_card_does_not_fire() -> None:
    card = _delivery("task", "company_trainer", level_code="company", sent_at=NOW - timedelta(days=1))
    assert (
        _detect(_archive(), levels=[_level("company", LEVEL_PENDING_SCHEDULE)], deliveries=[card])
        is None
    )


# ── 约了课没确认 ──


def test_completed_training_not_confirmed_after_five_days() -> None:
    notice = _delivery("notice", "employee", level_code="company", sent_at=NOW - timedelta(days=10))
    row = _level(
        "company", LEVEL_TRAINING, training_start_date=date(2026, 12, 8), training_end_date=date(2026, 12, 10)
    )
    case = _detect(_archive(), levels=[row], deliveries=[notice])
    assert case is not None and case.situation == SITUATION_COMPLETE_NOT_CONFIRMED
    # 起点＝结束日（12-10）与约课时间（12-10）较晚者＝12-10，到 12-20 已 10 天
    assert wait_text(case.since, NOW, case.situation) == "已等待 10 天"


def test_overdue_training_end_date_drives_the_clock() -> None:
    notice = _delivery("notice", "employee", level_code="company", sent_at=NOW - timedelta(days=20))
    row = _level(
        "company", LEVEL_TRAINING, training_start_date=date(2026, 12, 10), training_end_date=date(2026, 12, 12)
    )
    case = _detect(_archive(), levels=[row], deliveries=[notice])
    assert case is not None  # 起点＝结束日 12-12（晚于约课 11-30），已过 8 天 ≥ 5
    assert wait_text(case.since, NOW, case.situation) == "已等待 8 天"


def test_recently_scheduled_training_does_not_fire() -> None:
    notice = _delivery("notice", "employee", level_code="company", sent_at=NOW - timedelta(days=1))
    row = _level(
        "company", LEVEL_TRAINING, training_start_date=date(2026, 12, 19), training_end_date=date(2026, 12, 20)
    )
    assert _detect(_archive(), levels=[row], deliveries=[notice]) is None


# ── 考试两档 ──


def _exam_scene(invite_sent_at: datetime) -> tuple[TrainingArchive, list[Any], list[Any], list[Any]]:
    archive = _archive()
    levels = [_level("company", LEVEL_PENDING_RESULT)]
    invite = _delivery("exam_invite", "employee", level_code="company", sent_at=invite_sent_at)
    sessions = [_session("company", "待作答")]
    return archive, levels, [invite], sessions


def test_exam_pending_over_48_hours_reminds_employee() -> None:
    archive, levels, deliveries, sessions = _exam_scene(NOW - timedelta(hours=50))
    case = _detect(archive, levels=levels, deliveries=deliveries, sessions=sessions)
    assert case is not None and case.situation == SITUATION_EXAM_NOT_TAKEN
    assert case.audience == AUDIENCE_EMPLOYEE
    assert wait_text(case.since, NOW, case.situation) == "已等待 2 天"  # 满 48 小时换成天（任务卡 09，顺手修 2）


def test_wait_text_stays_in_hours_below_48() -> None:
    assert wait_text(NOW - timedelta(hours=47), NOW, SITUATION_EXAM_NOT_TAKEN) == "已等待 47 小时"


def test_wait_text_counts_days_by_local_dates() -> None:
    """UTC 早上 8 点前送出的卡：按本地自然日算等待，不多催一天（顺手修 1）。"""
    # 12-20 04:00 本地＝12-19 20:00 UTC；到 12-21 10:00 本地＝12-21 02:00 UTC
    # 按 UTC 日期差是 2 天，按本地自然日差是 1 天
    since = datetime(2026, 12, 19, 20, 0, tzinfo=UTC)
    now = datetime(2026, 12, 21, 2, 0, tzinfo=UTC)
    assert wait_text(since, now, SITUATION_TASK_NOT_SCHEDULED) == "已等待 1 天"


def test_exam_pending_three_days_escalates_to_safety_office() -> None:
    archive, levels, deliveries, sessions = _exam_scene(NOW - timedelta(days=4))
    case = _detect(archive, levels=levels, deliveries=deliveries, sessions=sessions)
    assert case is not None and case.situation == SITUATION_NO_EXAM
    assert case.audience == AUDIENCE_SAFETY_OFFICE


def test_fresh_exam_invite_does_not_fire() -> None:
    archive, levels, deliveries, sessions = _exam_scene(NOW - timedelta(hours=10))
    assert _detect(archive, levels=levels, deliveries=deliveries, sessions=sessions) is None


def test_scored_session_stops_the_exam_situation() -> None:
    archive, levels, deliveries, sessions = _exam_scene(NOW - timedelta(days=4))
    sessions = [_session("company", "已取分")]
    assert _detect(archive, levels=levels, deliveries=deliveries, sessions=sessions) is None


# ── 没签字 ──


def test_pending_sign_over_48_hours_fires() -> None:
    sign = _sign("company", "educatee")
    card = _delivery("sign", "employee", level_code="company", sent_at=NOW - timedelta(hours=49))
    case = _detect(
        _archive(),
        levels=[_level("company", LEVEL_PENDING_SIGN)],
        deliveries=[card],
        sign_records=[sign],
    )
    assert case is not None and case.situation == SITUATION_SIGN_PENDING


def test_ungranted_sign_record_does_not_count() -> None:
    sign = _sign("company", "educatee", granted=False)
    card = _delivery("sign", "employee", level_code="company", sent_at=NOW - timedelta(days=3))
    assert (
        _detect(
            _archive(),
            levels=[_level("company", LEVEL_PENDING_SIGN)],
            deliveries=[card],
            sign_records=[sign],
        )
        is None
    )


# ── 班组级确认 ──


def test_unconfirmed_team_leader_after_two_days_reminds_officer() -> None:
    confirm = _delivery("team_confirm", "dept_trainer", sent_at=NOW - timedelta(days=3))
    case = _detect(
        _archive(),
        levels=[_level("team", LEVEL_PENDING_START)],
        deliveries=[confirm],
    )
    assert case is not None and case.situation == SITUATION_TEAM_CONFIRM
    assert case.audience == AUDIENCE_DEPT_TRAINER


def test_confirmed_team_leader_does_not_fire() -> None:
    confirm = _delivery("team_confirm", "dept_trainer", sent_at=NOW - timedelta(days=3))
    archive = _archive(team_trainer_name="张班长")
    assert (
        _detect(archive, levels=[_level("team", LEVEL_PENDING_START)], deliveries=[confirm]) is None
    )


# ── 上岗证 ──


def test_work_cert_pending_over_48_hours_reminds_manager() -> None:
    archive = _archive(overall_status="待签上岗证")
    sign = _sign("work_cert", "manager")
    card = _delivery("work_cert", "dept_manager", sent_at=NOW - timedelta(hours=49))
    case = _detect(archive, deliveries=[card], sign_records=[sign])
    assert case is not None and case.situation == SITUATION_WORK_CERT_PENDING
    assert case.audience == AUDIENCE_DEPT_MANAGER


def test_work_cert_signed_waits_for_final_review_without_a_case() -> None:
    """终审环节不单独催：上岗证已取证、等安环科终审，不产生任何情形。"""
    archive = _archive(overall_status="待签上岗证")
    sign = _sign("work_cert", "manager", status=SIGN_CAPTURED)
    card = _delivery("final", "safety_office", sent_at=NOW - timedelta(days=9))
    assert _detect(archive, deliveries=[card], sign_records=[sign]) is None


def test_work_cert_case_needs_the_pending_status() -> None:
    archive = _archive()  # 还没到待签上岗证
    sign = _sign("work_cert", "manager")
    card = _delivery("work_cert", "dept_manager", sent_at=NOW - timedelta(days=3))
    assert _detect(archive, deliveries=[card], sign_records=[sign]) is None


# ── 取分链路异常（全局情形）──


def test_score_fetch_error_after_the_threshold_fires() -> None:
    settings = SafetySettings(
        score_fetch_error_at=(NOW - timedelta(hours=2)).isoformat()
    )
    case = score_fetch_error_case(settings, NOW)
    assert case is not None and case.audience == AUDIENCE_SAFETY_OFFICE


def test_fresh_or_empty_score_fetch_error_does_not_fire() -> None:
    settings = SafetySettings(score_fetch_error_at=(NOW - timedelta(minutes=30)).isoformat())
    assert score_fetch_error_case(settings, NOW) is None
    assert score_fetch_error_case(SafetySettings(), NOW) is None


# ── 口径 ──


def test_wait_starts_from_the_first_card_not_the_resend() -> None:
    first = _delivery("task", "company_trainer", level_code="company", sent_at=NOW - timedelta(days=5))
    resend = _delivery("task", "company_trainer", level_code="company", sent_at=NOW - timedelta(days=1))
    case = _detect(
        _archive(), levels=[_level("company", LEVEL_PENDING_SCHEDULE)], deliveries=[first, resend]
    )
    assert case is not None and case.since == first.sent_at


def test_pipeline_order_unreached_first_then_levels_then_work_cert() -> None:
    """多情形并存时取管线上第一个：触达失败 > 逐级 > 上岗证。"""
    unreachable = _delivery("welcome", "employee", status="unreachable", created_at=NOW - timedelta(days=2))
    task = _delivery("task", "company_trainer", level_code="company", sent_at=NOW - timedelta(days=5))
    case = _detect(_archive(), levels=[_level("company", LEVEL_PENDING_SCHEDULE)], deliveries=[unreachable, task])
    assert case is not None and case.situation == SITUATION_UNREACHED

    work_cert_card = _delivery("work_cert", "dept_manager", sent_at=NOW - timedelta(days=3))
    work_cert_sign = _sign("work_cert", "manager")
    case = _detect(
        _archive(overall_status="待签上岗证"),
        levels=[_level("company", LEVEL_PENDING_SCHEDULE)],
        deliveries=[task, work_cert_card],
        sign_records=[work_cert_sign],
    )
    assert case is not None and case.situation == SITUATION_TASK_NOT_SCHEDULED  # 公司级在前


def test_nothing_stuck_returns_none() -> None:
    assert _detect(_archive()) is None
