"""发卡出口表：状态机每次推进只往这里插一行「待发的卡」，发送由调度器统一执行。

去重键保证同一张卡在表里只有一行：欢迎卡一张；每一级的任务卡、确认卡、上课通知卡
各一张；待补正卡按「档案＋原因」或部门；结果卡按回调事件。所以同一张卡不会被排两遍。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.safety import repository
from app.modules.safety.constants import (
    AUDIENCE_COMPANY_TRAINER,
    AUDIENCE_EMPLOYEE,
    CARD_TASK,
    CARD_WELCOME,
    Level,
)
from app.modules.safety.models import TrainingArchive


@dataclass(frozen=True, slots=True)
class QueuedCard:
    """一次入队的结果：created 为 False 表示这个去重键已经有卡在表里，没有重复入队。"""

    delivery_id: uuid.UUID
    created: bool


# ── 去重键 ──


def welcome_key(archive_id: uuid.UUID) -> str:
    return f"welcome:{archive_id}"


def task_key(archive_id: uuid.UUID, level_code: str, edition: int = 1) -> str:
    """某一级任务卡的去重键。培训师变更后给新人再发一张时用更大的 edition，各发各的。"""
    base = f"task:{archive_id}:{level_code}"
    return base if edition == 1 else f"{base}:{edition}"


def notice_key(archive_id: uuid.UUID, level_code: str) -> str:
    return f"notice:{archive_id}:{level_code}"


def exam_invite_key(archive_id: uuid.UUID, level_code: str, session_no: int) -> str:
    """考试邀请卡（含补考卡）的去重键：按档案＋级次＋第几场。"""
    return f"exam_invite:{archive_id}:{level_code}:{session_no}"


def exam_result_key(archive_id: uuid.UUID, session_id: uuid.UUID) -> str:
    """成绩卡的去重键：每场考试一张。"""
    return f"exam_result:{archive_id}:{session_id}"


def team_confirm_key(archive_id: uuid.UUID, edition: int = 1) -> str:
    """班组级确认卡的去重键；部门级培训师变更后给新人再发一张时用更大的 edition。"""
    base = f"team_confirm:{archive_id}"
    return base if edition == 1 else f"{base}:{edition}"


def sign_card_key(
    archive_id: uuid.UUID, level_code: str, sign_role: str, edition: int = 1
) -> str:
    """签字卡的去重键：档案＋签字点＋版次（作废重建/手动重发各升一版）。"""
    base = f"sign:{archive_id}:{level_code}:{sign_role}"
    return base if edition == 1 else f"{base}:{edition}"


def work_cert_key(archive_id: uuid.UUID, edition: int = 1) -> str:
    """上岗证卡的去重键：档案＋版次（换部门经理后重发升版）。"""
    base = f"work_cert:{archive_id}"
    return base if edition == 1 else f"{base}:{edition}"




def correction_key(scope: str) -> str:
    """待补正卡的去重范围：档案 id，或 f"dept:{部门名}"（同一部门只提醒一次）。"""
    return f"correction:{scope}"


def result_key(event_pk: uuid.UUID) -> str:
    return f"result:{event_pk}"


async def enqueue_card(
    db: AsyncSession,
    *,
    archive_id: uuid.UUID | None,
    card_type: str,
    audience: str,
    dedupe_key: str,
    level_code: str | None = None,
    payload: dict[str, object] | None = None,
    recipient_feishu_user_id: str | None = None,
) -> QueuedCard:
    """往出口表插一张「待发」的卡；同一个去重键已经有行就返回那一行（不提交事务）。

    archive_id 可空：学习任务卡（learn_task，L2）没有档案也能发，收件人在入队时
    就定好（recipient_feishu_user_id 落列）。既有卡型不传收件人，发送时按档案解析。
    并发下两个事务同时入队，后提交的会撞唯一索引：撞了就回滚到保存点、返回已有的行，
    调用方事务里的其它写入不受影响。
    """
    existing = await repository.find_card_delivery_by_dedupe_key(db, dedupe_key)
    if existing is not None:
        return QueuedCard(existing.id, False)
    try:
        async with db.begin_nested():
            row = await repository.add_card_delivery(
                db,
                archive_id=archive_id,
                card_type=card_type,
                audience=audience,
                dedupe_key=dedupe_key,
                level_code=level_code,
                payload=payload,
                recipient_feishu_user_id=recipient_feishu_user_id,
            )
    except IntegrityError:
        existing = await repository.find_card_delivery_by_dedupe_key(db, dedupe_key)
        if existing is None:
            raise
        return QueuedCard(existing.id, False)
    return QueuedCard(row.id, True)


async def queue_initial_cards(db: AsyncSession, archive: TrainingArchive) -> list[QueuedCard]:
    """建档完成：欢迎卡给员工，公司级任务卡给公司级培训师。与建档同一个事务。"""
    return [
        await enqueue_card(
            db,
            archive_id=archive.id,
            card_type=CARD_WELCOME,
            audience=AUDIENCE_EMPLOYEE,
            dedupe_key=welcome_key(archive.id),
        ),
        await enqueue_card(
            db,
            archive_id=archive.id,
            card_type=CARD_TASK,
            audience=AUDIENCE_COMPANY_TRAINER,
            dedupe_key=task_key(archive.id, Level.COMPANY.value),
            level_code=Level.COMPANY.value,
        ),
    ]
