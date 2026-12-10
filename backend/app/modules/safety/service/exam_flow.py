"""考试流程（M3）：建场次、排邀请卡、冷却补考调度；取分在 exam_fetch（04 卡）。

一次性 token 在这里生成：至少 128 位随机、不含任何个人信息；链接只带 token，
员工身份由平台记录的「token ↔ 场次 ↔ 档案」绑定关系还原。
"""

from __future__ import annotations

import logging
import secrets
import uuid
from collections.abc import Callable
from datetime import datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppException
from app.modules.safety import repository
from app.modules.safety.constants import (
    AUDIENCE_EMPLOYEE,
    CARD_EXAM_INVITE,
    EXAM_PENDING_ANSWER,
    LEVEL_NAMES,
    LEVEL_PENDING_RETAKE,
    Level,
)
from app.modules.safety.models import (
    ExamSession,
    TrainingArchive,
    TrainingLevelProgress,
)
from app.modules.safety.service.change_log import (
    ENTITY_EXAM_SESSION,
    Operator,
    record_change,
)
from app.modules.safety.service.config import SafetySettings, load_settings
from app.modules.safety.service.outbox import QueuedCard, enqueue_card, exam_invite_key
from app.modules.safety.service.progress import level_row, touch_transit
from app.modules.safety.service.transit_sync import SessionFactory

logger = logging.getLogger(__name__)

SESSION_REASON = "建考试场次，绑定员工飞书账号"
RETAKE_REASON = "补考冷却到期，自动安排补考"
#: 一轮最多补考调度多少份档案
MAX_RETAKES_PER_ROUND = 200


def retakes_remaining(settings: SafetySettings, session_no: int) -> int:
    """这场考完还剩几次补考：场次号从 1 起，第 n 场已用 n-1 次补考。"""
    return settings.exam_retake_limit - (session_no - 1)


def new_token() -> str:
    """一次性考试 token：``token_urlsafe(32)``（256 位随机），不含任何个人信息。"""
    return secrets.token_urlsafe(32)


def exam_link(url: str, token: str) -> str:
    """卷链接带上一次性 token；链接里只有 token，不带任何个人信息。"""
    joiner = "&" if "?" in url else "?"
    return f"{url}{joiner}sojumpparm={token}"


async def start_exam_session(
    db: AsyncSession,
    *,
    archive: TrainingArchive,
    row: TrainingLevelProgress,
    settings: SafetySettings,
    operator: Operator,
    at: datetime,
    reason: str = SESSION_REASON,
) -> ExamSession:
    """建一场考试尝试：场次号只增不减、token 一次性、绑定员工账号快照、合格线快照。

    级次状态由调用方先写（培训完成的同一次留痕里），这里记场次本身并标中转表待更新。
    """
    session_no = await repository.next_exam_session_no(db, archive.id, row.level_code)
    session = await repository.add_exam_session(
        db,
        archive_id=archive.id,
        level_code=row.level_code,
        session_no=session_no,
        token=new_token(),
        bound_feishu_user_id=archive.feishu_user_id,
        pass_score=settings.pass_score,
        pass_score_version=settings.pass_score_version,
        invited_at=at,
    )
    await record_change(
        db,
        archive_id=archive.id,
        entity=ENTITY_EXAM_SESSION,
        entity_id=str(session.id),
        field_name="session",
        old_value=None,
        new_value={
            "session_no": session.session_no,
            "level_code": session.level_code,
            "bound_feishu_user_id": session.bound_feishu_user_id or "",
            "status": EXAM_PENDING_ANSWER,
            "pass_score": session.pass_score,
            "pass_score_version": session.pass_score_version,
        },
        operator=operator,
        reason=reason,
    )
    touch_transit(archive, at)
    return session


async def queue_exam_invite(
    db: AsyncSession,
    *,
    archive: TrainingArchive,
    session: ExamSession,
    settings: SafetySettings,
    last_line: str | None = None,
    remaining: int | None = None,
) -> QueuedCard:
    """排一张考试邀请卡：卷信息与补考次数按发起时的口径快照进卡片参数。

    补考带 last_line（上次成绩），发出去就是补考卡的样子。
    """
    return await enqueue_card(
        db,
        archive_id=archive.id,
        card_type=CARD_EXAM_INVITE,
        audience=AUDIENCE_EMPLOYEE,
        dedupe_key=exam_invite_key(archive.id, session.level_code, session.session_no),
        level_code=session.level_code,
        payload=_invite_payload(session, settings, last_line, remaining),
    )


