"""上课通知卡上的按钮：「收到」。"""

from __future__ import annotations

from app.core.time import now
from app.modules.safety.constants import ACTION_ACK, LEVEL_NAMES, Level
from app.modules.safety.feishu.cards import date_range_text
from app.modules.safety.feishu.ws_client import CardCallbackEvent
from app.modules.safety.service.action_registry import action
from app.modules.safety.service.action_support import Fallback, find_click, show_card
from app.modules.safety.service.card_builder import notice_card_for
from app.modules.safety.service.card_events import EventOutcome
from app.modules.safety.service.transit_sync import SessionFactory

ACKNOWLEDGED_MESSAGE = "已收到"


@action(ACTION_ACK)
async def acknowledge_notice(
    sessions: SessionFactory, event: CardCallbackEvent
) -> EventOutcome:
    """上课通知卡上「收到」：不改档案、不留痕，卡片上的按钮换成已收到的时间。

    谁在什么时候点的，收件箱里有记录（操作人账号、处理时间）。卡片改不动时补发一张结果卡。
    """
    moment = now()
    async with sessions() as db:
        found = await find_click(db, event)
        if isinstance(found, EventOutcome):
            return found
        await db.commit()
    row = found.row
    if row is None:
        return EventOutcome.rejected("找不到这次约课对应的培训记录")
    card = notice_card_for(
        found.delivery, found.archive, row, acknowledged_at=moment
    )
    await show_card(
        sessions,
        found,
        event,
        card,
        fallback=Fallback(
            f"{LEVEL_NAMES[Level(row.level_code)]}培训上课通知已收到",
            [
                f"员工：{found.archive.name}（{found.archive.department}）",
                f"培训日期：{date_range_text(row.training_start_date, row.training_end_date)}",
            ],
        ),
    )
    return EventOutcome.done(ACKNOWLEDGED_MESSAGE)
