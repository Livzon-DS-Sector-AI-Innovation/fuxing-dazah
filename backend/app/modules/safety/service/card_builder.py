"""档案 → 卡片：发送和处理按钮时按档案当下的状态生成卡片内容。纯映射，不连库不连网。"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from app.modules.safety.constants import (
    AUDIENCE_ACCOUNT_FIELDS,
    CARD_CORRECTION,
    CARD_NAMES,
    CARD_NOTICE,
    CARD_RESULT,
    CARD_TASK,
    CARD_TEAM_CONFIRM,
    CARD_WELCOME,
    LEVEL_REQUIRED_HOURS,
    Level,
)
from app.modules.safety.feishu.cards import (
    correction_card,
    notice_card,
    record_deep_link,
    result_card,
    task_card,
    team_confirm_card,
    team_confirmed_card,
    welcome_card,
)
from app.modules.safety.feishu.client import FeishuError
from app.modules.safety.models import (
    CardDelivery,
    TrainingArchive,
    TrainingLevelProgress,
)
from app.modules.safety.service.config import SafetySettings
from app.modules.safety.service.progress import (
    content_items,
    employee_can_open_archive,
    level_row,
)

SEND_ACTION = "发卡片消息"


def resolve_recipient(delivery: CardDelivery, archive: TrainingArchive) -> str | None:
    """这张卡发给谁。

    结果卡在入队时就定好了收件人（写在卡片参数里）；其余的按档案当下的账号解析，
    解析不到返回 None（无法触达）。
    """
    recipient = (delivery.payload or {}).get("recipient")
    if recipient:
        return str(recipient)
    field = AUDIENCE_ACCOUNT_FIELDS.get(delivery.audience)
    if field is None:
        raise FeishuError(SEND_ACTION, None, f"不认识的受众：{delivery.audience}")
    return getattr(archive, field) or None


def progress_row_link(archive: TrainingArchive, settings: SafetySettings) -> str | None:
    """进度总表那一行的链接（给看得见整张表的人用：安环科、培训师）。"""
    record_id = archive.transit_progress_record_id
    if not record_id or not settings.transit_ready:
        return None
    return record_deep_link(
        settings.bitable_app_token, settings.bitable_table_ids["progress"], record_id
    )


def archive_link(archive: TrainingArchive, settings: SafetySettings) -> str | None:
    """员工本人用的「查看我的档案」：那一行已经存在，且本人打得开它
    （做过权限初始化的，要已经给他授过权——没授权时点了也打不开）。"""
    if not employee_can_open_archive(archive, settings):
        return None
    return progress_row_link(archive, settings)


def welcome_card_for(archive: TrainingArchive, settings: SafetySettings) -> dict[str, Any]:
    return welcome_card(
        name=archive.name,
        required_hours=LEVEL_REQUIRED_HOURS,
        trainers={
            Level.COMPANY: archive.company_trainer_name,
            Level.DEPARTMENT: archive.department_trainer_name,
            Level.TEAM: archive.team_trainer_name,
        },
        archive_url=archive_link(archive, settings),
    )


def task_card_for(
    delivery: CardDelivery,
    archive: TrainingArchive,
    row: TrainingLevelProgress,
    *,
    notice: str | None = None,
) -> dict[str, Any]:
    return task_card(
        level_status=row.level_status,
        employee=archive.name,
        department=archive.department,
        position=archive.position,
        level=Level(row.level_code),
        items=content_items(row),
        required_hours=row.required_hours,
        token=str(delivery.id),
        start_date=row.training_start_date,
        end_date=row.training_end_date,
        actual_hours=row.actual_hours,
        notice=notice,
    )


def notice_card_for(
    delivery: CardDelivery,
    archive: TrainingArchive,
    row: TrainingLevelProgress,
    *,
    acknowledged_at: datetime | None = None,
) -> dict[str, Any]:
    if row.training_start_date is None:
        raise FeishuError(
            SEND_ACTION, None, f"「{row.level_code}」还没约课，发不出上课通知"
        )
    return notice_card(
        name=archive.name,
        level=Level(row.level_code),
        items=content_items(row),
        required_hours=row.required_hours,
        start_date=row.training_start_date,
        end_date=row.training_end_date,
        token=str(delivery.id),
        acknowledged_at=acknowledged_at,
    )


def result_card_for(delivery: CardDelivery) -> dict[str, Any]:
    payload = delivery.payload or {}
    lines = [str(line) for line in payload.get("lines") or []]
    return result_card(str(payload.get("title") or "处理结果"), lines)


def correction_card_for(
    delivery: CardDelivery, archive: TrainingArchive, settings: SafetySettings
) -> dict[str, Any]:
    """待补正卡：标题与说明在入队时就写进了卡片参数，发送时补上进度总表那一行的链接。"""
    payload = delivery.payload or {}
    lines = [str(line) for line in payload.get("lines") or []]
    title = str(payload.get("title") or CARD_NAMES[CARD_CORRECTION])
    return correction_card(title, lines, progress_row_link(archive, settings))


def team_confirm_card_for(
    delivery: CardDelivery,
    archive: TrainingArchive,
    row: TrainingLevelProgress,
    *,
    notice: str | None = None,
) -> dict[str, Any]:
    if archive.team_trainer_name:  # 已经确认过：只显示结果
        return team_confirmed_card(
            employee=archive.name,
            department=archive.department,
            trainer=archive.team_trainer_name,
            account_missing=not archive.team_trainer_feishu_user_id,
        )
    return team_confirm_card(
        employee=archive.name,
        department=archive.department,
        team=archive.team,
        position=archive.position,
        candidates=row.trainer_candidates or [],
        token=str(delivery.id),
        notice=notice,
    )


#: 跟着某一级状态走的卡：都要有那一级的进度行
LEVEL_CARDS = (CARD_TASK, CARD_NOTICE, CARD_TEAM_CONFIRM)


def card_for_row(
    delivery: CardDelivery,
    archive: TrainingArchive,
    row: TrainingLevelProgress,
    *,
    notice: str | None = None,
    acknowledged_at: datetime | None = None,
) -> dict[str, Any]:
    """任务卡、上课通知卡、班组级确认卡：按这一级当下的状态生成（发卡与按钮点过之后共用）。"""
    if delivery.card_type == CARD_TASK:
        return task_card_for(delivery, archive, row, notice=notice)
    if delivery.card_type == CARD_TEAM_CONFIRM:
        return team_confirm_card_for(delivery, archive, row, notice=notice)
    return notice_card_for(
        delivery, archive, row, acknowledged_at=acknowledged_at
    )


def build_card(
    delivery: CardDelivery,
    archive: TrainingArchive,
    levels: list[TrainingLevelProgress],
    settings: SafetySettings,
) -> dict[str, Any]:
    """按出口行与档案当下的状态生成卡片；生成不了抛 FeishuError（不外呼，记一次失败）。"""
    if delivery.card_type == CARD_WELCOME:
        return welcome_card_for(archive, settings)
    if delivery.card_type in LEVEL_CARDS:
        row = level_row(levels, delivery.level_code)
        if row is None:
            raise FeishuError(SEND_ACTION, None, f"档案没有「{delivery.level_code}」级的进度行")
        return card_for_row(delivery, archive, row)
    if delivery.card_type == CARD_RESULT:
        return result_card_for(delivery)
    if delivery.card_type == CARD_CORRECTION:
        return correction_card_for(delivery, archive, settings)
    raise FeishuError(SEND_ACTION, None, f"不认识的卡片类型：{delivery.card_type}")