async def schedule_due_retakes(
    session_factory: SessionFactory, *, clock: Callable[[], datetime]
) -> int:
    """把冷却已到的「待补考」场次安排补考：建新场次＋补考卡（新 token、带上次成绩）。

    只处理最新一场、已取分不合格、还有剩余次数、档案在灰度名单里的；最新场次已经
    在等作答（或已安排过）的不重复排。次数用完的不在这里管——转人工重置（更正接口）。
    返回这一轮安排了几场。
    """
    async with session_factory() as db:
        settings = await load_settings(db)
        deadline = clock() - timedelta(hours=settings.exam_retake_cooldown_hours)
        failed = await repository.list_failed_scored_sessions(
            db, limit=MAX_RETAKES_PER_ROUND
        )
        plans: list[tuple[uuid.UUID, str, uuid.UUID]] = []
        for session in failed:
            if retakes_remaining(settings, session.session_no) <= 0:
                continue
            if settings.paper_for(session.level_code) is None:
                # 没配试卷的级次不进计划（整改 #6）：别让一份坏配置中止同轮。
                # 静默跳过会让该级永远停在待补考，留一条日志让配置问题看得见
                logger.warning(
                    "safety %s 还没配置试卷，本轮跳过它的补考安排", session.level_code
                )
                continue
            if session.fetched_at is None or session.fetched_at > deadline:
                continue  # 冷却没到
            archive = await repository.get_archive(db, session.archive_id)
            if archive is None or archive.department not in settings.gray_departments:
                continue
            row = level_row(
                await repository.list_level_progress(db, archive.id),
                session.level_code,
            )
            if row is None or row.level_status != LEVEL_PENDING_RETAKE:
                continue
            sessions_of_level = await repository.list_exam_sessions(
                db, archive.id, level_code=session.level_code
            )
            if sessions_of_level and sessions_of_level[-1].id != session.id:
                continue  # 最新一场已经在等作答
            plans.append((archive.id, session.level_code, session.id))

    if not plans:
        return 0
    scheduled = 0
    for archive_id, level_code, session_id in plans:
        # 每份一个会话一个事务（整改 #6）：一份坏配置只丢自己这一份，同轮其它
        # 补考照常排上；坏的有日志（带栈），未提交的半截数据随会话关闭丢弃。
        # 计划只带 id——异常会话里的 ORM 对象不可复用，下一份各自重读。
        try:
            async with session_factory() as db:
                archive = await repository.get_archive(db, archive_id)
                row = (
                    level_row(
                        await repository.list_level_progress(db, archive_id),
                        level_code,
                    )
                    if archive is not None
                    else None
                )
                previous = await repository.get_exam_session(db, session_id)
                if archive is None or row is None or previous is None:
                    logger.warning(
                        "safety 补考计划的对象已经不在了，跳过这一份（档案 %s，级次 %s）",
                        archive_id,
                        level_code,
                    )
                    continue
                new_session = await start_exam_session(
                    db,
                    archive=archive,
                    row=row,
                    settings=settings,
                    operator=Operator.system(),
                    at=clock(),
                    reason=RETAKE_REASON,
                )
                score_text = (
                    f"{previous.score:g} 分" if previous.score is not None else "无成绩"
                )
                await queue_exam_invite(
                    db,
                    archive=archive,
                    session=new_session,
                    settings=settings,
                    last_line=f"上次 {score_text}，不合格，这次是补考。",
                    # 「这次考完还剩几次」按新场次算——按上一场的算会把这场自己数进去（第零节第 13 条）
                    remaining=retakes_remaining(settings, new_session.session_no),
                )
                await db.commit()
        except Exception as exc:  # noqa: BLE001 — 单份失败丢弃、继续下一份
            logger.warning(
                "safety 安排补考失败，跳过这一份（档案 %s，级次 %s）：%s",
                archive_id,
                level_code,
                exc,
                exc_info=exc,
            )
            continue
        scheduled += 1
    return scheduled


def _invite_payload(
    session: ExamSession,
    settings: SafetySettings,
    last_line: str | None,
    remaining: int | None = None,
) -> dict[str, object]:
    """邀请卡的参数快照：卷信息、token、合格线、补考次数按发起时的口径。"""
    paper = settings.paper_for(session.level_code)
    if paper is None:
        raise AppException(
            message=f"{LEVEL_NAMES[Level(session.level_code)]}还没配置试卷，发不出考试邀请"
        )
    payload: dict[str, object] = {
        "session_id": str(session.id),
        "session_no": session.session_no,
        "token": session.token,
        "pass_score": session.pass_score,
        "retake_limit": settings.exam_retake_limit,
        "paper": {
            "vid": paper.vid,
            "url": paper.url,
            "title": paper.title,
            "question_count": paper.question_count,
            "total_score": paper.total_score,
        },
    }
    if last_line:
        payload["last_line"] = last_line
    payload["remaining"] = remaining if remaining is not None else settings.exam_retake_limit
    return payload


async def resend_exam_invite(
    db: AsyncSession,
    *,
    archive: TrainingArchive,
    session: ExamSession,
    settings: SafetySettings,
    edition: int,
    remaining: int,
) -> QueuedCard:
    """手动重发：同一场次再排一张（同 token、参数同快照），去重键带版次各发各的。"""
    return await enqueue_card(
        db,
        archive_id=archive.id,
        card_type=CARD_EXAM_INVITE,
        audience=AUDIENCE_EMPLOYEE,
        dedupe_key=(
            f"{exam_invite_key(archive.id, session.level_code, session.session_no)}"
            f":resend{edition}"
        ),
        level_code=session.level_code,
        payload=_invite_payload(session, settings, last_line=None, remaining=remaining),
    )
