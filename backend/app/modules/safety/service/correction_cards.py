"""待补正卡：提醒安环科哪份档案卡在哪、该补什么。

五种触发：
- 培训师／安全员收不到卡（无法触达，或重试耗尽）——按「档案＋卡片类型＋受众」去重；
- 员工收不到卡——按档案去重；
- 部门由默认分管安全员代行——按部门去重，同一部门只提醒一次；
- 公司级培训师未配置——按最早受影响的那份档案去重，问题还在就不再重复提醒；
- 考试补考次数用完（M3）——安环科一张＋该级培训师一张，各自按档案＋级次去重。

只往出口表排队，发送交给发送器。安环科那份的收件人取设置「待补正卡收件人」，
没配则取公司级培训师。
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import asdict, dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.safety import repository
from app.modules.safety.constants import (
    AUDIENCE_COMPANY_TRAINER,
    AUDIENCE_DEPT_TRAINER,
    AUDIENCE_EMPLOYEE,
    AUDIENCE_LABELS,
    AUDIENCE_NAME_FIELDS,
    AUDIENCE_SAFETY_OFFICE,
    AUDIENCE_TEAM_TRAINER,
    CARD_CORRECTION,
    CARD_NAMES,
    DELIVERY_UNREACHABLE,
    LEVEL_NAMES,
    PUSH_OFF_REASON,
    Issue,
    Level,
    exam_level_of_issue_field,
)
from app.modules.safety.models import CardDelivery, TrainingArchive
from app.modules.safety.service.change_log import (
    ENTITY_MODULE_SETTING,
    Operator,
    record_change,
)
from app.modules.safety.service.config import (
    KEY_CORRECTION_RECIPIENT_WARNING,
    SafetySettings,
    load_settings,
)
from app.modules.safety.service.outbox import QueuedCard, correction_key, enqueue_card
from app.modules.safety.service.person_resolution import AccountLookup
from app.modules.safety.service.progress import MANAGED_OVERALL_STATUSES
from app.modules.safety.service.transit_sync import SessionFactory

#: 级次 → 该级培训师的受众（补考用完的副本发给培训师）
_LEVEL_TRAINER_AUDIENCES: dict[str, str] = {
    Level.COMPANY.value: AUDIENCE_COMPANY_TRAINER,
    Level.DEPARTMENT.value: AUDIENCE_DEPT_TRAINER,
    Level.TEAM.value: AUDIENCE_TEAM_TRAINER,
}

logger = logging.getLogger(__name__)

#: 一轮最多排多少张待补正卡
MAX_CORRECTIONS_PER_ROUND = 200
NO_GRAY_REASON = "未配置灰度部门名单"
RECIPIENT_UNRESOLVED_REASON = "待补正卡收件人未配置，或解析不到飞书账号"

#: 卡片上最多列几个员工姓名
MAX_NAMES_ON_CARD = 5


@dataclass(slots=True)
class CorrectionStats:
    """一轮待补正卡的统计。"""

    queued: int = 0  # 这一轮新排进出口表的张数（去重后）
    skipped_reason: str = ""

    def as_dict(self) -> dict[str, object]:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class CorrectionJob:
    """一张待补正卡：挂在哪份档案上、去重键、标题与几行说明。

    audience 缺省安环科（收件人在发送时按设置解析）；补考用完的培训师副本用该级
    培训师的受众，发送时按档案上的账号解析。
    """

    archive_id: uuid.UUID
    dedupe_key: str
    title: str
    lines: tuple[str, ...]
    audience: str = AUDIENCE_SAFETY_OFFICE
    fixed_recipient: str | None = None


def _names(archives: list[TrainingArchive]) -> str:
    """卡片上的一串员工姓名：最多列几个，多出来的用「等 N 人」。"""
    shown = "、".join(archive.name for archive in archives[:MAX_NAMES_ON_CARD])
    return (
        shown
        if len(archives) <= MAX_NAMES_ON_CARD
        else f"{shown} 等 {len(archives)} 人"
    )


def _why(delivery: CardDelivery) -> str:
    """这张卡为什么没发出去：没有账号，还是重试耗尽。"""
    if delivery.status == DELIVERY_UNREACHABLE:
        return "没有可用的飞书账号"
    return f"多次发送失败（{delivery.error or '原因不明'}）"


async def office_recipient(
    db: AsyncSession, settings: SafetySettings, *, session_factory: SessionFactory | None
) -> str | None:
    """安环科的收件人（待补正卡与跟进提醒用）：设置里的收件人姓名，退而取公司级培训师。"""
    return await _recipient(db, settings, session_factory=session_factory)


async def _recipient(
    db: AsyncSession, settings: SafetySettings, *, session_factory: SessionFactory | None
) -> str | None:
    """待补正卡发给谁：收件人工号优先（同名不干扰）；只有姓名且 HR 有同名在职
    时不再猜（第 8 项拍板）——跳过并在设置里留只读提示；没配收件人退公司级
    培训师（同名同规则）。都解析不到返回 None，该轮提醒照既有语义跳过。"""
    lookup = AccountLookup(db)
    resolved: str | None = None
    warning: str | None = None
    employee_no = settings.correction_recipient_employee_no
    if employee_no:
        resolved = await lookup.by_employee_number(employee_no)
        if resolved is None:
            warning = (
                f"收件人工号「{employee_no}」在在岗员工里找不到（或没有飞书账号），"
                "请核对设置"
            )
    if resolved is None:
        await lookup.preload()  # 同名判断要先把在岗名单读进来
        for name in (settings.correction_recipient_name, settings.company_trainer_name):
            if not name:
                continue
            namesakes = lookup.namesakes_of(name)
            if len(namesakes) > 1:
                warning = (
                    f"收件人姓名「{name}」在 HR 有 {len(namesakes)} 位同名在职员工，"
                    "不再猜测；请改配收件人工号"
                )
                continue
            recipient = await lookup.by_name(name, fallback_department=None)
            if recipient:
                resolved = recipient
                break
    await _sync_recipient_warning(settings, warning, session_factory=session_factory)
    return resolved


async def _sync_recipient_warning(
    settings: SafetySettings, warning: str | None, *, session_factory: SessionFactory | None
) -> None:
    """收件人解析的只读提示：自己开短会话写入并提交（整改 #4）。

    调用方的会话大多只读不提交（待补正卡轮、催办轮、终审发放都是），写在里面
    永远存不下来——提示被跳过却没人知道为什么，该清除时也清不掉。所以这里用
    传入的会话工厂自开一个短会话，设置值和留痕在同一个事务里落库。只在有变化
    时写（正常时清掉），逐键留痕；工厂缺席（本地直跑的旧路径）就放弃写入。
    """
    current = settings.correction_recipient_warning or ""
    wanted = warning or ""
    if current == wanted:
        return
    if session_factory is None:
        logger.warning("safety 收件人提示没有可用的会话工厂，写不进设置")
        return
    async with session_factory() as own:
        await repository.upsert_raw_settings(
            own, {KEY_CORRECTION_RECIPIENT_WARNING: wanted}
        )
        await record_change(
            own,
            archive_id=None,
            entity=ENTITY_MODULE_SETTING,
            entity_id=KEY_CORRECTION_RECIPIENT_WARNING,
            field_name=KEY_CORRECTION_RECIPIENT_WARNING,
            old_value=current or None,
            new_value=wanted or None,
            operator=Operator.system(),
            reason="收件人解析异常提示",
        )
        await own.commit()


async def _delegated_jobs(
    db: AsyncSession, settings: SafetySettings, limit: int
) -> list[CorrectionJob]:
    """部门由默认分管安全员代行：按部门归并，同一部门只提醒一次。"""
    archives = await repository.list_archives_with_issues(
        db,
        departments=settings.gray_departments,
        codes=[Issue.DEPT_OFFICER_DELEGATED.value],
        statuses=MANAGED_OVERALL_STATUSES,
        limit=limit,
    )
    by_department: dict[str, list[TrainingArchive]] = {}
    for archive in archives:
        by_department.setdefault(archive.department, []).append(archive)
    jobs: list[CorrectionJob] = []
    for department, group in by_department.items():
        delegate = (
            settings.default_dept_officer_name
            or group[0].department_trainer_name
            or "默认分管安全员"
        )
        jobs.append(
            CorrectionJob(
                archive_id=group[0].id,
                dedupe_key=correction_key(f"dept:{department}"),
                title=f"请补配分管安全员：{department}",
                lines=(
                    f"「{department}」没有配置分管安全员，部门级培训目前由{delegate}代行。",
                    f"涉及的员工：{_names(group)}。",
                    "在「部门安全员配置」里补上后，还没开始的部门级培训会自动换成配置的人。",
                ),
            )
        )
    return jobs


async def _unset_company_trainer_jobs(
    db: AsyncSession, settings: SafetySettings, limit: int
) -> list[CorrectionJob]:
    """公司级培训师未配置：一张卡说清有多少份档案在等，按最早受影响的那份档案去重。"""
    archives = await repository.list_archives_with_issues(
        db,
        departments=settings.gray_departments,
        codes=[Issue.COMPANY_TRAINER_UNSET.value],
        statuses=MANAGED_OVERALL_STATUSES,
        limit=limit,
    )
    if not archives:
        return []
    return [
        CorrectionJob(
            archive_id=archives[0].id,
            dedupe_key=correction_key(f"company-trainer:{archives[0].id}"),
            title="未配置公司级培训师",
            lines=(
                f"这些员工的档案在等公司级培训，任务卡发不出去：{_names(archives)}。",
                "在模块设置里填上「公司级培训师姓名」后，任务卡还没发出的档案会自动补上。",
            ),
        )
    ]


async def _unreached_jobs(
    db: AsyncSession, settings: SafetySettings, limit: int
) -> list[CorrectionJob]:
    """收不到卡的档案：培训师一侧按「档案＋卡片类型＋受众」一张，员工按档案一张。"""
    rows = await repository.list_unreached_cards(
        db,
        departments=settings.gray_departments,
        statuses=MANAGED_OVERALL_STATUSES,
        limit=limit,
    )
    jobs: list[CorrectionJob] = []
    for delivery, archive in rows:
        card_name = CARD_NAMES.get(delivery.card_type, delivery.card_type)
        if delivery.audience == AUDIENCE_EMPLOYEE:
            jobs.append(
                CorrectionJob(
                    archive_id=archive.id,
                    dedupe_key=correction_key(f"{archive.id}:employee"),
                    title=f"员工收不到卡：{archive.name}",
                    lines=(
                        f"{archive.name}（{archive.archive_no}，{archive.department}）{_why(delivery)}，"
                        f"{card_name}发不出去。",
                        "给员工补上飞书账号后，卡会自动补发。",
                    ),
                )
            )
            continue
        label = AUDIENCE_LABELS[delivery.audience]
        if delivery.audience == AUDIENCE_SAFETY_OFFICE:
            # 待补正卡自己发不出去（收件人没配或解析不到）：兜底提醒，不再按角色姓名拼
            jobs.append(
                CorrectionJob(
                    archive_id=archive.id,
                    dedupe_key=correction_key(
                        f"{archive.id}:{delivery.card_type}:{delivery.audience}"
                    ),
                    title=f"安环科收不到卡：{archive.name}",
                    lines=(
                        f"{archive.name}（{archive.archive_no}）的{card_name}（给安环科的）{_why(delivery)}。",
                        "检查模块设置里的「待补正卡收件人」，或确认收件人的飞书账号可用。",
                    ),
                )
            )
            continue
        trainer = getattr(archive, AUDIENCE_NAME_FIELDS[delivery.audience]) or "（还没定人）"
        jobs.append(
            CorrectionJob(
                archive_id=archive.id,
                dedupe_key=correction_key(
                    f"{archive.id}:{delivery.card_type}:{delivery.audience}"
                ),
                title=f"培训师收不到卡：{archive.name}",
                lines=(
                    f"{label} {trainer} {_why(delivery)}，{card_name}发不出去。",
                    f"档案：{archive.name}（{archive.archive_no}），{archive.department}。",
                    "处理之后卡会自动补发。",
                ),
            )
        )
    return jobs


async def _exam_exhausted_jobs(
    db: AsyncSession, settings: SafetySettings, limit: int
) -> list[CorrectionJob]:
    """考试补考次数用完：安环科一张（转线下重新培训＋重置指引），该级培训师一张。"""
    archives = await repository.list_archives_with_issues(
        db,
        departments=settings.gray_departments,
        codes=[Issue.EXAM_RETAKE_EXHAUSTED.value],
        statuses=MANAGED_OVERALL_STATUSES,
        limit=limit,
    )
    jobs: list[CorrectionJob] = []
    for archive in archives:
        level_code = next(
            (
                exam_level_of_issue_field(issue.get("field"))
                for issue in archive.issues or []
                if issue.get("code") == Issue.EXAM_RETAKE_EXHAUSTED.value
            ),
            "",
        )
        level_name = (
            LEVEL_NAMES[Level(level_code)] if level_code in _LEVEL_TRAINER_AUDIENCES else "考试"
        )
        jobs.append(
            CorrectionJob(
                archive_id=archive.id,
                dedupe_key=correction_key(f"{archive.id}:exam-exhausted"),
                title=f"考试补考用完：{archive.name}",
                lines=(
                    f"{archive.name}（{archive.archive_no}，{archive.department}）的{level_name}考试补考次数已用完，仍不合格。",
                    "请安排线下重新培训；完成后在「档案更正」里重置补考，系统会重新发考试邀请。",
                ),
            )
        )
        if level_code in _LEVEL_TRAINER_AUDIENCES:
            label = AUDIENCE_LABELS[_LEVEL_TRAINER_AUDIENCES[level_code]]
            trainer = getattr(
                archive, AUDIENCE_NAME_FIELDS[_LEVEL_TRAINER_AUDIENCES[level_code]]
            ) or "（还没定人）"
            jobs.append(
                CorrectionJob(
                    archive_id=archive.id,
                    dedupe_key=correction_key(
                        f"{archive.id}:exam-exhausted-trainer:{level_code}"
                    ),
                    title=f"请安排线下重新培训：{archive.name}",
                    lines=(
                        f"{label} {trainer}：员工 {archive.name} 的{level_name}考试补考次数已用完，仍不合格。",
                        "请安排线下重新培训；完成后由安环科在后台重置补考，员工会收到新的考试邀请。",
                    ),
                    audience=_LEVEL_TRAINER_AUDIENCES[level_code],
                )
            )
    return jobs


async def queue_correction_cards(
    session_factory: SessionFactory, *, limit: int = MAX_CORRECTIONS_PER_ROUND
) -> CorrectionStats:
    """把该提醒的待补正卡排进出口表（去重后的新卡）。推送开关关着、没配灰度部门、
    或收件人解析不到时整轮跳过。"""
    async with session_factory() as db:
        settings = await load_settings(db)
        if not settings.gray_departments:
            return CorrectionStats(skipped_reason=NO_GRAY_REASON)
        if not settings.push_enabled:
            return CorrectionStats(skipped_reason=PUSH_OFF_REASON)
        recipient = await _recipient(db, settings, session_factory=session_factory)
        if not recipient:
            return CorrectionStats(skipped_reason=RECIPIENT_UNRESOLVED_REASON)
        delegated = await _delegated_jobs(db, settings, limit)
        unset_company_trainer = await _unset_company_trainer_jobs(db, settings, limit)
        unreached = await _unreached_jobs(db, settings, limit)
        exam_exhausted = await _exam_exhausted_jobs(db, settings, limit)
        sign_issues = await _sign_issue_jobs(db, settings, limit)
        jobs = [*delegated, *unset_company_trainer, *unreached, *exam_exhausted, *sign_issues]

    stats = CorrectionStats()
    if not jobs:
        return stats
    async with session_factory() as db:
        for job in jobs:
            card = await _enqueue(db, job, job.fixed_recipient or recipient)
            stats.queued += card.created
        await db.commit()
    return stats


async def _enqueue(db: AsyncSession, job: CorrectionJob, recipient: str) -> QueuedCard:
    payload: dict[str, object] = {"title": job.title, "lines": list(job.lines)}
    if job.audience == AUDIENCE_SAFETY_OFFICE:
        payload["recipient"] = recipient  # 安环科那份收件人定死在入队时；培训师那份发送时解析
    return await enqueue_card(
        db,
        archive_id=job.archive_id,
        card_type=CARD_CORRECTION,
        audience=job.audience,
        dedupe_key=job.dedupe_key,
        payload=payload,
    )


# ── 签字相关的待补正触发（M4，08 卡）──

#: 签字异常的待补正指引（异常码 → 给安环科的处理说明）
_SIGN_ISSUE_GUIDES: dict[str, str] = {
    Issue.SIGN_ROW_NOT_BUILT.value: "检查中转表签字表的配置；处理完系统会自动重试建行。",
    Issue.SIGN_TYPED_REJECTED.value: "当事人反复用输入签字：请线下提醒本人手写重签，重签后系统自动取证。",
    Issue.SIGN_MISMATCHED.value: "应签人本人重签可自动恢复；或在更正接口重置这个签字点。",
    Issue.SIGN_IMAGE_UNREADABLE.value: "签名图无法读取：请让当事人在签字表重新手写签名，重签后系统自动取证并摘掉异常。",
}


async def _sign_issue_jobs(
    db: AsyncSession, settings: SafetySettings, limit: int
) -> list[CorrectionJob]:
    """签字相关的异常：建行用尽、输入签字退回到上限、修改人不一致。

    异常标记挂在档案上（field 指到具体签字点）：一个签字点一张卡，处理完异常
    被摘掉，再出现时是新的键、会再提醒。
    """
    archives = await repository.list_archives_with_issues(
        db,
        departments=settings.gray_departments,
        codes=list(_SIGN_ISSUE_GUIDES),
        statuses=MANAGED_OVERALL_STATUSES,
        limit=limit,
    )
    jobs: list[CorrectionJob] = []
    for archive in archives:
        for issue in archive.issues or []:
            guide = _SIGN_ISSUE_GUIDES.get(str(issue.get("code")))
            if guide is None:
                continue
            point = str(issue.get("field") or "整体")
            jobs.append(
                CorrectionJob(
                    archive_id=archive.id,
                    dedupe_key=correction_key(f"{archive.id}:{issue.get('code')}:{point}"),
                    title=f"签字异常待处理：{archive.name}",
                    lines=(
                        f"{archive.name}（{archive.archive_no}，{archive.department}）的签字点"
                        f"「{point}」异常：{issue.get('message')}",
                        guide,
                    ),
                )
            )
    return jobs
