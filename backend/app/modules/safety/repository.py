"""安全模块的数据读写。

只负责 safety schema 下的查询与持久化，不决定「是否允许」「应该怎样」等业务语义；
事务提交由调用方（service）负责。写操作后需要回读时统一用 select 重新查询。
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Collection, Iterable, Mapping, Sequence
from datetime import datetime, timedelta
from typing import Any, cast

from sqlalchemy import (
    ColumnElement,
    CursorResult,
    and_,
    exists,
    func,
    or_,
    select,
    update,
)
from sqlalchemy import cast as sql_cast
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.time import now
from app.modules.hr.public_api import normalize_department
from app.modules.safety.constants import (
    CARD_FINAL,
    DELIVERY_PENDING,
    DELIVERY_SENDING,
    DELIVERY_UNREACHABLE,
    EMPLOYEE_CARD_TYPES,
    EVENT_FAILED,
    EVENT_PROCESSING,
    EVENT_RECEIVED,
    EXAM_PENDING_ANSWER,
    EXAM_RESULT_FAIL,
    EXAM_SCORED,
    SIGN_CAPTURED,
    SIGN_LEVEL_WORK_CERT,
    SIGN_MISMATCHED,
    SIGN_PENDING_SIGN,
    SIGN_ROW_PENDING,
    SIGN_VOIDED,
    STATUS_ARCHIVED,
    STATUS_PENDING_WORK_CERT,
    UNREACHED_DELIVERY_STATUSES,
)
from app.modules.safety.models import (
    ArchiveChangeLog,
    CardDelivery,
    CardEventLog,
    DeptSafetyOfficer,
    ExamSession,
    FollowupLog,
    ModuleSetting,
    SignatureReturn,
    SignRecord,
    TrainingArchive,
    TrainingContentItem,
    TrainingLevelProgress,
)
from app.modules.safety.service.identity import IdentityRow
from app.platform.identity.models import User
from app.shared.sql import escape_like

logger = logging.getLogger(__name__)

# ── 模块设置 ──


async def load_raw_settings(db: AsyncSession) -> dict[str, str]:
    """读取全部未删除的设置键值。"""
    stmt = select(ModuleSetting).where(ModuleSetting.is_deleted.is_(False))
    rows = (await db.execute(stmt)).scalars().all()
    return {row.key: row.value or "" for row in rows}


async def upsert_raw_settings(
    db: AsyncSession, values: dict[str, str], *, description: str | None = None
) -> None:
    """写入设置键值：存在即更新（含复活被软删的行），不存在则新增。不提交事务。"""
    if not values:
        return
    keys: Sequence[str] = list(values)
    stmt = select(ModuleSetting).where(ModuleSetting.key.in_(keys))
    existing = {row.key: row for row in (await db.execute(stmt)).scalars().all()}
    for key, value in values.items():
        row = existing.get(key)
        if row is not None:
            row.value = value
            row.is_deleted = False
            if description is not None:
                row.description = description
        else:
            db.add(ModuleSetting(key=key, value=value, description=description))
    await db.flush()


# ── 身份账号（identity.users，只读）──


async def load_identity_rows(db: AsyncSession) -> list[IdentityRow]:
    """取全部带飞书 user_id 的未删除身份账号（建档时解析身份用）。"""
    stmt = select(
        User.feishu_user_id, User.name, User.employee_no, User.department
    ).where(
        User.is_deleted.is_(False),
        User.feishu_user_id.isnot(None),
        User.feishu_user_id != "",
    )
    rows = (await db.execute(stmt)).all()
    return [
        IdentityRow(
            feishu_user_id=feishu_user_id or "",
            name=name or "",
            employee_number=employee_no,
            department=department,
        )
        for feishu_user_id, name, employee_no, department in rows
    ]


# ── 部门安全员配置 ──


async def load_dept_officer_map(db: AsyncSession) -> dict[str, DeptSafetyOfficer]:
    """取全部部门安全员配置，按归一后的部门名索引。"""
    stmt = select(DeptSafetyOfficer).where(DeptSafetyOfficer.is_deleted.is_(False))
    rows = (await db.execute(stmt)).scalars().all()
    return {row.department_name: row for row in rows}


async def get_dept_officer(
    db: AsyncSession, department_name: str
) -> DeptSafetyOfficer | None:
    """按归一后的部门名取一条配置（含软删行，便于复活）。"""
    stmt = select(DeptSafetyOfficer).where(
        DeptSafetyOfficer.department_name == normalize_department(department_name)
    )
    return (await db.execute(stmt)).scalar_one_or_none()


# ── 培训内容清单 ──


async def load_all_content_items(db: AsyncSession) -> list[TrainingContentItem]:
    """取全部未删除的清单条目。"""
    stmt = (
        select(TrainingContentItem)
        .where(TrainingContentItem.is_deleted.is_(False))
        .order_by(
            TrainingContentItem.level_code,
            TrainingContentItem.version,
            TrainingContentItem.item_no,
        )
    )
    return list((await db.execute(stmt)).scalars().all())


# ── 档案与级次进度 ──


async def existing_employee_numbers(
    db: AsyncSession, employee_numbers: Iterable[str]
) -> set[str]:
    """这些工号里已经有未删除档案的。"""
    numbers = list(employee_numbers)
    if not numbers:
        return set()
    stmt = select(TrainingArchive.employee_number).where(
        TrainingArchive.employee_number.in_(numbers),
        TrainingArchive.is_deleted.is_(False),
    )
    return set((await db.execute(stmt)).scalars().all())


async def list_level_progress(
    db: AsyncSession, archive_id: uuid.UUID, *, for_update: bool = False
) -> list[TrainingLevelProgress]:
    """取某档案的三行级次进度。

    处理卡片点击时用 ``for_update=True`` 加行锁：同卡两个回调并发处理时，后到的
    事务在这里等前一个提交，然后看到已推进的状态、按「这一步已处理」拒绝——
    不会各走各的产生重复留痕。
    """
    stmt = (
        select(TrainingLevelProgress)
        .where(
            TrainingLevelProgress.archive_id == archive_id,
            TrainingLevelProgress.is_deleted.is_(False),
        )
        .order_by(TrainingLevelProgress.created_at, TrainingLevelProgress.level_code)
    )
    if for_update:
        stmt = stmt.with_for_update()
    return list((await db.execute(stmt)).scalars().all())


async def load_level_progress_map(
    db: AsyncSession, archive_ids: Sequence[uuid.UUID]
) -> dict[uuid.UUID, list[TrainingLevelProgress]]:
    """一次取多份档案的级次进度：archive_id → 各自的三行。"""
    if not archive_ids:
        return {}
    stmt = (
        select(TrainingLevelProgress)
        .where(
            TrainingLevelProgress.archive_id.in_(archive_ids),
            TrainingLevelProgress.is_deleted.is_(False),
        )
        .order_by(TrainingLevelProgress.created_at, TrainingLevelProgress.level_code)
    )
    result: dict[uuid.UUID, list[TrainingLevelProgress]] = {}
    for row in (await db.execute(stmt)).scalars():
        result.setdefault(row.archive_id, []).append(row)
    return result


async def list_transit_pending(
    db: AsyncSession,
    *,
    limit: int,
    archive_ids: Sequence[uuid.UUID] | None = None,
) -> list[TrainingArchive]:
    """需要同步中转表的档案，先到期的先同步：
    还没同步过的（本轮新建的＋以前失败的），以及同步过、但之后有变化的。"""
    if archive_ids is not None and not archive_ids:
        return []
    conditions: list[ColumnElement[bool]] = [
        TrainingArchive.is_deleted.is_(False),
        or_(
            TrainingArchive.transit_synced_at.is_(None),
            TrainingArchive.transit_dirty_at.isnot(None),
        ),
    ]
    if archive_ids is not None:
        conditions.append(TrainingArchive.id.in_(archive_ids))
    stmt = (
        select(TrainingArchive)
        .where(*conditions)
        .order_by(TrainingArchive.created_at, TrainingArchive.archive_no)
        .limit(limit)
    )
    return list((await db.execute(stmt)).scalars().all())


async def get_archives_by_ids(
    db: AsyncSession, archive_ids: Sequence[uuid.UUID]
) -> list[TrainingArchive]:
    """按 id 批量取档案（UPDATE 前的重新查询用）。"""
    if not archive_ids:
        return []
    stmt = select(TrainingArchive).where(
        TrainingArchive.id.in_(archive_ids), TrainingArchive.is_deleted.is_(False)
    )
    return list((await db.execute(stmt)).scalars().all())


async def finish_transit_sync(
    db: AsyncSession, marks: Mapping[uuid.UUID, datetime | None], *, at: datetime
) -> None:
    """中转表同步成功的档案收尾：清「待更新时间」、记同步时间、清出错信息。

    marks 是同步开始时读到的各档案「待更新时间」，这里带条件更新——它必须还是那个值。
    同步期间档案又有变化时它已被刷新，这样的档案不动，留到下一轮再同步，那次变化不会丢。
    """
    for archive_id, mark in marks.items():
        await db.execute(
            update(TrainingArchive)
            .where(
                TrainingArchive.id == archive_id,
                TrainingArchive.is_deleted.is_(False),
                TrainingArchive.transit_dirty_at.is_not_distinct_from(mark),
            )
            .values(transit_dirty_at=None, transit_synced_at=at, transit_sync_error=None)
        )


async def list_archives(
    db: AsyncSession,
    *,
    status: str | None = None,
    department: str | None = None,
    level: str | None = None,
    keyword: str | None = None,
    offset: int = 0,
    limit: int = 20,
) -> tuple[list[TrainingArchive], int]:
    """分页查档案：按总状态、部门、当前级次、关键字（编号/工号/姓名）筛选。"""
    conditions: list[ColumnElement[bool]] = [TrainingArchive.is_deleted.is_(False)]
    if status:
        conditions.append(TrainingArchive.overall_status == status)
    if department:
        conditions.append(
            TrainingArchive.department == normalize_department(department)
        )
    if level:
        conditions.append(TrainingArchive.current_level == level)
    text = (keyword or "").strip()
    if text:
        # 用户输入的 % / _ 是字面量；不转义时 keyword="%" 会命中全表
        pattern = f"%{escape_like(text)}%"
        conditions.append(
            or_(
                TrainingArchive.archive_no.ilike(pattern, escape="\\"),
                TrainingArchive.employee_number.ilike(pattern, escape="\\"),
                TrainingArchive.name.ilike(pattern, escape="\\"),
            )
        )
    total = (
        await db.execute(
            select(func.count()).select_from(TrainingArchive).where(*conditions)
        )
    ).scalar_one()
    stmt = (
        select(TrainingArchive)
        .where(*conditions)
        .order_by(TrainingArchive.hire_date.desc(), TrainingArchive.archive_no)
        .offset(offset)
        .limit(limit)
    )
    rows = (await db.execute(stmt)).scalars().all()
    return list(rows), int(total)


async def get_archive(
    db: AsyncSession,
    archive_id: uuid.UUID,
    *,
    for_update: bool = False,
    populate_existing: bool = False,
) -> TrainingArchive | None:
    """按 id 取档案。

    for_update=True 加行锁；populate_existing=True 强制用刚查到的行覆盖身份映射
    里已有的对象——同一会话早先读过、之后别人又改过的场景（行锁排队后重读）
    不加这个会把缓存里的旧值当最新值。
    """
    stmt = select(TrainingArchive).where(
        TrainingArchive.id == archive_id, TrainingArchive.is_deleted.is_(False)
    )
    if for_update:
        stmt = stmt.with_for_update()
    if populate_existing:
        stmt = stmt.execution_options(populate_existing=True)
    return (await db.execute(stmt)).scalar_one_or_none()


async def count_followup_logs(
    db: AsyncSession, *, archive_id: uuid.UUID | None, situation: str
) -> int:
    """某档案某情形（archive_id 为空＝全局情形）已催过几次。"""
    conditions: list[ColumnElement[bool]] = [
        FollowupLog.situation == situation,
        FollowupLog.is_deleted.is_(False),
    ]
    if archive_id is None:
        conditions.append(FollowupLog.archive_id.is_(None))
    else:
        conditions.append(FollowupLog.archive_id == archive_id)
    stmt = select(func.count()).select_from(FollowupLog).where(*conditions)
    return int((await db.execute(stmt)).scalar_one())


async def latest_followup_log(
    db: AsyncSession, *, archive_id: uuid.UUID | None, situation: str
) -> FollowupLog | None:
    """某档案某情形最近一次催办的留痕；没催过返回 None。"""
    conditions: list[ColumnElement[bool]] = [
        FollowupLog.situation == situation,
        FollowupLog.is_deleted.is_(False),
    ]
    if archive_id is None:
        conditions.append(FollowupLog.archive_id.is_(None))
    else:
        conditions.append(FollowupLog.archive_id == archive_id)
    stmt = (
        select(FollowupLog)
        .where(*conditions)
        .order_by(FollowupLog.reminded_at.desc(), FollowupLog.created_at.desc())
        .limit(1)
    )
    return (await db.execute(stmt)).scalars().first()


async def oldest_pending_exam_session(db: AsyncSession) -> ExamSession | None:
    """最早还在等作答的考试场次（全局提醒的锚点用）。"""
    stmt = (
        select(ExamSession)
        .where(
            ExamSession.status == EXAM_PENDING_ANSWER,
            ExamSession.is_deleted.is_(False),
        )
        .order_by(ExamSession.invited_at, ExamSession.created_at)
        .limit(1)
    )
    return (await db.execute(stmt)).scalars().first()


async def list_archives_for_followup(
    db: AsyncSession, *, departments: Sequence[str], statuses: Sequence[str], limit: int
) -> list[TrainingArchive]:
    """跟进轮的批次：灰度部门里、总状态归系统管（含停滞中）的未归档档案。

    超出 limit 的本轮扫不到，记 warning 写明差多少（顺手修 5）。
    """
    conditions = (
        TrainingArchive.department.in_(departments),
        TrainingArchive.overall_status.in_(statuses),
        TrainingArchive.is_deleted.is_(False),
    )
    stmt = (
        select(TrainingArchive)
        .where(*conditions)
        .order_by(TrainingArchive.hire_date.desc(), TrainingArchive.archive_no)
        .limit(limit)
    )
    rows = list((await db.execute(stmt)).scalars().all())
    if len(rows) >= limit:
        total = (
            await db.execute(select(func.count()).select_from(TrainingArchive).where(*conditions))
        ).scalar_one()
        logger.warning(
            "safety 跟进轮档案批次达到上限 %d，还有 %d 份档案本轮没扫到", limit, total - len(rows)
        )
    return rows


async def list_change_logs(
    db: AsyncSession, archive_id: uuid.UUID
) -> list[ArchiveChangeLog]:
    """取某档案的变更记录（时间正序）。"""
    stmt = (
        select(ArchiveChangeLog)
        .where(
            ArchiveChangeLog.archive_id == archive_id,
            ArchiveChangeLog.is_deleted.is_(False),
        )
        .order_by(ArchiveChangeLog.changed_at, ArchiveChangeLog.created_at)
    )
    return list((await db.execute(stmt)).scalars().all())


# ── 卡片回调收件箱 ──


async def find_card_event_by_event_id(
    db: AsyncSession, event_id: str
) -> CardEventLog | None:
    """按飞书事件 id 找已有的收件箱行（重复投递判定）。"""
    stmt = select(CardEventLog).where(
        CardEventLog.event_id == event_id, CardEventLog.is_deleted.is_(False)
    )
    return (await db.execute(stmt)).scalar_one_or_none()


async def add_card_event(
    db: AsyncSession,
    *,
    event_id: str | None,
    event_type: str,
    message_id: str | None,
    action_name: str | None,
    operator_feishu_user_id: str | None,
    payload: dict[str, Any],
    received_at: datetime,
) -> CardEventLog:
    """写一条收件箱记录并 flush；同一事件 id 已有行时由唯一索引拒绝（调用方处理）。"""
    row = CardEventLog(
        event_id=event_id,
        event_type=event_type,
        message_id=message_id,
        action_name=action_name,
        operator_feishu_user_id=operator_feishu_user_id,
        payload=payload,
        status=EVENT_RECEIVED,
        received_at=received_at,
    )
    db.add(row)
    await db.flush()
    return row


async def get_card_event(
    db: AsyncSession, event_pk: uuid.UUID, *, for_update: bool = False
) -> CardEventLog | None:
    """按主键取一条收件箱行；for_update 用于处理前锁行，避免同一事件被并发处理。"""
    stmt = select(CardEventLog).where(
        CardEventLog.id == event_pk, CardEventLog.is_deleted.is_(False)
    )
    if for_update:
        stmt = stmt.with_for_update()
    return (await db.execute(stmt)).scalar_one_or_none()


async def list_card_events_for_retry(
    db: AsyncSession, *, due_before: datetime, limit: int
) -> list[CardEventLog]:
    """该重试的收件箱行，先到期的先重试：处理失败且退避已到，或停在「处理中」但租约
    已过期（处理途中进程被杀）。两种都靠 next_attempt_at 记到期时间。"""
    stmt = (
        select(CardEventLog)
        .where(
            CardEventLog.is_deleted.is_(False),
            or_(
                CardEventLog.status == EVENT_FAILED,
                CardEventLog.status == EVENT_PROCESSING,
            ),
            CardEventLog.next_attempt_at.isnot(None),
            CardEventLog.next_attempt_at <= due_before,
        )
        .order_by(CardEventLog.next_attempt_at, CardEventLog.created_at)
        .limit(limit)
    )
    return list((await db.execute(stmt)).scalars().all())


async def list_card_events(
    db: AsyncSession, *, archive_id: uuid.UUID | None = None
) -> list[CardEventLog]:
    """收件箱行，按收到时间正序；可只取某份档案的。"""
    conditions: list[ColumnElement[bool]] = [CardEventLog.is_deleted.is_(False)]
    if archive_id is not None:
        conditions.append(CardEventLog.archive_id == archive_id)
    stmt = (
        select(CardEventLog)
        .where(*conditions)
        .order_by(CardEventLog.received_at, CardEventLog.created_at)
    )
    return list((await db.execute(stmt)).scalars().all())


# ── 发卡出口 ──


#: 会话里记着上一张卡入队时间的键（AsyncSession.info）
_LAST_QUEUED_AT = "safety_card_queued_at"


def _queue_time(db: AsyncSession) -> datetime:
    """这张卡的入队时间：取应用时间；和这个会话里上一张落在同一个时钟刻度上就顺延 1 微秒。

    入队时间由应用逐行写入——数据库的 now() 在同一事务里是同一个值，按它排不出先后。
    但应用时钟也有刻度（Windows 上约 1–15 毫秒），同一事务里连着入队的欢迎卡和任务卡
    常常拿到相同的时间，出口表按时间排序时先后就只能靠随机主键，定不下来。
    """
    moment = now()
    last = db.info.get(_LAST_QUEUED_AT)
    if isinstance(last, datetime) and moment <= last:
        moment = last + timedelta(microseconds=1)
    db.info[_LAST_QUEUED_AT] = moment
    return moment


async def add_card_delivery(
    db: AsyncSession,
    *,
    archive_id: uuid.UUID,
    card_type: str,
    audience: str,
    dedupe_key: str,
    level_code: str | None = None,
    payload: dict[str, Any] | None = None,
) -> CardDelivery:
    """往出口表插一行「待发」的卡并 flush；同一个去重键已有行时由唯一索引拒绝（调用方处理）。"""
    row = CardDelivery(
        archive_id=archive_id,
        card_type=card_type,
        level_code=level_code,
        audience=audience,
        dedupe_key=dedupe_key,
        payload=payload,
        status=DELIVERY_PENDING,
        created_at=_queue_time(db),
    )
    db.add(row)
    await db.flush()
    return row


async def get_card_delivery(
    db: AsyncSession, delivery_id: uuid.UUID
) -> CardDelivery | None:
    stmt = select(CardDelivery).where(
        CardDelivery.id == delivery_id, CardDelivery.is_deleted.is_(False)
    )
    return (await db.execute(stmt)).scalar_one_or_none()


async def find_card_delivery_by_dedupe_key(
    db: AsyncSession, dedupe_key: str
) -> CardDelivery | None:
    """按去重键找出口表里已有的那张卡。"""
    stmt = select(CardDelivery).where(
        CardDelivery.dedupe_key == dedupe_key, CardDelivery.is_deleted.is_(False)
    )
    return (await db.execute(stmt)).scalar_one_or_none()


async def find_card_delivery_by_message_id(
    db: AsyncSession, message_id: str
) -> CardDelivery | None:
    """按飞书消息 id 找发出那张卡的出口行（处理卡片回调用）。"""
    stmt = select(CardDelivery).where(
        CardDelivery.message_id == message_id, CardDelivery.is_deleted.is_(False)
    )
    return (await db.execute(stmt)).scalar_one_or_none()


async def list_card_deliveries(
    db: AsyncSession, archive_id: uuid.UUID
) -> list[CardDelivery]:
    """某份档案的全部卡片投递，按入队顺序。"""
    stmt = (
        select(CardDelivery)
        .where(
            CardDelivery.archive_id == archive_id, CardDelivery.is_deleted.is_(False)
        )
        .order_by(CardDelivery.created_at, CardDelivery.id)
    )
    return list((await db.execute(stmt)).scalars().all())


async def list_card_deliveries_due(
    db: AsyncSession, *, due_before: datetime, limit: int
) -> list[CardDelivery]:
    """该发送的卡，先到期的先发：待发且已到最早发送时间（空＝随时可发）的；
    「无法触达」且到了复查账号时间的。"""
    stmt = (
        select(CardDelivery)
        .where(
            CardDelivery.is_deleted.is_(False),
            or_(
                and_(
                    CardDelivery.status == DELIVERY_PENDING,
                    or_(
                        CardDelivery.next_attempt_at.is_(None),
                        CardDelivery.next_attempt_at <= due_before,
                    ),
                ),
                and_(
                    CardDelivery.status == DELIVERY_UNREACHABLE,
                    CardDelivery.next_attempt_at.isnot(None),
                    CardDelivery.next_attempt_at <= due_before,
                ),
            ),
        )
        .order_by(CardDelivery.next_attempt_at, CardDelivery.created_at)
        .limit(limit)
    )
    return list((await db.execute(stmt)).scalars().all())


async def claim_card_delivery(
    db: AsyncSession, delivery_id: uuid.UUID, *, claimed_at: datetime, recipient: str | None
) -> bool:
    """把一张卡从「待发／无法触达」改成「发送中」，并记下这次解析到的收件人；
    状态已经变了（别的进程抢先）返回 False。"""
    stmt = (
        update(CardDelivery)
        .where(
            CardDelivery.id == delivery_id,
            CardDelivery.status.in_((DELIVERY_PENDING, DELIVERY_UNREACHABLE)),
        )
        .values(
            status=DELIVERY_SENDING,
            claimed_at=claimed_at,
            recipient_feishu_user_id=recipient,
        )
    )
    result = cast(CursorResult[Any], await db.execute(stmt))
    return result.rowcount == 1


async def list_stuck_card_deliveries(
    db: AsyncSession, *, claimed_before: datetime, limit: int
) -> list[CardDelivery]:
    """停在「发送中」超过给定时长的卡：发出请求后进程崩溃，结果不明。"""
    stmt = (
        select(CardDelivery)
        .where(
            CardDelivery.is_deleted.is_(False),
            CardDelivery.status == DELIVERY_SENDING,
            CardDelivery.claimed_at.isnot(None),
            CardDelivery.claimed_at <= claimed_before,
        )
        .order_by(CardDelivery.claimed_at)
        .limit(limit)
    )
    return list((await db.execute(stmt)).scalars().all())


async def list_archives_without_card(
    db: AsyncSession,
    *,
    card_type: str,
    departments: Sequence[str],
    limit: int,
    statuses: Collection[str] | None = None,
) -> list[TrainingArchive]:
    """这些部门里还没有某种卡片记录的档案（补建欢迎卡用）；给了状态就只看这些状态的。"""
    if not departments:
        return []
    has_card = exists().where(
        CardDelivery.archive_id == TrainingArchive.id,
        CardDelivery.card_type == card_type,
        CardDelivery.is_deleted.is_(False),
    )
    conditions: list[ColumnElement[bool]] = [
        TrainingArchive.is_deleted.is_(False),
        TrainingArchive.department.in_(departments),
        ~has_card,
    ]
    if statuses is not None:
        conditions.append(TrainingArchive.overall_status.in_(statuses))
    stmt = (
        select(TrainingArchive)
        .where(*conditions)
        .order_by(TrainingArchive.created_at, TrainingArchive.archive_no)
        .limit(limit)
    )
    return list((await db.execute(stmt)).scalars().all())


async def has_unreached_employee_cards(db: AsyncSession, archive_id: uuid.UUID) -> bool:
    """发给员工的卡里有触达不了的（无法触达，或重试耗尽）。"""
    stmt = select(
        exists().where(
            CardDelivery.archive_id == archive_id,
            CardDelivery.is_deleted.is_(False),
            CardDelivery.card_type.in_(EMPLOYEE_CARD_TYPES),
            CardDelivery.status.in_(UNREACHED_DELIVERY_STATUSES),
        )
    )
    return bool((await db.execute(stmt)).scalar_one())


# ── 中转表查看权限 ──


async def list_archives_needing_access(
    db: AsyncSession,
    *,
    departments: Sequence[str],
    statuses: Collection[str],
    max_attempts: int,
    limit: int,
) -> list[TrainingArchive]:
    """权限方案下还没给本人授权的档案，先建档的先授权：这些部门里、归系统管的总状态、
    有飞书账号、进度总表那一行已存在、已授权的账号与现在的不同（或没授权过）、重试没用尽。"""
    if not departments:
        return []
    stmt = (
        select(TrainingArchive)
        .where(
            TrainingArchive.is_deleted.is_(False),
            TrainingArchive.department.in_(departments),
            TrainingArchive.overall_status.in_(statuses),
            TrainingArchive.feishu_user_id.isnot(None),
            TrainingArchive.feishu_user_id != "",
            TrainingArchive.transit_progress_record_id.isnot(None),
            TrainingArchive.access_attempts < max_attempts,
            or_(
                TrainingArchive.access_granted_to.is_(None),
                TrainingArchive.access_granted_to != TrainingArchive.feishu_user_id,
            ),
        )
        .order_by(TrainingArchive.created_at, TrainingArchive.archive_no)
        .limit(limit)
    )
    return list((await db.execute(stmt)).scalars().all())


async def reset_access_attempts(db: AsyncSession) -> int:
    """把还没给本人授权的档案的授权重试次数清零（权限初始化成功后调），返回清了几份。"""
    stmt = (
        update(TrainingArchive)
        .where(
            TrainingArchive.is_deleted.is_(False),
            or_(
                TrainingArchive.access_granted_to.is_(None),
                TrainingArchive.access_granted_to != TrainingArchive.feishu_user_id,
            ),
        )
        .values(access_attempts=0, access_error=None)
    )
    result = cast(CursorResult[Any], await db.execute(stmt))
    return int(result.rowcount)


async def list_archives_with_issues(
    db: AsyncSession,
    *,
    departments: Sequence[str],
    codes: Sequence[str],
    statuses: Collection[str],
    limit: int,
) -> list[TrainingArchive]:
    """带着某些异常标记的档案（这些部门里、归系统管的总状态），先建档的先处理。

    issues 列是 json 类型，按 JSON 包含来查得先转成 jsonb（`[{"code": …}] @>` 包含判定）。
    """
    if not departments or not codes:
        return []
    marks = sql_cast(TrainingArchive.issues, JSONB)  # cast 在这里是类型标注用的 typing.cast
    stmt = (
        select(TrainingArchive)
        .where(
            TrainingArchive.is_deleted.is_(False),
            TrainingArchive.department.in_(departments),
            TrainingArchive.overall_status.in_(statuses),
            or_(*[marks.contains([{"code": code}]) for code in codes]),
        )
        .order_by(TrainingArchive.created_at, TrainingArchive.archive_no)
        .limit(limit)
    )
    return list((await db.execute(stmt)).scalars().all())


async def list_unreached_cards(
    db: AsyncSession, *, departments: Sequence[str], statuses: Collection[str], limit: int
) -> list[tuple[CardDelivery, TrainingArchive]]:
    """触达不了的卡（无法触达／重试耗尽）和它所属的档案，只看这些部门里归系统管的档案。"""
    if not departments:
        return []
    stmt = (
        select(CardDelivery, TrainingArchive)
        .join(TrainingArchive, CardDelivery.archive_id == TrainingArchive.id)
        .where(
            CardDelivery.is_deleted.is_(False),
            CardDelivery.status.in_(UNREACHED_DELIVERY_STATUSES),
            TrainingArchive.is_deleted.is_(False),
            TrainingArchive.department.in_(departments),
            TrainingArchive.overall_status.in_(statuses),
        )
        .order_by(CardDelivery.created_at, CardDelivery.id)
        .limit(limit)
    )
    return [(delivery, archive) for delivery, archive in (await db.execute(stmt)).all()]


async def retry_unreachable_cards(db: AsyncSession, archive_id: uuid.UUID, *, at: datetime) -> int:
    """档案的账号补上之后：把它「无法触达」的卡放到现在就复查，不用再等 15 分钟。"""
    stmt = (
        update(CardDelivery)
        .where(
            CardDelivery.archive_id == archive_id,
            CardDelivery.status == DELIVERY_UNREACHABLE,
            CardDelivery.is_deleted.is_(False),
        )
        .values(next_attempt_at=at)
    )
    result = cast(CursorResult[Any], await db.execute(stmt))
    return int(result.rowcount)


# ── 考试场次（M3）──


async def add_exam_session(
    db: AsyncSession,
    *,
    archive_id: uuid.UUID,
    level_code: str,
    session_no: int,
    token: str,
    bound_feishu_user_id: str | None,
    pass_score: int,
    pass_score_version: str,
    invited_at: datetime | None,
) -> ExamSession:
    """建一场考试尝试行并 flush（回填 id）；不提交事务。"""
    row = ExamSession(
        archive_id=archive_id,
        level_code=level_code,
        session_no=session_no,
        token=token,
        bound_feishu_user_id=bound_feishu_user_id,
        pass_score=pass_score,
        pass_score_version=pass_score_version,
        invited_at=invited_at,
    )
    db.add(row)
    await db.flush()
    return row


async def get_exam_session(db: AsyncSession, session_id: uuid.UUID) -> ExamSession | None:
    stmt = select(ExamSession).where(
        ExamSession.id == session_id, ExamSession.is_deleted.is_(False)
    )
    return (await db.execute(stmt)).scalars().first()


async def list_exam_sessions(
    db: AsyncSession, archive_id: uuid.UUID, *, level_code: str | None = None
) -> list[ExamSession]:
    """档案的考试场次（可按级次过滤），按场次号升序。"""
    conditions: list[ColumnElement[bool]] = [
        ExamSession.archive_id == archive_id,
        ExamSession.is_deleted.is_(False),
    ]
    if level_code is not None:
        conditions.append(ExamSession.level_code == level_code)
    stmt = (
        select(ExamSession)
        .where(*conditions)
        .order_by(ExamSession.session_no, ExamSession.created_at)
    )
    return list((await db.execute(stmt)).scalars().all())


async def find_exam_session_by_token(db: AsyncSession, token: str) -> ExamSession | None:
    stmt = select(ExamSession).where(
        ExamSession.token == token, ExamSession.is_deleted.is_(False)
    )
    return (await db.execute(stmt)).scalars().first()


async def next_exam_session_no(
    db: AsyncSession, archive_id: uuid.UUID, level_code: str
) -> int:
    """该档案该级次的下一场次号：现有最大场次号＋1（只增不减，含历史）。"""
    stmt = select(func.max(ExamSession.session_no)).where(
        ExamSession.archive_id == archive_id,
        ExamSession.level_code == level_code,
        ExamSession.is_deleted.is_(False),
    )
    current = (await db.execute(stmt)).scalar_one()
    return int(current or 0) + 1


async def load_pull_watermark(db: AsyncSession, vid: str) -> int:
    """某张卷「已处理到的最大答卷序号」水位；没记录过为 0。

    运行状态：直写设置表专用键，不经设置接口、不留痕（口径同投递/同步状态）。
    """
    kv = await load_raw_settings(db)
    raw = kv.get(f"exam_pull.watermark:{vid}", "")
    try:
        return int(raw)
    except ValueError:
        return 0


async def save_pull_watermark(db: AsyncSession, vid: str, index: int) -> None:
    """把某张卷的取分水位推到 index（调用方保证只前进）。"""
    await upsert_raw_settings(db, {f"exam_pull.watermark:{vid}": str(int(index))})


async def list_failed_scored_sessions(
    db: AsyncSession, *, limit: int
) -> list[ExamSession]:
    """已取分且不合格的考试场次（补考调度用），按取回时间升序。"""
    stmt = (
        select(ExamSession)
        .where(
            ExamSession.result == EXAM_RESULT_FAIL,
            ExamSession.status == EXAM_SCORED,
            ExamSession.is_deleted.is_(False),
        )
        .order_by(ExamSession.fetched_at, ExamSession.created_at)
        .limit(limit)
    )
    return list((await db.execute(stmt)).scalars().all())


async def latest_exam_summaries(db: AsyncSession, archive_id: uuid.UUID) -> dict[str, str]:
    """级次 → 最新一次取到分的「XX 分，合格／不合格」；没取过分的级次不出现。"""
    summaries: dict[str, str] = {}
    for session in await list_exam_sessions(db, archive_id):
        if session.result and session.score is not None:
            summaries[session.level_code] = f"{session.score:g} 分，{session.result}"
    return summaries


# ── 签字记录（M4）──


async def get_sign_record(
    db: AsyncSession, archive_id: uuid.UUID, level_code: str, sign_role: str
) -> SignRecord | None:
    """签字点的活行（未作废）；换过人留下的作废旧行不取。

    部分唯一索引保证每个点最多一条活行，不需要排序。要看作废行的
    （证据、留档）用 list_sign_records，别让本函数带两种语义。
    """
    stmt = select(SignRecord).where(
        SignRecord.archive_id == archive_id,
        SignRecord.level_code == level_code,
        SignRecord.sign_role == sign_role,
        SignRecord.status != SIGN_VOIDED,
        SignRecord.is_deleted.is_(False),
    )
    return (await db.execute(stmt)).scalars().first()


async def list_sign_records(
    db: AsyncSession, archive_id: uuid.UUID, *, level_code: str | None = None
) -> list[SignRecord]:
    """档案的签字记录（可按级次过滤），按开启顺序。"""
    conditions: list[ColumnElement[bool]] = [
        SignRecord.archive_id == archive_id,
        SignRecord.is_deleted.is_(False),
    ]
    if level_code is not None:
        conditions.append(SignRecord.level_code == level_code)
    stmt = select(SignRecord).where(*conditions).order_by(SignRecord.created_at)
    return list((await db.execute(stmt)).scalars().all())


async def list_sign_records_for_capture(db: AsyncSession, *, limit: int) -> list[SignRecord]:
    """轮询取证的输入：待签或不一致（本人重签后要重新校验）、行已建的记录。"""
    stmt = (
        select(SignRecord)
        .where(
            SignRecord.status.in_([SIGN_PENDING_SIGN, SIGN_MISMATCHED]),
            SignRecord.bitable_record_id.is_not(None),
            SignRecord.is_deleted.is_(False),
        )
        .order_by(SignRecord.created_at)
        .limit(limit)
    )
    return list((await db.execute(stmt)).scalars().all())


async def list_sign_records_for_build(
    db: AsyncSession, *, max_attempts: int, limit: int
) -> list[SignRecord]:
    """建签字行的输入：还没建行的；或已建行但没授权/还没排过卡的。按开启顺序。

    建行、授权、排卡三个动作各自推进，重试计数（attempts）共用一个上限。
    指向已删（或不存在）档案的孤儿记录不进批次——它们永远建不出来，只会占名额。
    作废行也不进批次：换人留下的旧行若还占着名额，会把授权和新版卡抢走，
    现任的活行反而排不到卡。
    """
    existing_archives = select(TrainingArchive.id).where(
        TrainingArchive.is_deleted.is_(False)
    )
    stmt = (
        select(SignRecord)
        .where(
            SignRecord.attempts < max_attempts,
            SignRecord.status != SIGN_VOIDED,
            SignRecord.is_deleted.is_(False),
            SignRecord.archive_id.in_(existing_archives),
            or_(
                SignRecord.status == SIGN_ROW_PENDING,
                and_(
                    SignRecord.bitable_record_id.is_not(None),
                    SignRecord.granted_at.is_(None),
                ),
                and_(
                    SignRecord.bitable_record_id.is_not(None),
                    SignRecord.card_edition == 0,
                ),
            ),
        )
        .order_by(SignRecord.created_at)
        .limit(limit)
    )
    return list((await db.execute(stmt)).scalars().all())


async def list_captured_work_cert_records(
    db: AsyncSession, *, limit: int
) -> list[SignRecord]:
    """取证后只读监控的输入：上岗证点已取证、档案还没归档的记录（入档即固定）。

    超出 limit 的本轮盯不到，记 warning 写明差多少（顺手修 5）。
    """
    active = select(TrainingArchive.id).where(
        TrainingArchive.is_deleted.is_(False),
        TrainingArchive.overall_status != STATUS_ARCHIVED,
    )
    conditions = (
        SignRecord.level_code == SIGN_LEVEL_WORK_CERT,
        SignRecord.status == SIGN_CAPTURED,
        SignRecord.bitable_record_id.is_not(None),
        SignRecord.is_deleted.is_(False),
        SignRecord.archive_id.in_(active),
    )
    stmt = (
        select(SignRecord)
        .where(*conditions)
        .order_by(SignRecord.created_at)
        .limit(limit)
    )
    rows = list((await db.execute(stmt)).scalars().all())
    if len(rows) >= limit:
        total = (
            await db.execute(select(func.count()).select_from(SignRecord).where(*conditions))
        ).scalar_one()
        logger.warning(
            "safety 上岗证盯行清单达到上限 %d，还有 %d 条记录本轮盯不到", limit, total - len(rows)
        )
    return rows


async def list_archives_awaiting_final(
    db: AsyncSession, *, limit: int
) -> list[TrainingArchive]:
    """待补发终审卡的档案（整改 #2）：总状态「待签上岗证」、名下活行都已取证、
    且从没排过终审卡。复核遇到飞书读失败被扣发的，下一轮从这里补跑发放；
    排过终审卡（无论什么状态）的不进来，去重键按张数排，不会多发。
    """
    has_live = select(SignRecord.archive_id).where(
        SignRecord.is_deleted.is_(False),
        SignRecord.status != SIGN_VOIDED,
    )
    uncaptured = select(SignRecord.archive_id).where(
        SignRecord.is_deleted.is_(False),
        SignRecord.status != SIGN_VOIDED,
        SignRecord.status != SIGN_CAPTURED,
    )
    final_issued = select(CardDelivery.archive_id).where(
        CardDelivery.card_type == CARD_FINAL
    )
    conditions = (
        TrainingArchive.is_deleted.is_(False),
        TrainingArchive.overall_status == STATUS_PENDING_WORK_CERT,
        TrainingArchive.id.in_(has_live),
        TrainingArchive.id.not_in(uncaptured),
        TrainingArchive.id.not_in(final_issued),
    )
    stmt = (
        select(TrainingArchive)
        .where(*conditions)
        .order_by(TrainingArchive.created_at)
        .limit(limit)
    )
    rows = list((await db.execute(stmt)).scalars().all())
    if len(rows) >= limit:
        total = (
            await db.execute(select(func.count()).select_from(TrainingArchive).where(*conditions))
        ).scalar_one()
        logger.warning(
            "safety 待补终审卡清单达到上限 %d，还有 %d 份档案本轮补不到", limit, total - len(rows)
        )
    return rows


async def list_signatures_for_archive_detail(
    db: AsyncSession, archive_id: uuid.UUID
) -> list[SignRecord]:
    """档案详情页的签字块：全部活行，含上岗证点，按开启顺序。"""
    return await list_sign_records(db, archive_id)


async def list_signature_returns(
    db: AsyncSession, sign_record_id: uuid.UUID
) -> list[SignatureReturn]:
    stmt = (
        select(SignatureReturn)
        .where(
            SignatureReturn.sign_record_id == sign_record_id,
            SignatureReturn.is_deleted.is_(False),
        )
        .order_by(SignatureReturn.returned_at)
    )
    return list((await db.execute(stmt)).scalars().all())


async def load_sign_records_map(
    db: AsyncSession, archive_ids: Sequence[uuid.UUID]
) -> dict[uuid.UUID, list[SignRecord]]:
    """一次取多份档案的签字记录：archive_id → 各自的活行。"""
    if not archive_ids:
        return {}
    stmt = (
        select(SignRecord)
        .where(
            SignRecord.archive_id.in_(archive_ids),
            SignRecord.is_deleted.is_(False),
        )
        .order_by(SignRecord.created_at)
    )
    result: dict[uuid.UUID, list[SignRecord]] = {}
    for row in (await db.execute(stmt)).scalars():
        result.setdefault(row.archive_id, []).append(row)
    return result


async def get_sign_record_by_id(db: AsyncSession, record_id: uuid.UUID) -> SignRecord | None:
    stmt = select(SignRecord).where(
        SignRecord.id == record_id, SignRecord.is_deleted.is_(False)
    )
    return (await db.execute(stmt)).scalars().first()


async def list_archives_pending_work_cert(
    db: AsyncSession, *, departments: Sequence[str], limit: int
) -> list[TrainingArchive]:
    """总状态「待签上岗证」的灰度档案（上岗证签字点的兜底开启用）。"""
    stmt = (
        select(TrainingArchive)
        .where(
            TrainingArchive.overall_status == STATUS_PENDING_WORK_CERT,
            TrainingArchive.department.in_(departments),
            TrainingArchive.is_deleted.is_(False),
        )
        .order_by(TrainingArchive.created_at)
        .limit(limit)
    )
    return list((await db.execute(stmt)).scalars().all())
