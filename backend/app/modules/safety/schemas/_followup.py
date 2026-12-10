"""跟进轮的接口出参。"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class FollowupRoundStatsOut(BaseModel):
    """一轮跟进的统计（手动触发接口返回）。"""

    model_config = ConfigDict(from_attributes=True)

    archives_scanned: int
    cases_found: int
    reminders_sent: int
    reminders_suppressed: int
    global_reminders: int
    stalled_marked: int
    skipped_reason: str
