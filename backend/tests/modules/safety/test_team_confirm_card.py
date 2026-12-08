"""班组级培训负责人确认卡：一个候选、多个候选、没有候选三种情景；确认之后的样子。"""

from __future__ import annotations

from typing import Any

from app.modules.safety.feishu.cards import team_confirm_card, team_confirmed_card
from tests.modules.safety.test_task_card import TOKEN, components, form_of, texts_of

CANDIDATES: list[dict[str, str | None]] = [
    {"employee_number": "E1", "name": "张三", "position": "萃取班长", "source_rule": "同工序班长"},
    {"employee_number": "E2", "name": "李四", "position": "萃取班长", "source_rule": "同工序班长"},
]


def build(candidates: list[dict[str, str | None]], **overrides: Any) -> dict[str, Any]:
    fields: dict[str, Any] = {
        "employee": "王小明",
        "department": "萃取车间",
        "team": "萃取一班",
        "position": "萃取操作工",
        "candidates": candidates,
        "token": TOKEN,
    }
    return team_confirm_card(**{**fields, **overrides})


def buttons(form: dict[str, Any]) -> list[dict[str, Any]]:
    return [node for node in components(form) if node["tag"] == "button"]


def test_with_several_candidates_the_officer_picks_from_a_dropdown() -> None:
    card = build(CANDIDATES)

    assert card["header"]["title"]["content"] == "请确认班组级培训负责人"
    text = texts_of(card)
    for expected in ("王小明（萃取车间 · 萃取一班）", "萃取操作工", "班组级培训由谁负责"):
        assert expected in text
    form = form_of(card)
    dropdown = next(node for node in components(form) if node["tag"] == "select_static")
    assert (dropdown["name"], dropdown["required"]) == ("trainer", True)
    assert [(option["text"]["content"], option["value"]) for option in dropdown["options"]] == [
        ("张三（萃取班长，同工序班长）", "E1"),
        ("李四（萃取班长，同工序班长）", "E2"),
    ]
    # 两个提交按钮：从候选里确认，或者指定他人（填姓名）
    assert [(button["text"]["content"], button["name"]) for button in buttons(form)] == [
        ("确认", "confirm_team"),
        ("指定他人", "assign_team"),
    ]


def test_with_one_candidate_the_suggested_person_is_named() -> None:
    card = build(CANDIDATES[:1])
    form = form_of(card)

    assert not [node for node in components(form) if node["tag"] == "select_static"]
    assert "**建议负责人**：张三（萃取班长，同工序班长）" in texts_of(card)
    assert [(button["text"]["content"], button["name"]) for button in buttons(form)] == [
        ("确认由张三负责", "confirm_team"),
        ("指定他人", "assign_team"),
    ]


def test_without_candidates_the_officer_types_a_name() -> None:
    card = build([])
    form = form_of(card)

    assert "没有找到同工序的班长，请指定一位负责人" in texts_of(card)
    name_input = next(node for node in components(form) if node["tag"] == "input")
    assert name_input["name"] == "other_name"
    assert [(button["text"]["content"], button["name"]) for button in buttons(form)] == [
        ("确认", "assign_team")
    ]


def test_a_notice_is_shown_right_above_the_form() -> None:
    card = build([], notice="在岗员工里找不到这个人，请核对姓名")
    nodes = components(card)

    notice_at = next(i for i, node in enumerate(nodes) if "请核对姓名" in str(node.get("content")))
    form_at = next(i for i, node in enumerate(nodes) if node["tag"] == "form")
    assert notice_at + 1 == form_at


def test_after_confirmation_the_card_just_shows_who_is_responsible() -> None:
    card = team_confirmed_card(employee="王小明", department="萃取车间", trainer="张三", account_missing=False)

    assert card["header"]["title"]["content"] == "班组级培训负责人已确认"
    assert "**班组级培训负责人**：张三" in texts_of(card)
    assert not [node for node in components(card) if node["tag"] in ("form", "button")]


def test_a_trainer_without_an_account_is_spelled_out() -> None:
    card = team_confirmed_card(employee="王小明", department="萃取车间", trainer="张三", account_missing=True)

    assert "还没有飞书账号，任务卡已排队" in texts_of(card)


def test_every_form_follows_the_verified_card_rules() -> None:
    for candidates in ([], CANDIDATES[:1], CANDIDATES):
        card = build(candidates)

        assert card["schema"] == "2.0"
        assert card["config"]["update_multi"] is True
        form = form_of(card)
        names: list[str] = []
        for node in components(form):
            # 表单里的交互组件都必须有 name，且同一张表单里不重名
            if node["tag"] in ("select_static", "input", "button"):
                assert node.get("name"), node
                names.append(node["name"])
            if node["tag"] == "button":
                # 二次确认只对提交按钮生效：按钮都放在表单里
                assert node["form_action_type"] == "submit", node
                assert node["behaviors"][0]["value"] == node["value"], node
        assert len(names) == len(set(names)), names
