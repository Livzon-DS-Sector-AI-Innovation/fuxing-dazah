"""培训时间预选器（M6，02 卡）：纯函数，从入职日预选三级「选中的那几天」。

外部行为：公司级 1 天、部门级 2 天、班组级 6 天（自然日连排）；起点＝入职日；
已确认级的日期集合参与计算（内部排序），下一级从「前一级最后选中日的次日」起
重新预选（培训师改日 → 后续级顺延）。不碰库、不碰时钟。
"""

from __future__ import annotations

from datetime import date

from app.modules.safety.service.schedule_prefill import prefill


def test_prefills_three_levels_from_hire_date() -> None:
    result = prefill(date(2026, 12, 10), confirmed={})
    assert result == {
        "company": [date(2026, 12, 10)],
        "department": [date(2026, 12, 11), date(2026, 12, 12)],
        "team": [date(2026, 12, 13), date(2026, 12, 14), date(2026, 12, 15),
                 date(2026, 12, 16), date(2026, 12, 17), date(2026, 12, 18)],
    }


def test_confirmed_level_cascades_to_following_levels() -> None:
    """用户例：部门级选中 11、14 日 → 班组级预选从 15 日起。"""
    result = prefill(
        date(2026, 12, 10),
        confirmed={"department": [date(2026, 12, 11), date(2026, 12, 14)]},
    )
    assert result["company"] == [date(2026, 12, 10)]
    assert result["department"] == [date(2026, 12, 11), date(2026, 12, 14)]
    assert result["team"][0] == date(2026, 12, 15)
    assert result["team"][-1] == date(2026, 12, 20)
    assert len(result["team"]) == 6


def test_confirmed_first_level_delays_everything() -> None:
    result = prefill(date(2026, 12, 10), confirmed={"company": [date(2026, 12, 15)]})
    assert result["company"] == [date(2026, 12, 15)]
    assert result["department"] == [date(2026, 12, 16), date(2026, 12, 17)]
    assert result["team"][0] == date(2026, 12, 18)


def test_confirmed_dates_are_sorted() -> None:
    result = prefill(
        date(2026, 12, 10),
        confirmed={"department": [date(2026, 12, 14), date(2026, 12, 11)]},
    )
    assert result["department"] == [date(2026, 12, 11), date(2026, 12, 14)]


def test_crosses_month_boundary() -> None:
    result = prefill(date(2026, 1, 30), confirmed={})
    assert result["company"] == [date(2026, 1, 30)]
    assert result["department"] == [date(2026, 1, 31), date(2026, 2, 1)]
    assert result["team"][0] == date(2026, 2, 2)
    assert result["team"][-1] == date(2026, 2, 7)


def test_all_levels_confirmed_stays_put() -> None:
    confirmed = {
        "company": [date(2026, 12, 10)],
        "department": [date(2026, 12, 20), date(2026, 12, 24)],
        "team": [date(2026, 11, 1), date(2026, 11, 2), date(2026, 11, 3),
                 date(2026, 11, 4), date(2026, 11, 5), date(2026, 11, 6)],
    }
    assert prefill(date(2026, 12, 10), confirmed=confirmed) == {
        "company": [date(2026, 12, 10)],
        "department": [date(2026, 12, 20), date(2026, 12, 24)],
        "team": sorted(confirmed["team"]),
    }
