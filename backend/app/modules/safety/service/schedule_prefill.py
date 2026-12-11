"""培训时间预选器（M6，02 卡）：纯函数，从入职日预选三级「选中的那几天」。

口径（用户 2026-12-10 拍板）：公司级 1 天、部门级 2 天、班组级 6 天，自然日连排
（不跳周末），起点＝入职日（D1）；记录里存的是「选中的天集合」不是区间。已确认级
的选中集合参与计算（内部排序），下一级从「前一级最后选中日的次日」起重新预选——
培训师改了某级的日期，后续级自动顺延。不碰库、不碰时钟。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date, timedelta

from app.modules.safety.constants import Level

#: 每级培训天数（每天 8 学时：公司 8、部门 16、班组 48，总 72 小时）
LEVEL_DAY_COUNTS: dict[str, int] = {
    Level.COMPANY.value: 1,
    Level.DEPARTMENT.value: 2,
    Level.TEAM.value: 6,
}


def prefill(
    hire_date: date, confirmed: Mapping[str, Sequence[date]]
) -> dict[str, list[date]]:
    """按入职日预选三级培训日；已确认级的选中集合优先，后续级级联顺延。

    confirmed：已确认级 → 选中日集合（乱序输入内部排序；空集合视为未确认）。
    返回三级各自的选中日集合（升序）。
    """
    result: dict[str, list[date]] = {}
    next_start = hire_date
    for level in Level:
        code = level.value
        count = LEVEL_DAY_COUNTS[code]
        picked = sorted(confirmed.get(code) or [])
        if not picked:
            picked = [next_start + timedelta(days=offset) for offset in range(count)]
        result[code] = picked
        next_start = picked[-1] + timedelta(days=1)
    return result
