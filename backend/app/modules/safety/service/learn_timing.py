"""学习计时的纯函数（L2）：心跳记入、验证调度阈值——表驱动测试覆盖。

时间只由服务器记：任何客户端行为（快进、倍速、断网补报、切后台、两台设备）
都不能让记入时间多于实际。记入量由三重上限共同夹住：

- 单次上限 ``tick_cap``＝``min(间隔×1.1 + 3, 60)``（间隔取服务器测到的）；
- 会话累计 ≤ 活跃墙钟 × 1.05（倍速看也占不到便宜）；
- 单日上限（按 APP_TZ 自然日）与视频「已看分界线」/教材「每页 180 秒」。
"""

from __future__ import annotations

from dataclasses import dataclass

#: 单次心跳记入的绝对上限（秒）：断网补报也最多记这么多
TICK_CAP_SECONDS = 60.0
#: 视频心跳位置越过分界线「允许值」2 秒以上算跳看（这一次不记、前端弹回）
SEEK_TOLERANCE_SECONDS = 2.0
#: 教材每页停留上限（秒）
DOC_PAGE_CAP_SECONDS = 180.0
#: 会话累计 ≤ 活跃墙钟 × 这个系数
WALL_CLOCK_ALLOWANCE = 1.05


@dataclass(frozen=True, slots=True)
class TickOutcome:
    """一次心跳的记入结果（kind 视频与教材共用）。"""

    recorded_seconds: float  # 本次记入（0 表示没有可记的）
    new_position: float  # 视频新分界线 / 教材无意义（原样回传页码）
    abnormal: bool  # 跳看：不记 + 前端弹回 + 留事件
    rewatch: bool  # 回看（位置没超过分界线）：不记，不算异常


def tick_cap(elapsed_seconds: float) -> float:
    """单次记入上限：``min(间隔 × 1.1 + 3, 60)``；间隔由服务器测得。"""
    return min(max(elapsed_seconds, 0.0) * 1.1 + 3.0, TICK_CAP_SECONDS)


def wall_remaining(wall_seconds_total: float, recorded_seconds_total: float) -> float:
    """墙钟余额：会话累计还能记多少（≤ 活跃墙钟 × 1.05）。"""
    return max(wall_seconds_total * WALL_CLOCK_ALLOWANCE - recorded_seconds_total, 0.0)


def video_tick(
    *,
    boundary: float,
    position: float,
    elapsed_seconds: float,
    wall_total: float,
    recorded_total: float,
    daily_remaining: float,
) -> TickOutcome:
    """视频一次心跳：只认已看分界线向前推进的部分。

    - 位置没超过分界线＝回看，不记；
    - 位置推进速度超过「物理可看」（间隔×1.1+3，不封顶，还多 2 秒）＝跳看，
      不记并让前端弹回——断网补报不受影响：位置推进不会比真实时间快；
    - 记入量＝min(推进量, 单次上限(封顶 60), 墙钟余额, 单日余额)。
    """
    rate_allowance = max(elapsed_seconds, 0.0) * 1.1 + 3.0
    allowed = min(
        tick_cap(elapsed_seconds),
        wall_remaining(wall_total, recorded_total),
        max(daily_remaining, 0.0),
    )
    advance = position - boundary
    if advance <= 0:
        return TickOutcome(0.0, boundary, abnormal=False, rewatch=True)
    if advance > rate_allowance + SEEK_TOLERANCE_SECONDS:
        return TickOutcome(0.0, boundary, abnormal=True, rewatch=False)
    recorded = min(advance, allowed)
    return TickOutcome(recorded, boundary + recorded, abnormal=False, rewatch=False)


@dataclass(frozen=True, slots=True)
class DocTickOutcome:
    """教材一次心跳的记入结果。"""

    recorded_seconds: float
    new_page_recorded: float  # 当前页已累计（到 180 封顶；翻页时调用方清零）
    page_changed: bool


def doc_tick(
    *,
    page: int,
    last_page: int,
    page_recorded: float,
    elapsed_seconds: float,
    wall_total: float,
    recorded_total: float,
    daily_remaining: float,
) -> DocTickOutcome:
    """教材一次心跳：按页记入，每页停留最多 180 秒，翻页重新计。"""
    page_changed = page != last_page
    current_page_recorded = 0.0 if page_changed else page_recorded
    allowed = min(
        tick_cap(elapsed_seconds),
        wall_remaining(wall_total, recorded_total),
        max(daily_remaining, 0.0),
        max(DOC_PAGE_CAP_SECONDS - current_page_recorded, 0.0),
    )
    recorded = min(max(elapsed_seconds, 0.0), allowed)
    return DocTickOutcome(
        recorded_seconds=recorded,
        new_page_recorded=current_page_recorded + recorded,
        page_changed=page_changed,
    )


def challenge_threshold(interval_minutes: int, *, roll: float) -> float:
    """下次验证的有效时长阈值：间隔 ±25% 随机（roll ∈ [-0.25, 0.25] 由调用方给）。"""
    interval_seconds = interval_minutes * 60
    return max(interval_seconds * (1.0 + roll), 1.0)


def should_challenge(challenge_progress: float, threshold: float | None) -> bool:
    """累计有效时长到达阈值就发验证（阈值为空的会话不验证——理论上不出现）。"""
    return threshold is not None and challenge_progress >= threshold
