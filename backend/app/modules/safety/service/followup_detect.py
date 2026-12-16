"""停滞判定（M5，08 卡）：纯函数，判断一份档案「第一个卡住的环节」。

输入档案、三级进度、相关卡片投递、考试场次、签字记录、设置与当前时间，输出
第一个到阈值的情形（情形码、卡在谁手里、从何时算起、已等多久），没有则返回
None。口径与 todo_hint 一致；等待时长一律从「该环节第一张卡送出的时间」算起
（重发有多份时取第一份，重发不刷新起点）；不设截止日；终审环节不单独催（不产
生情形）。不碰数据库。

取分链路异常是全局情形（不挂具体档案），单独用 ``score_fetch_error_case`` 判。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime

from app.core.time import APP_TZ
from app.modules.safety.constants import (
    AUDIENCE_COMPANY_TRAINER,
    AUDIENCE_DEPT_MANAGER,
    AUDIENCE_DEPT_TRAINER,
    AUDIENCE_EMPLOYEE,
    AUDIENCE_SAFETY_OFFICE,
    AUDIENCE_TEAM_TRAINER,
    CARD_EXAM_INVITE,
    CARD_NOTICE,
    CARD_SIGN,
    CARD_TASK,
    CARD_TEAM_CONFIRM,
    CARD_WORK_CERT,
    DELIVERY_SENT,
    EMPLOYEE_CARD_TYPES,
    EXAM_PENDING_ANSWER,
    LEVEL_NAMES,
    LEVEL_PENDING_CONFIRM,
    LEVEL_PENDING_RESULT,
    LEVEL_PENDING_SCHEDULE,
    LEVEL_PENDING_SIGN,
    LEVEL_PENDING_START,
    LEVEL_TRAINING,
    SIGN_LEVEL_WORK_CERT,
    SIGN_PENDING_SIGN,
    SIGN_ROLE_MANAGER,
    STATUS_PENDING_WORK_CERT,
    UNREACHED_DELIVERY_STATUSES,
    Level,
)
from app.modules.safety.models import (
    CardDelivery,
    ExamSession,
    SignRecord,
    TrainingArchive,
    TrainingLevelProgress,
)
from app.modules.safety.service.config import SafetySettings

#: 情形码（留痕表 situation 列与去重键用）
SITUATION_UNREACHED = "unreached"
SITUATION_TEAM_CONFIRM = "team_confirm"
SITUATION_TASK_NOT_SCHEDULED = "task_not_scheduled"
SITUATION_COMPLETE_NOT_CONFIRMED = "complete_not_confirmed"
SITUATION_LEARN_REQUIRED_PENDING = "learn_required_pending"
SITUATION_EXAM_NOT_TAKEN = "exam_not_taken"
SITUATION_NO_EXAM = "no_exam"
SITUATION_SCORE_FETCH_ERROR = "score_fetch_error"
SITUATION_SIGN_PENDING = "sign_pending"
SITUATION_WORK_CERT_PENDING = "work_cert_pending"

#: 小时制阈值的情形（等待文案用「小时」；其余用「天」）
HOUR_SITUATIONS: frozenset[str] = frozenset(
    {SITUATION_EXAM_NOT_TAKEN, SITUATION_SIGN_PENDING, SITUATION_WORK_CERT_PENDING}
)

#: 催办动作文案里最多列几门课
MAX_TITLES_IN_ACTION = 3


@dataclass(frozen=True, slots=True)
class FollowupCase:
    """一个到阈值的卡住环节。"""

    situation: str
    #: 该级级次（无级次或全局的情形为 None）
    level_code: str | None
    #: 等待从这一刻算起（该环节第一张卡送出的时间）
    since: datetime
    #: 卡在谁手里（人话，进留痕）
    who: str
    #: 催谁的受众（重发卡按受众解析收件人）
    audience: str
    #: 留痕里的动作摘要
    action: str


@dataclass(frozen=True, slots=True)
class PendingLearnTask:
    """一门没学完的必修线上课（L3-06 催办用；外面查好传进来，保持本模块纯函数）。"""

    course_title: str
    created_at: datetime


def _local_date(at: datetime) -> date:
    """按本地自然日取日期：库里读出来是 UTC，不转时区的话 0 点–8 点送出的卡
    会早一天催（顺手修 1）。"""
    return at.astimezone(APP_TZ).date()


def wait_text(since: datetime, now: datetime, situation: str) -> str:
    """「已等待 N 天/小时」：天数按本地自然日、小时按自然小时。

    小时制情形满 48 小时后换算成天显示（任务卡 09 的要求，顺手修 2）。
    """
    if situation in HOUR_SITUATIONS:
        hours = max(0, int((now - since).total_seconds() // 3600))
        if hours >= 48:
            return f"已等待 {max(1, hours // 24)} 天"
        return f"已等待 {hours} 小时"
    days = max(0, (_local_date(now) - _local_date(since)).days)
    return f"已等待 {days} 天"


def _sent_at_of(
    deliveries: list[CardDelivery], *, card_type: str, level_code: str | None = None
) -> datetime | None:
    """某类卡最早一次送出的时间（重发有多份时取第一份——重发不刷新起点）。"""
    times = [
        card.sent_at
        for card in deliveries
        if card.card_type == card_type
        and card.status == DELIVERY_SENT
        and card.sent_at is not None
        and (level_code is None or card.level_code == level_code)
    ]
    return min(times) if times else None


def _queued_at_of_unreachable_employee_card(deliveries: list[CardDelivery]) -> datetime | None:
    """首张触达失败的员工卡的入队时间（没送出去过，从入队算起）。"""
    times = [
        card.created_at
        for card in deliveries
        if card.audience == AUDIENCE_EMPLOYEE
        and card.card_type in EMPLOYEE_CARD_TYPES
        and card.status in UNREACHED_DELIVERY_STATUSES
        and card.created_at is not None
    ]
    return min(times) if times else None


def _row_of(
    levels: list[TrainingLevelProgress], level_code: str
) -> TrainingLevelProgress | None:
    return next((row for row in levels if row.level_code == level_code), None)


def _days_since(since: datetime, now: datetime) -> int:
    return max(0, (_local_date(now) - _local_date(since)).days)


def _hours_since(since: datetime, now: datetime) -> int:
    return max(0, int((now - since).total_seconds() // 3600))


def _trainer_audience(level: Level) -> str:
    return {
        Level.COMPANY: AUDIENCE_COMPANY_TRAINER,
        Level.DEPARTMENT: AUDIENCE_DEPT_TRAINER,
        Level.TEAM: AUDIENCE_TEAM_TRAINER,
    }[level]


def first_stuck_case(
    archive: TrainingArchive,
    levels: list[TrainingLevelProgress],
    deliveries: list[CardDelivery],
    sessions: list[ExamSession],
    sign_records: list[SignRecord],
    settings: SafetySettings,
    now: datetime,
    *,
    learn_pending: Mapping[str, Sequence[PendingLearnTask]] | None = None,
) -> FollowupCase | None:
    """第一个到阈值的卡住环节；没有则 None。按管线顺序取第一个。

    learn_pending 是各级未完成的必修线上任务（L3-06；外面查好传入，缺省 None
    时老调用点与用例行为不变）。推卷门槛开着时它排在「等培训师确认完成」之前
    （它挡住了那一步），关着时排在之后。
    """
    # 触达失败：整份档案最先要解决的事（优先并短路）
    since = _queued_at_of_unreachable_employee_card(deliveries)
    if since is not None and _days_since(since, now) >= settings.followup_unreached_days:
        return FollowupCase(
            situation=SITUATION_UNREACHED,
            level_code=None,
            since=since,
            who="员工（收不到卡）",
            audience=AUDIENCE_DEPT_TRAINER,
            action="通知卡：请线下通知员工报到，并联系安环科补飞书账号",
        )

    for level in Level:
        if level is Level.TEAM:
            confirm = _team_confirm_case(archive, levels, deliveries, settings, now)
            if confirm is not None:
                return confirm
        case = _level_case(
            archive,
            levels,
            deliveries,
            sessions,
            sign_records,
            settings,
            now,
            level,
            learn_pending=learn_pending or {},
        )
        if case is not None:
            return case

    return _work_cert_case(archive, sign_records, deliveries, settings, now)


def _learn_case(
    pending: Sequence[PendingLearnTask],
    settings: SafetySettings,
    now: datetime,
    level: Level,
) -> FollowupCase | None:
    """线上必修课 N 天没学完（L3-06）：级次在培训中、任务发出满 followup_learn_days。"""
    if not pending:
        return None
    since = min(task.created_at for task in pending)
    if _days_since(since, now) < settings.followup_learn_days:
        return None
    titles = "、".join(task.course_title for task in pending[:MAX_TITLES_IN_ACTION])
    rest = len(pending) - min(len(pending), MAX_TITLES_IN_ACTION)
    if rest > 0:
        titles += f" 等 {rest} 门"
    return FollowupCase(
        situation=SITUATION_LEARN_REQUIRED_PENDING,
        level_code=level.value,
        since=since,
        who="员工（线上必修课没学完）",
        audience=AUDIENCE_EMPLOYEE,
        action=f"通知卡：请学完线上必修课（{titles}）",
    )


def _level_case(
    archive: TrainingArchive,  # noqa: ARG001  (与其它情形同构，留出扩展位)
    levels: list[TrainingLevelProgress],
    deliveries: list[CardDelivery],
    sessions: list[ExamSession],
    sign_records: list[SignRecord],
    settings: SafetySettings,
    now: datetime,
    level: Level,
    learn_pending: Mapping[str, Sequence[PendingLearnTask]] | None = None,
) -> FollowupCase | None:
    """一级里的四拍：约课 → 培训完成 → 考试 → 签字（考试含员工与安环科两档）。"""
    row = _row_of(levels, level.value)
    if row is None:
        return None
    trainer = f"{LEVEL_NAMES[level]}培训师"

    # 没确认培训时间（M6）：确定培训时间卡已送出，级次还停在「待确认时间」且没人确认过
    if (
        row.level_status in (LEVEL_PENDING_CONFIRM, LEVEL_PENDING_SCHEDULE)
        and row.trainer_confirmed_at is None
    ):
        since = _sent_at_of(deliveries, card_type=CARD_TASK, level_code=level.value)
        if since is not None and _days_since(since, now) >= settings.followup_task_days:
            return FollowupCase(
                situation=SITUATION_TASK_NOT_SCHEDULED,
                level_code=level.value,
                since=since,
                who=trainer,
                audience=_trainer_audience(level),
                action="重发确定培训时间卡（催确定培训时间）",
            )

    # 线上必修课没学完（L3-06）：门槛开着时它挡住了「培训完成」，排在催完成之前
    pending = (learn_pending or {}).get(level.value) or []
    if row.level_status == LEVEL_TRAINING and settings.learn_gate_required:
        case = _learn_case(pending, settings, now, level)
        if case is not None:
            return case

    # 确认的培训日已全部过去还没点完成（M6）：级次停在「培训中」，
    # 从最后选中日与卡片送达时间较晚者算起
    if row.level_status == LEVEL_TRAINING:
        scheduled_at = _sent_at_of(
            deliveries, card_type=CARD_NOTICE, level_code=level.value
        ) or _sent_at_of(deliveries, card_type=CARD_TASK, level_code=level.value)
        last_day = _last_scheduled_day(row)
        if last_day is not None and scheduled_at is not None:
            end = datetime.combine(last_day, datetime.min.time(), tzinfo=now.tzinfo)
            since = max(end, scheduled_at)
            if _days_since(since, now) >= settings.followup_complete_days:
                return FollowupCase(
                    situation=SITUATION_COMPLETE_NOT_CONFIRMED,
                    level_code=level.value,
                    since=since,
                    who=trainer,
                    audience=_trainer_audience(level),
                    action="重发确定培训时间卡（催确认培训完成）",
                )

    # 门槛关着时：线上必修课照旧催，但排在「催确认完成」之后（它不挡流程）
    if row.level_status == LEVEL_TRAINING and not settings.learn_gate_required:
        case = _learn_case(pending, settings, now, level)
        if case is not None:
            return case

    # 考试：邀请送出还没取到成绩——48 小时内催员工，过了没考天数转安环科线下催考
    if row.level_status == LEVEL_PENDING_RESULT:
        since = _sent_at_of(deliveries, card_type=CARD_EXAM_INVITE, level_code=level.value)
        still_pending = any(
            s.level_code == level.value and s.status == EXAM_PENDING_ANSWER for s in sessions
        )
        if since is not None and still_pending:
            if _days_since(since, now) >= settings.followup_no_exam_days:
                return FollowupCase(
                    situation=SITUATION_NO_EXAM,
                    level_code=level.value,
                    since=since,
                    who="安环科（员工一直没考）",
                    audience=AUDIENCE_SAFETY_OFFICE,
                    action="通知卡：请线下催考",
                )
            if _hours_since(since, now) >= settings.followup_exam_hours:
                return FollowupCase(
                    situation=SITUATION_EXAM_NOT_TAKEN,
                    level_code=level.value,
                    since=since,
                    who="员工（还没考试）",
                    audience=AUDIENCE_EMPLOYEE,
                    action="重发考试邀请卡（同一个 token）",
                )

    # 没签字：级次停在待签字、签字卡已送出、还有点没取证（重发按各点受众逐点排）
    if row.level_status == LEVEL_PENDING_SIGN:
        since = _pending_sign_since(sign_records, deliveries, level.value)
        if since is not None and _hours_since(since, now) >= settings.followup_sign_hours:
            return FollowupCase(
                situation=SITUATION_SIGN_PENDING,
                level_code=level.value,
                since=since,
                who="该签字人（员工或培训师）",
                audience=AUDIENCE_EMPLOYEE,
                action="重发签字卡",
            )
    return None


def _last_scheduled_day(row: TrainingLevelProgress) -> date | None:
    """选中的培训日里最晚的一天（M6 口径）；没预选的存量行回退培训结束日期。"""
    days: list[date] = []
    for raw in row.scheduled_dates or []:
        try:
            days.append(date.fromisoformat(str(raw)))
        except ValueError:
            continue
    if days:
        return max(days)
    return row.training_end_date


def _pending_sign_since(
    sign_records: list[SignRecord], deliveries: list[CardDelivery], level_code: str
) -> datetime | None:
    """该级还有签字点没签时，第一张签字卡送出的时间。"""
    pending = [
        record
        for record in sign_records
        if record.level_code == level_code
        and record.status == SIGN_PENDING_SIGN
        and record.granted_at is not None
    ]
    if not pending:
        return None
    return _sent_at_of(deliveries, card_type=CARD_SIGN, level_code=level_code)


def _team_confirm_case(
    archive: TrainingArchive,
    levels: list[TrainingLevelProgress],
    deliveries: list[CardDelivery],
    settings: SafetySettings,
    now: datetime,
) -> FollowupCase | None:
    """班组级负责人确认卡送出还没确认：催分管安全员（确认前班组级开不了工）。

    M6：班组级的级次状态建档即「待确认时间」，这里按「负责人还没定」判断。
    """
    row = _row_of(levels, Level.TEAM.value)
    if row is None or row.level_status not in (LEVEL_PENDING_START, LEVEL_PENDING_CONFIRM):
        return None
    if archive.team_trainer_name:
        return None  # 已确认
    since = _sent_at_of(deliveries, card_type=CARD_TEAM_CONFIRM)
    if since is None or _days_since(since, now) < settings.followup_team_confirm_days:
        return None
    return FollowupCase(
        situation=SITUATION_TEAM_CONFIRM,
        level_code=None,
        since=since,
        who="分管安全员（没确认班组级负责人）",
        audience=AUDIENCE_DEPT_TRAINER,
        action="重发确认卡",
    )


def _work_cert_case(
    archive: TrainingArchive,
    sign_records: list[SignRecord],
    deliveries: list[CardDelivery],
    settings: SafetySettings,
    now: datetime,
) -> FollowupCase | None:
    """上岗证卡送出还没签：催部门经理。"""
    if archive.overall_status != STATUS_PENDING_WORK_CERT:
        return None
    pending = [
        record
        for record in sign_records
        if record.level_code == SIGN_LEVEL_WORK_CERT
        and record.sign_role == SIGN_ROLE_MANAGER
        and record.status == SIGN_PENDING_SIGN
        and record.granted_at is not None
    ]
    if not pending:
        return None
    since = _sent_at_of(deliveries, card_type=CARD_WORK_CERT)
    if since is None or _hours_since(since, now) < settings.followup_work_cert_hours:
        return None
    return FollowupCase(
        situation=SITUATION_WORK_CERT_PENDING,
        level_code=None,
        since=since,
        who="部门经理（没签上岗证）",
        audience=AUDIENCE_DEPT_MANAGER,
        action="重发上岗证卡",
    )


def score_fetch_error_case(settings: SafetySettings, now: datetime) -> FollowupCase | None:
    """取分链路异常（全局情形，不挂档案）：出错超过阈值提醒安环科检查链路。"""
    raw = settings.score_fetch_error_at
    if not raw:
        return None
    try:
        since = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if _hours_since(since, now) < settings.followup_score_error_hours:
        return None
    return FollowupCase(
        situation=SITUATION_SCORE_FETCH_ERROR,
        level_code=None,
        since=since,
        who="安环科（取分链路出错）",
        audience=AUDIENCE_SAFETY_OFFICE,
        action="通知卡：请检查问卷星 ApiKey 和网络",
    )
