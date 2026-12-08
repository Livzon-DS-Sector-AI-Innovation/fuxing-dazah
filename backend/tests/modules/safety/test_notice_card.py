"""上课通知卡：培训日期、本级清单、「收到」按钮；点了「收到」之后的样子。"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

from app.core.time import APP_TZ
from app.modules.safety.constants import Level
from app.modules.safety.feishu.cards import notice_card
from tests.modules.safety.test_task_card import TOKEN, components, texts_of


def build(**overrides: Any) -> dict[str, Any]:
    fields: dict[str, Any] = {
        "name": "王小明",
        "level": Level.COMPANY,
        "items": ["厂级安全制度", "消防常识"],
        "required_hours": 8,
        "start_date": date(2026, 12, 10),
        "end_date": date(2026, 12, 10),
        "token": TOKEN,
    }
    return notice_card(**{**fields, **overrides})


def test_notice_card_shows_dates_content_and_an_ack_button() -> None:
    card = build(end_date=date(2026, 12, 12))

    assert card["header"]["title"]["content"] == "公司级培训上课通知"
    text = texts_of(card)
    for expected in (
        "王小明",
        "你的公司级安全培训已经约好",
        "2026-12-10 ～ 2026-12-12",
        "8 学时",
        "1. 厂级安全制度",
        "2. 消防常识",
    ):
        assert expected in text
    button = next(node for node in components(card) if node["tag"] == "button")
    # 「收到」是普通按钮：回调里没有按钮名，动作名写在 value 里
    assert "form_action_type" not in button
    assert button["value"] == {"a": "ack", "d": TOKEN}
    assert button["behaviors"] == [{"type": "callback", "value": {"a": "ack", "d": TOKEN}}]
    assert card["config"]["update_multi"] is True


def test_single_day_training_shows_one_date() -> None:
    text = texts_of(build())

    assert "2026-12-10" in text
    assert "～" not in text


def test_after_acknowledging_the_button_gives_way_to_the_time() -> None:
    card = build(acknowledged_at=datetime(2026, 12, 7, 14, 5, tzinfo=APP_TZ))

    assert not [node for node in components(card) if node["tag"] == "button"]
    assert "已收到　2026-12-07 14:05" in texts_of(card)
    # 标题、日期、清单都还在
    assert card["header"]["title"]["content"] == "公司级培训上课通知"
    assert "2026-12-10" in texts_of(card) and "1. 厂级安全制度" in texts_of(card)
