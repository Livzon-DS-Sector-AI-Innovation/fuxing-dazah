"""确定培训时间卡的构建：确认表单（日期控件×本级天数、预选值预填）、培训已完成形态；
表单写法遵守真机验证结论。"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date
from decimal import Decimal
from typing import Any

from app.modules.safety.constants import (
    LEVEL_COMPLETED,
    LEVEL_PENDING_CONFIRM,
    LEVEL_PENDING_SCHEDULE,
    LEVEL_PENDING_START,
    LEVEL_TRAINING,
    Level,
)
from app.modules.safety.feishu.cards import task_card

TOKEN = "6d1c9a0e-0000-4000-8000-000000000001"


def build(level_status: str, **overrides: Any) -> dict[str, Any]:
    fields: dict[str, Any] = {
        "level_status": level_status,
        "employee": "王小明",
        "department": "萃取车间",
        "position": "萃取操作工",
        "level": Level.COMPANY,
        "items": ["厂级安全制度", "消防常识"],
        "required_hours": 8,
        "token": TOKEN,
    }
    return task_card(**{**fields, **overrides})


def walk(node: Any) -> Iterator[dict[str, Any]]:
    """深度优先遍历卡片里的全部组件。"""
    if isinstance(node, dict):
        yield node
        for key in ("elements", "columns"):
            for child in node.get(key, []) or []:
                yield from walk(child)


def components(node: dict[str, Any]) -> list[dict[str, Any]]:
    """node 之下的全部组件：传整张卡就遍历正文，传表单就只遍历表单。"""
    return [item for item in walk(node.get("body", node)) if "tag" in item]


def form_of(card: dict[str, Any]) -> dict[str, Any]:
    return next(node for node in components(card) if node["tag"] == "form")


def texts_of(card: dict[str, Any]) -> str:
    """卡片里所有可见文字，拼成一个字符串。"""
    found = [card["header"]["title"]["content"]]
    for node in components(card):
        if node["tag"] == "markdown":
            found.append(node["content"])
        for key in ("text", "placeholder"):
            if isinstance(node.get(key), dict) and "content" in node[key]:
                found.append(node[key]["content"])
    return "\n".join(found)


# ── 待确认时间（含待启动／存量的待约课） ──


def test_pending_levels_show_a_confirm_form_with_one_picker_per_day() -> None:
    for status in (LEVEL_PENDING_START, LEVEL_PENDING_CONFIRM, LEVEL_PENDING_SCHEDULE):
        card = build(status, scheduled_dates=[date(2026, 12, 5)])

        form = form_of(card)
        pickers = [node for node in components(form) if node["tag"] == "date_picker"]
        # 公司级 1 天：一个日期控件，预选值预填
        assert [picker["name"] for picker in pickers] == ["day1"]
        assert [picker["required"] for picker in pickers] == [True]
        assert pickers[0]["default_value"] == "2026-12-05"

        button = next(node for node in components(form) if node["tag"] == "button")
        assert button["form_action_type"] == "submit"
        assert button["name"] == "confirm_schedule"
        assert button["behaviors"] == [
            {"type": "callback", "value": {"a": "confirm_schedule", "d": TOKEN}}
        ]
        # 提交按钮带二次确认弹窗
        assert button["confirm"]["title"]["content"] == "确定培训时间？"

        text = texts_of(card)
        for expected in (
            "请确定公司级培训时间",
            "王小明（萃取车间 · 萃取操作工）",
            "8 学时",
            "1. 厂级安全制度",
            "2. 消防常识",
            "后续级次从最后一天次日起顺延",
        ):
            assert expected in text


def test_department_level_form_has_two_pickers_and_team_has_six() -> None:
    department = build(
        LEVEL_PENDING_CONFIRM, level=Level.DEPARTMENT, required_hours=16
    )
    pickers = [node["name"] for node in components(form_of(department)) if node["tag"] == "date_picker"]
    assert pickers == ["day1", "day2"]

    team = build(LEVEL_PENDING_CONFIRM, level=Level.TEAM, required_hours=48)
    pickers = [node["name"] for node in components(form_of(team)) if node["tag"] == "date_picker"]
    assert pickers == [f"day{index}" for index in range(1, 7)]


def test_prefilled_dates_fill_every_picker() -> None:
    card = build(
        LEVEL_PENDING_CONFIRM,
        level=Level.DEPARTMENT,
        required_hours=16,
        scheduled_dates=[date(2026, 12, 11), date(2026, 12, 14)],  # 用户例：不连排也行
    )
    pickers = [node for node in components(form_of(card)) if node["tag"] == "date_picker"]
    assert [picker["default_value"] for picker in pickers] == ["2026-12-11", "2026-12-14"]


# ── 培训中 ──


def test_training_level_shows_dates_and_a_complete_button() -> None:
    card = build(
        LEVEL_TRAINING, start_date=date(2026, 12, 10), end_date=date(2026, 12, 12)
    )

    text = texts_of(card)
    assert "2026-12-10 ～ 2026-12-12" in text
    assert "请确认公司级培训已完成" in text

    form = form_of(card)
    # M6：学时在确认时间时按天数×8 写好了，表单里只剩提交按钮
    assert not [node for node in components(form) if node["tag"] == "input"]

    button = next(node for node in components(form) if node["tag"] == "button")
    assert button["name"] == "complete"
    assert button["form_action_type"] == "submit"
    assert button["behaviors"] == [{"type": "callback", "value": {"a": "complete", "d": TOKEN}}]
    assert button["confirm"]["title"]["content"] == "确认培训已完成？"
    assert button["confirm"]["text"]["content"] == "确认后公司级培训完成，并放行下一级。"


def test_team_level_completion_text_has_no_next_level() -> None:
    card = build(LEVEL_TRAINING, level=Level.TEAM, required_hours=48)

    form = form_of(card)
    button = next(node for node in components(form) if node["tag"] == "button")
    assert button["confirm"]["text"]["content"] == "确认后班组级培训完成。"


def test_single_day_training_shows_one_date() -> None:
    card = build(LEVEL_TRAINING, start_date=date(2026, 12, 10), end_date=date(2026, 12, 10))

    assert "2026-12-10" in texts_of(card)
    assert "～" not in texts_of(card)


# ── 已完成 ──


def test_completed_level_is_read_only() -> None:
    card = build(
        LEVEL_COMPLETED,
        start_date=date(2026, 12, 10),
        end_date=date(2026, 12, 12),
        actual_hours=Decimal("8.0"),
    )

    assert card["header"]["title"]["content"] == "公司级培训已完成"
    text = texts_of(card)
    assert "**实际学时**：8 学时" in text
    assert not [node for node in components(card) if node["tag"] in ("form", "button")]


def test_fractional_hours_are_kept() -> None:
    card = build(LEVEL_COMPLETED, actual_hours=Decimal("7.5"))

    assert "**实际学时**：7.5 学时" in texts_of(card)


# ── 提示行 ──


def test_a_notice_is_shown_right_above_the_form_so_it_stays_visible() -> None:
    card = build(LEVEL_PENDING_CONFIRM, notice="有日期看不懂，请重新选择")

    nodes = components(card)
    notice_at = next(i for i, node in enumerate(nodes) if "请重新选择" in str(node.get("content")))
    form_at = next(i for i, node in enumerate(nodes) if node["tag"] == "form")
    assert notice_at + 1 == form_at
    # 表单原样保留：培训师改了可以再交一次
    pickers = [node["name"] for node in components(form_of(card)) if node["tag"] == "date_picker"]
    assert pickers == ["day1"]


def test_without_a_notice_the_form_follows_the_divider_directly() -> None:
    nodes = components(build(LEVEL_PENDING_CONFIRM))

    form_at = next(i for i, node in enumerate(nodes) if node["tag"] == "form")
    assert nodes[form_at - 1]["tag"] == "hr"


# ── 表单写法遵守真机验证结论 ──


def test_every_form_follows_the_verified_card_rules() -> None:
    for card in (
        build(LEVEL_PENDING_CONFIRM),
        build(LEVEL_PENDING_CONFIRM, level=Level.TEAM),
        build(LEVEL_TRAINING),
        build(LEVEL_TRAINING, level=Level.TEAM),
    ):
        assert card["schema"] == "2.0"
        assert card["config"]["update_multi"] is True

        form = form_of(card)
        assert form["name"]
        # 表单容器只能放在卡片根节点下
        assert form in card["body"]["elements"]
        names: list[str] = []
        for node in components(form):
            if node["tag"] in ("date_picker", "input", "select_static", "select_person", "button"):
                # 表单里的交互组件都必须有 name，否则数据发不出来
                assert node.get("name"), node
                names.append(node["name"])
            if node["tag"] == "button":
                # 「重置」按钮不能带回调——干脆不放重置按钮
                assert node.get("form_action_type") == "submit", node
                assert node["behaviors"][0]["value"] == node["value"], node
        assert len(names) == len(set(names)), names
