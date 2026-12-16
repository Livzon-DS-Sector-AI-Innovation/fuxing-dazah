"""按钮处理的共用部分：找到被点的那张卡、核对点按钮的人、把结果写回卡片。

- 每张卡的按钮都带这张卡的投递标识；回调进来后以消息 id 找到的投递为准，标识只做一致性校验。
- 只有这张卡的收件人本人可以点（user 决定 12A）；别人点了拒绝，档案不动、卡片不动。
- 处理完用更新接口把卡片原地改成最新的样子；更新不了（卡片过期、网络不通、没配凭证）
  就给操作人补发一张结果卡（走发卡出口表，由调度器发出）。
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppException
from app.modules.safety import repository
from app.modules.safety.constants import (
    AUDIENCE_ACCOUNT_FIELDS,
    AUDIENCE_NAME_FIELDS,
    AUDIENCE_RESULT,
    CARD_RESULT,
    DELIVERY_SUPERSEDED,
)

# 显式重导出（sign_capture 等模块经这里取客户端，patch_cards 也按这里替换）
from app.modules.safety.feishu.card_client import (
    open_card_client as open_card_client,
)
from app.modules.safety.feishu.client import FeishuError
from app.modules.safety.feishu.ws_client import CardCallbackEvent
from app.modules.safety.models import (
    CardDelivery,
    TrainingArchive,
    TrainingLevelProgress,
)
from app.modules.safety.service.card_events import EventOutcome
from app.modules.safety.service.outbox import enqueue_card, result_key
from app.modules.safety.service.progress import level_row
from app.modules.safety.service.transit_sync import SessionFactory

logger = logging.getLogger(__name__)

NOT_YOURS_MESSAGE = "只有本人可以操作"
UNKNOWN_CARD_MESSAGE = "这张卡片不是安全模块发出的，或已经无法识别"
TOKEN_MISMATCH_MESSAGE = "卡片标识对不上，请重新打开卡片再试"
SUPERSEDED_MESSAGE = "这张卡已失效：培训师已变更，请以最新的任务卡为准"


@dataclass(frozen=True, slots=True)
class Click:
    """一次点击落在哪张卡、哪份档案上。"""

    delivery: CardDelivery
    archive: TrainingArchive
    levels: list[TrainingLevelProgress]
    #: 点按钮的人：档案里对应的角色姓名＋飞书 user_id
    operator_name: str
    operator_feishu_user_id: str

    @property
    def row(self) -> TrainingLevelProgress | None:
        """这张卡对应的那一级进度（与级次无关的卡为 None）。"""
        return level_row(self.levels, self.delivery.level_code)


@dataclass(frozen=True, slots=True)
class Fallback:
    """卡片原地更新不了时，补发给操作人的结果卡写什么。"""

    title: str
    lines: list[str]


def operator_name(delivery: CardDelivery, archive: TrainingArchive, account: str) -> str:
    """点按钮的人在档案里对应的角色姓名；账号已经换人时照实说明。

    安环科这类没有档案姓名映射的受众返回账号本身；终审归档在动作里查身份库取姓名。
    """
    audience = delivery.audience
    name_field = AUDIENCE_NAME_FIELDS.get(audience)
    account_field = AUDIENCE_ACCOUNT_FIELDS.get(audience)
    if name_field is None or account_field is None:
        return account
    name = getattr(archive, name_field) or ""
    if getattr(archive, account_field) == account:
        return name
    return f"{name}（原账号）" if name else account


async def find_click(db: AsyncSession, event: CardCallbackEvent) -> Click | EventOutcome:
    """按消息 id 找到被点的那张卡与档案。

    卡片不认识、标识对不上、不是本人点的：返回拒绝结果（档案不动、卡片不动）。
    """
    delivery = await repository.find_card_delivery_by_message_id(db, event.message_id or "")
    if delivery is None:
        return EventOutcome.rejected(UNKNOWN_CARD_MESSAGE)
    if event.event_pk is not None:  # 收件箱里记下这次点击落在哪张卡、哪份档案上
        inbox_row = await repository.get_card_event(db, event.event_pk)
        if inbox_row is not None:
            inbox_row.delivery_id = delivery.id
            inbox_row.archive_id = delivery.archive_id
    expected = str(delivery.id)
    if str((event.action_value or {}).get("d") or expected) != expected:
        return EventOutcome.rejected(TOKEN_MISMATCH_MESSAGE)
    if delivery.status == DELIVERY_SUPERSEDED:
        # 培训师变更后另发了新卡：旧卡再被点击按过期处理，档案不动
        return EventOutcome.rejected(SUPERSEDED_MESSAGE)
    account = event.operator_user_id
    if account is None or account != delivery.recipient_feishu_user_id:
        return EventOutcome.rejected(NOT_YOURS_MESSAGE)
    archive_pk = delivery.archive_id
    if archive_pk is None:
        # 与档案无关的卡（如学习任务卡）没有回调动作，点到即拒
        return EventOutcome.rejected(UNKNOWN_CARD_MESSAGE)
    archive = await repository.get_archive(db, archive_pk)
    if archive is None:
        return EventOutcome.rejected(UNKNOWN_CARD_MESSAGE)
    # 行锁：同卡两个回调并发处理时在这里排队，后看到的按「这一步已处理」拒绝
    levels = await repository.list_level_progress(db, archive_pk, for_update=True)
    # 加锁后重读档案：排队的这段时间里前一个回调可能已经改了状态（并发「确认归档」
    # 只归一次靠这里）。populate_existing 必须带上——上面 :111 已经把这个档案装进
    # 身份映射，普通重读会命中缓存返回旧值（验收问题 9 的根因）。
    archive = await repository.get_archive(
        db, archive_pk, for_update=True, populate_existing=True
    )
    if archive is None:
        return EventOutcome.rejected(UNKNOWN_CARD_MESSAGE)
    return Click(
        delivery=delivery,
        archive=archive,
        levels=levels,
        operator_name=operator_name(delivery, archive, account),
        operator_feishu_user_id=account,
    )


async def show_card(
    sessions: SessionFactory,
    click: Click,
    event: CardCallbackEvent,
    card: dict[str, Any] | None,
    *,
    fallback: Fallback | None,
) -> bool:
    """把点击之后的样子写到卡片上：能更新就原地更新，更新不了就补发一张结果卡。

    返回是否原地更新成功。card 为 None 表示这张卡没法按当前状态重建。
    """
    message_id = click.delivery.message_id
    if message_id is not None and card is not None:
        try:
            await open_card_client().update_card(message_id, card)
            return True
        except AppException as exc:  # 没配凭证：更新不了，走结果卡
            logger.info("safety 没有飞书凭证，卡片原地更新不了：%s", exc.message)
        except FeishuError as exc:
            logger.warning(
                "safety 卡片原地更新失败，改发结果卡：message_id=%s %s", message_id, exc
            )
    if fallback is None:
        return False
    await queue_result_card(sessions, click, event, fallback)
    return False


async def queue_result_card(
    sessions: SessionFactory, click: Click, event: CardCallbackEvent, fallback: Fallback
) -> None:
    """给操作人补发一张结果卡（按回调事件去重，重试处理时不会发两遍）。"""
    async with sessions() as db:
        await enqueue_card(
            db,
            archive_id=click.archive.id,
            card_type=CARD_RESULT,
            audience=AUDIENCE_RESULT,
            dedupe_key=result_key(event.event_pk or uuid.uuid4()),
            level_code=click.delivery.level_code,
            payload={
                "recipient": event.operator_user_id,
                "title": fallback.title,
                "lines": fallback.lines,
            },
        )
        await db.commit()
