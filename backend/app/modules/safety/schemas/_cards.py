"""发卡与长连接的 API 契约（响应模型）。"""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class DispatchStatsOut(BaseModel):
    """一轮调度的统计。"""

    model_config = ConfigDict(from_attributes=True)

    events_retried: int = 0
    archives_repaired: int = 0
    cards_sent: int = 0
    cards_unreachable: int = 0
    cards_retrying: int = 0
    cards_failed: int = 0
    cards_lost: int = 0
    cards_deferred: int = 0
    welcome_backfilled: int = 0
    correction_cards: int = 0
    skipped_reason: str = ""
    access_granted: int = 0
    access_failed: int = 0
    access_exhausted: int = 0
    transit_synced: int = 0
    transit_failed: int = 0
    transit_breaker_tripped: bool = False


class WsStatusOut(BaseModel):
    """飞书长连接状态快照。"""

    configured: bool
    running: bool
    connected: bool
    service_id: int | None = None
    started_at: datetime | None = None
    connected_at: datetime | None = None
    last_event_at: datetime | None = None
    last_pong_at: datetime | None = None
    ping_interval: float | None = None
    reconnects: int = 0
    frames: dict[str, int] = Field(default_factory=dict)
