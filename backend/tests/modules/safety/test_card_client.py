"""发卡与更新卡客户端：每个方法的 HTTP 形状；卡片 JSON 的构建是纯函数。"""

from __future__ import annotations

import json
from collections.abc import Iterator
from typing import Any

import httpx
import pytest

from app.modules.safety.constants import Level
from app.modules.safety.feishu.card_client import CardClient
from app.modules.safety.feishu.cards import (
    record_deep_link,
    result_card,
    welcome_card,
)
from app.modules.safety.feishu.client import FeishuClient, FeishuError
from tests.modules.safety.fake_bitable import ok
from tests.modules.safety.fake_feishu import FakeFeishu

HOURS = {Level.COMPANY: 8, Level.DEPARTMENT: 16, Level.TEAM: 48}


def make_client(fake: FakeFeishu) -> CardClient:
    feishu = FeishuClient(
        app_id="cli_test", app_secret="s", http=httpx.AsyncClient(transport=fake.transport())
    )
    return CardClient(feishu)


def body_of(request: httpx.Request) -> dict[str, Any]:
    body: dict[str, Any] = json.loads(request.content or b"{}")
    return body


def iter_elements(card: dict[str, Any]) -> Iterator[dict[str, Any]]:
    """按出现顺序遍历卡片正文里的全部组件（含表单、分栏里的子组件）。"""
    for element in card["body"]["elements"]:
        yield element
        for child in element.get("elements", []):
            yield child
        for column in element.get("columns", []):
            for child in column.get("elements", []):
                yield child


def texts_of(card: dict[str, Any]) -> list[str]:
    """卡片里所有可见文字（标题、markdown、组件标签、按钮），拼成一个列表。"""
    found = [card["header"]["title"]["content"]]
    for element in iter_elements(card):
        if element.get("tag") == "markdown":
            found.append(element["content"])
        for key in ("text", "label", "placeholder"):
            value = element.get(key)
            if isinstance(value, dict) and "content" in value:
                found.append(value["content"])
    return found


def all_text(card: dict[str, Any]) -> str:
    return "\n".join(texts_of(card))


def buttons_of(card: dict[str, Any]) -> list[dict[str, Any]]:
    return [e for e in iter_elements(card) if e.get("tag") == "button"]


# ── 发卡 ──


async def test_send_card_targets_user_id_and_returns_message_id() -> None:
    fake = FakeFeishu()
    card = welcome_card(
        name="王小明", required_hours=HOURS, trainers={level: None for level in Level}, archive_url=None
    )

    message_id = await make_client(fake).send_card("u_wang", card)

    request = fake.requests[-1]
    assert request.method == "POST"
    assert request.url.path == "/open-apis/im/v1/messages"
    assert request.url.params["receive_id_type"] == "user_id"
    body = body_of(request)
    assert body["receive_id"] == "u_wang"
    assert body["msg_type"] == "interactive"
    assert json.loads(body["content"]) == card
    assert fake.messages[message_id]["receive_id"] == "u_wang"


async def test_send_card_to_unknown_user_raises_and_stores_nothing() -> None:
    fake = FakeFeishu(unknown_users={"u_ghost"})

    with pytest.raises(FeishuError) as excinfo:
        await make_client(fake).send_card("u_ghost", {"schema": "2.0"})

    assert excinfo.value.action == "发卡片消息"
    assert fake.messages == {}


async def test_send_card_without_message_id_in_response_is_an_error() -> None:
    class _NoMessageId(FakeFeishu):
        async def _handle_im(self, request: httpx.Request) -> httpx.Response:
            return ok({"message_type": "interactive"})

    with pytest.raises(FeishuError, match="message_id"):
        await make_client(_NoMessageId()).send_card("u_wang", {"schema": "2.0"})


@pytest.mark.parametrize(
    ("error", "request_sent"),
    [(httpx.ReadTimeout, True), (httpx.ConnectError, False)],
)
async def test_send_card_is_never_retried_at_the_transport_level(
    error: type[httpx.TransportError], request_sent: bool
) -> None:
    """发卡不幂等：请求发出后超时再发一遍就是重复发卡。只试一次，
    并把「请求有没有可能已经发出去」带出来，由发送器决定重试还是标丢失。"""
    fake = FakeFeishu()
    fake.fail_send_transport(times=3, error=error)

    with pytest.raises(FeishuError) as excinfo:
        await make_client(fake).send_card("u_wang", {"schema": "2.0"})

    assert excinfo.value.request_sent is request_sent
    assert fake.calls("send_message") == 1


# ── 更新卡 ──


async def test_update_card_patches_the_message_content() -> None:
    fake = FakeFeishu()
    client = make_client(fake)
    message_id = await client.send_card("u_wang", {"schema": "2.0", "step": 1})

    await client.update_card(message_id, {"schema": "2.0", "step": 2})

    request = fake.requests[-1]
    assert request.method == "PATCH"
    assert request.url.path == f"/open-apis/im/v1/messages/{message_id}"
    assert json.loads(body_of(request)["content"]) == {"schema": "2.0", "step": 2}
    assert fake.messages[message_id]["updates"] == [{"schema": "2.0", "step": 2}]


async def test_update_expired_card_raises_feishu_error() -> None:
    fake = FakeFeishu()
    client = make_client(fake)
    message_id = await client.send_card("u_wang", {"schema": "2.0"})
    fake.expired_messages.add(message_id)

    with pytest.raises(FeishuError) as excinfo:
        await client.update_card(message_id, {"schema": "2.0", "step": 2})

    assert excinfo.value.action == "更新卡片"
    assert fake.messages[message_id]["updates"] == []


# ── 卡片构建 ──


def test_welcome_card_shows_three_levels_hours_trainers_and_link_button() -> None:
    url = "https://j0eukrlohu.feishu.cn/base/app1?table=tbl1&record=rec1"

    card = welcome_card(
        name="王小明",
        required_hours=HOURS,
        trainers={
            Level.COMPANY: "许垚鹏",
            Level.DEPARTMENT: "李四",
            Level.TEAM: None,
        },
        archive_url=url,
    )

    assert card["schema"] == "2.0"
    assert card["config"]["update_multi"] is True
    text = all_text(card)
    for expected in (
        "三级安全培训",
        "王小明",
        "公司级",
        "8 学时",
        "部门级",
        "16 学时",
        "班组级",
        "48 学时",
        "72 学时",
        "许垚鹏",
        "李四",
        "待定",
    ):
        assert expected in text
    buttons = buttons_of(card)
    assert [button["text"]["content"] for button in buttons] == ["查看我的档案"]
    assert buttons[0]["behaviors"] == [{"type": "open_url", "default_url": url}]
    # 欢迎卡不带回调按钮：点它不会产生卡片回调
    assert not any("callback" in str(button.get("behaviors")) for button in buttons)


def test_welcome_card_without_url_has_no_link_button() -> None:
    card = welcome_card(
        name="王小明", required_hours=HOURS, trainers={level: None for level in Level}, archive_url=None
    )

    assert buttons_of(card) == []


def test_result_card_has_title_and_lines() -> None:
    card = result_card("已约课", ["培训日期：2026-12-10 至 2026-12-11", "上课通知已发给员工"])

    assert card["header"]["title"]["content"] == "已约课"
    assert all_text(card) == "已约课\n培训日期：2026-12-10 至 2026-12-11\n上课通知已发给员工"


def test_record_deep_link_follows_the_verified_format() -> None:
    assert (
        record_deep_link("app1", "tbl1", "rec1")
        == "https://j0eukrlohu.feishu.cn/base/app1?table=tbl1&record=rec1"
    )
