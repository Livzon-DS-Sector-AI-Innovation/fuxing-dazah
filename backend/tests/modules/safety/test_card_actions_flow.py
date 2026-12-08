"""按钮处理：在任务卡上约课、在上课通知卡上点「收到」。

回调先进收件箱再处理；只有收件人本人能点；过期点击不推进；处理完原地更新卡片，
更新不了就补发结果卡。飞书用内存假件站在 HTTP 边界上模拟。
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from typing import Any

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppException
from app.modules.safety.constants import (
    ACTION_ACK,
    ACTION_SCHEDULE,
    AUDIENCE_RESULT,
    CARD_NOTICE,
    CARD_RESULT,
    CARD_TASK,
    CARD_WELCOME,
    DELIVERY_PENDING,
    DELIVERY_SENT,
    LEVEL_PENDING_SCHEDULE,
    LEVEL_TRAINING,
    STATUS_IN_PROGRESS,
)
from app.modules.safety.feishu.bitable_client import BitableClient
from app.modules.safety.feishu.card_client import CardClient
from app.modules.safety.feishu.client import FeishuClient
from app.modules.safety.feishu.ws_client import CardCallbackEvent
from app.modules.safety.models import CardDelivery, TrainingArchive
from app.modules.safety.repository import get_card_event
from app.modules.safety.schemas import BootstrapIn
from app.modules.safety.service import action_support, card_actions
from app.modules.safety.service import task_card_actions as scheduling
from app.modules.safety.service.bitable_bootstrap import bootstrap
from app.modules.safety.service.card_events import (
    accept_card_event,
    list_card_events,
    process_card_event,
)
from app.modules.safety.service.card_sender import CardSender
from app.modules.safety.service.change_log import Operator
from app.modules.safety.service.config import load_settings
from app.modules.safety.service.dispatcher import Dispatcher
from tests.modules.safety.conftest import ArchiveFactory, SessionFactory
from tests.modules.safety.fake_feishu import FakeFeishu
from tests.modules.safety.test_card_events import RecordingProcessor, pk
from tests.modules.safety.test_card_sender import (
    AT,
    Clock,
    card,
    change_logs,
    company_level,
    enable_push,
    make_archive,
    make_sender,
    queue_initial,
)
from tests.modules.safety.test_card_sender import (
    deliveries as list_deliveries,
)
from tests.modules.safety.test_task_card import components

SCHEDULE_REASON = "培训师在任务卡上约课"
DONE = "done"
REJECTED = "rejected"


def feishu_of(fake: FakeFeishu) -> FeishuClient:
    return FeishuClient(
        app_id="cli_test", app_secret="s", http=httpx.AsyncClient(transport=fake.transport())
    )


@dataclass
class Scene:
    """欢迎卡、任务卡都已发出的一份档案。"""

    archive: TrainingArchive
    sessions: SessionFactory
    fake: FakeFeishu
    sender: CardSender
    welcome: CardDelivery
    task: CardDelivery

    @property
    def task_message_id(self) -> str:
        assert self.task.message_id is not None
        return self.task.message_id


async def scene(
    db_session: AsyncSession,
    sessions: SessionFactory,
    patch_cards: Callable[[FakeFeishu], CardClient],
    archive_factory: ArchiveFactory,
) -> Scene:
    archive = await make_archive(archive_factory)
    await queue_initial(sessions, archive)
    await enable_push(db_session, archive.department)
    fake = FakeFeishu()
    patch_cards(fake)
    sender = make_sender(sessions, fake, Clock(AT))
    await sender.run()
    return Scene(
        archive=archive,
        sessions=sessions,
        fake=fake,
        sender=sender,
        welcome=await card(sessions, archive, CARD_WELCOME),
        task=await card(sessions, archive, CARD_TASK),
    )


def click(
    message_id: str,
    *,
    user: str,
    action: str,
    token: str | None = None,
    form: dict[str, Any] | None = None,
) -> CardCallbackEvent:
    """造一条卡片回调（2.0 事件；表单提交带 form_value）。"""
    button: dict[str, Any] = {"tag": "button", "value": {"a": action}}
    if token is not None:
        button["value"]["d"] = token
    if form is not None:
        button["name"] = action
        button["form_value"] = form
    payload = {
        "schema": "2.0",
        "header": {
            "event_id": f"evt-{uuid.uuid4()}",
            "event_type": "card.action.trigger",
            "token": "tok-header",
            "create_time": "1700000000000",
            "tenant_key": "tenant",
            "app_id": "cli_test",
        },
        "event": {
            "operator": {"tenant_key": "tenant", "user_id": user, "open_id": f"ou_{user}"},
            "action": button,
            "context": {"open_message_id": message_id, "open_chat_id": ""},
            "token": "tok-event",
            "host": "im_message",
        },
    }
    event = CardCallbackEvent.parse(payload)
    assert event is not None
    return event


async def process(sessions: SessionFactory, event: CardCallbackEvent) -> str:
    """像长连接那样处理一次点击：进收件箱、再处理，返回处理后的状态。"""
    accepted = await accept_card_event(sessions, event)
    return await process_card_event(
        sessions, pk(accepted), processor=card_actions.process_card_action
    )


async def schedule(sc: Scene, form: dict[str, Any]) -> str:
    """培训师在任务卡上点「确认约课」。"""
    return await process(
        sc.sessions,
        click(sc.task_message_id, user="u_trainer", action=ACTION_SCHEDULE, token=str(sc.task.id), form=form),
    )


def last_update(fake: FakeFeishu, message_id: str) -> dict[str, Any]:
    """一张卡最近一次被更新成什么样。"""
    updates: list[dict[str, Any]] = fake.messages[message_id]["updates"]
    assert updates, "这张卡没有被更新过"
    return updates[-1]


def text_of(card_json: dict[str, Any]) -> str:
    return json.dumps(card_json, ensure_ascii=False)


def buttons_of(card_json: dict[str, Any]) -> list[str]:
    """卡片里按钮的名字（提交按钮有 name；普通按钮没有）。"""
    return [str(node.get("name")) for node in components(card_json) if node["tag"] == "button"]


async def card_types(sc: Scene) -> list[str]:
    return [row.card_type for row in await list_deliveries(sc.sessions, sc.archive.id)]


# ── 约课 ──


async def test_trainer_schedules_training_on_the_task_card(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: ArchiveFactory,
    patch_cards: Callable[[FakeFeishu], CardClient],
) -> None:
    sc = await scene(db_session, shared_session_factory, patch_cards, archive_factory)
    logs_before = await change_logs(sc.sessions, sc.archive.id)

    status = await schedule(
        sc, {"start_date": "2026-12-10 +0800", "end_date": "2026-12-12 +0800"}
    )

    assert status == DONE
    level = await company_level(sc.sessions, sc.archive.id)
    assert (level.level_status, level.training_start_date, level.training_end_date) == (
        LEVEL_TRAINING,
        date(2026, 12, 10),
        date(2026, 12, 12),
    )
    # 逐字段留痕：操作人是点按钮的培训师（飞书用户）
    logs = (await change_logs(sc.sessions, sc.archive.id))[len(logs_before) :]
    assert [(log[0], log[1], log[2], log[3]) for log in logs] == [
        ("level_progress", "training_start_date", None, "2026-12-10"),
        ("level_progress", "training_end_date", None, "2026-12-12"),
        ("level_progress", "level_status", "待约课", "培训中"),
    ]
    assert {(log[4], log[5]) for log in logs} == {("feishu", SCHEDULE_REASON)}
    # 收件箱里记下了这次点击落在哪张卡、哪份档案上，以及是谁点的
    events = await list_card_events(sc.sessions, archive_id=sc.archive.id)
    assert [(row.status, row.operator_feishu_user_id, row.delivery_id) for row in events] == [
        (DONE, "u_trainer", sc.task.id)
    ]
    # 任务卡原地变成「已约课」的形态：显示日期，让培训师填实际学时
    updated = last_update(sc.fake, sc.task_message_id)
    assert updated["header"]["title"]["content"] == "请确认公司级培训已完成"
    assert "2026-12-10 ～ 2026-12-12" in text_of(updated)
    assert buttons_of(updated) == ["complete"]
    # 给员工排了一张上课通知卡，下一轮发出
    assert await card_types(sc) == ["welcome", "task", "notice"]
    notice = await card(sc.sessions, sc.archive, CARD_NOTICE)
    assert (notice.status, notice.audience, notice.level_code) == (
        DELIVERY_PENDING,
        "employee",
        "company",
    )

    stats = await sc.sender.run()

    assert stats.sent == 1
    sent = sc.fake.sent_cards("u_emp")
    assert [message["header"]["title"]["content"] for message in sent] == [
        "欢迎加入 · 三级安全培训",
        "公司级培训上课通知",
    ]
    notice_text = text_of(sent[1])
    assert sc.archive.name in notice_text
    assert "2026-12-10 ～ 2026-12-12" in notice_text
    assert str(notice.id) in notice_text  # 「收到」按钮里带这张卡的投递标识


async def test_single_day_and_past_dates_are_accepted(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: ArchiveFactory,
    patch_cards: Callable[[FakeFeishu], CardClient],
) -> None:
    sc = await scene(db_session, shared_session_factory, patch_cards, archive_factory)

    # 没填结束日期＝单日；日期早于今天也行
    status = await schedule(sc, {"start_date": "2026-12-01 +0800"})

    assert status == DONE
    level = await company_level(sc.sessions, sc.archive.id)
    assert (level.training_start_date, level.training_end_date) == (
        date(2026, 12, 1),
        date(2026, 12, 1),
    )
    assert "2026-12-01" in text_of(last_update(sc.fake, sc.task_message_id))


@pytest.mark.parametrize(
    ("form", "message"),
    [
        ({}, scheduling.MISSING_START_MESSAGE),  # 手机端会拦必填项，服务端再防一道
        ({"end_date": "2026-12-12 +0800"}, scheduling.MISSING_START_MESSAGE),
        (
            {"start_date": "2026-12-10 +0800", "end_date": "2026-12-08 +0800"},
            scheduling.END_BEFORE_START_MESSAGE,
        ),
        ({"start_date": "下星期一"}, scheduling.BAD_DATE_MESSAGE),
        ({"start_date": "2026-13-45"}, scheduling.BAD_DATE_MESSAGE),
    ],
)
async def test_bad_dates_are_rejected_and_explained_on_the_card(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: ArchiveFactory,
    patch_cards: Callable[[FakeFeishu], CardClient],
    form: dict[str, Any],
    message: str,
) -> None:
    sc = await scene(db_session, shared_session_factory, patch_cards, archive_factory)
    logs_before = await change_logs(sc.sessions, sc.archive.id)

    status = await schedule(sc, form)

    assert status == REJECTED
    level = await company_level(sc.sessions, sc.archive.id)
    assert (level.level_status, level.training_start_date) == (LEVEL_PENDING_SCHEDULE, None)
    assert await change_logs(sc.sessions, sc.archive.id) == logs_before  # 档案没动
    assert await card_types(sc) == ["welcome", "task"]  # 没排通知卡
    # 提示写在表单上方，表单还在：改了可以再交
    updated = last_update(sc.fake, sc.task_message_id)
    assert f"**{message}**" in text_of(updated)
    assert updated["header"]["title"]["content"] == "请安排公司级培训"
    assert buttons_of(updated) == ["schedule"]


async def test_a_stale_click_does_not_advance_again(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: ArchiveFactory,
    patch_cards: Callable[[FakeFeishu], CardClient],
) -> None:
    sc = await scene(db_session, shared_session_factory, patch_cards, archive_factory)
    await schedule(sc, {"start_date": "2026-12-10 +0800"})
    logs_before = await change_logs(sc.sessions, sc.archive.id)

    # 已经约过课了再点一次「确认约课」（连点、或更正后重发的旧卡）
    status = await schedule(sc, {"start_date": "2026-12-20 +0800"})

    assert status == REJECTED
    level = await company_level(sc.sessions, sc.archive.id)
    assert level.training_start_date == date(2026, 12, 10)  # 日期没被改
    assert await change_logs(sc.sessions, sc.archive.id) == logs_before
    assert await card_types(sc) == ["welcome", "task", "notice"]  # 没排第二张通知卡
    updated = last_update(sc.fake, sc.task_message_id)
    assert "**这一步已处理**" in text_of(updated)
    assert updated["header"]["title"]["content"] == "请确认公司级培训已完成"


# ── 只有本人能点 ──


@pytest.mark.parametrize("stranger", ["u_stranger", "u_emp"])
async def test_only_the_recipient_may_click(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: ArchiveFactory,
    patch_cards: Callable[[FakeFeishu], CardClient],
    stranger: str,
) -> None:
    sc = await scene(db_session, shared_session_factory, patch_cards, archive_factory)
    logs_before = await change_logs(sc.sessions, sc.archive.id)

    status = await process(
        sc.sessions,
        click(
            sc.task_message_id,
            user=stranger,  # 别人，甚至员工本人，都不能替培训师约课
            action=ACTION_SCHEDULE,
            token=str(sc.task.id),
            form={"start_date": "2026-12-10 +0800"},
        ),
    )

    assert status == REJECTED
    level = await company_level(sc.sessions, sc.archive.id)
    assert level.level_status == LEVEL_PENDING_SCHEDULE
    assert await change_logs(sc.sessions, sc.archive.id) == logs_before
    assert sc.fake.messages[sc.task_message_id]["updates"] == []  # 卡片不动


async def test_a_click_with_the_wrong_token_or_on_an_unknown_card_is_rejected(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: ArchiveFactory,
    patch_cards: Callable[[FakeFeishu], CardClient],
) -> None:
    sc = await scene(db_session, shared_session_factory, patch_cards, archive_factory)

    wrong_token = await process(
        sc.sessions,
        click(
            sc.task_message_id,
            user="u_trainer",
            action=ACTION_SCHEDULE,
            token="00000000-0000-0000-0000-000000000000",
            form={"start_date": "2026-12-10 +0800"},
        ),
    )
    unknown_card = await process(
        sc.sessions, click("om_nobody_sent_this", user="u_trainer", action=ACTION_ACK)
    )

    assert (wrong_token, unknown_card) == (REJECTED, REJECTED)
    level = await company_level(sc.sessions, sc.archive.id)
    assert level.level_status == LEVEL_PENDING_SCHEDULE


# ── 「收到」 ──


async def acknowledged_scene(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: ArchiveFactory,
    patch_cards: Callable[[FakeFeishu], CardClient],
) -> tuple[Scene, CardDelivery]:
    """约过课、上课通知卡已发出的档案；返回（场景，那张通知卡的出口行）。"""
    sc = await scene(db_session, shared_session_factory, patch_cards, archive_factory)
    await schedule(sc, {"start_date": "2026-12-10 +0800"})
    await sc.sender.run()
    notice = await card(sc.sessions, sc.archive, CARD_NOTICE)
    assert notice.status == DELIVERY_SENT
    assert notice.message_id is not None
    return sc, notice


async def test_employee_acknowledges_the_notice_card(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: ArchiveFactory,
    patch_cards: Callable[[FakeFeishu], CardClient],
) -> None:
    sc, notice = await acknowledged_scene(
        db_session, shared_session_factory, archive_factory, patch_cards
    )
    logs_before = await change_logs(sc.sessions, sc.archive.id)

    status = await process(
        sc.sessions,
        click(notice.message_id or "", user="u_emp", action=ACTION_ACK, token=str(notice.id)),
    )

    assert status == DONE
    updated = last_update(sc.fake, notice.message_id or "")
    assert buttons_of(updated) == []
    assert "已收到　" in text_of(updated)
    assert updated["header"]["title"]["content"] == "公司级培训上课通知"
    # 不改档案、不留痕；谁在什么时候点的，收件箱里有记录
    assert await change_logs(sc.sessions, sc.archive.id) == logs_before
    events = await list_card_events(sc.sessions, archive_id=sc.archive.id)
    assert [(row.status, row.operator_feishu_user_id, row.result) for row in events][-1] == (
        DONE,
        "u_emp",
        "已收到",
    )


async def test_someone_else_cannot_acknowledge_for_the_employee(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: ArchiveFactory,
    patch_cards: Callable[[FakeFeishu], CardClient],
) -> None:
    sc, notice = await acknowledged_scene(
        db_session, shared_session_factory, archive_factory, patch_cards
    )

    status = await process(
        sc.sessions,
        click(notice.message_id or "", user="u_trainer", action=ACTION_ACK, token=str(notice.id)),
    )

    assert status == REJECTED
    assert sc.fake.messages[notice.message_id or ""]["updates"] == []  # 卡片不动


async def test_when_the_notice_card_cannot_be_updated_the_employee_gets_a_result_card(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: ArchiveFactory,
    patch_cards: Callable[[FakeFeishu], CardClient],
) -> None:
    sc, notice = await acknowledged_scene(
        db_session, shared_session_factory, archive_factory, patch_cards
    )
    sc.fake.expired_messages.add(notice.message_id or "")  # 卡片发出太久，改不动了

    status = await process(
        sc.sessions,
        click(notice.message_id or "", user="u_emp", action=ACTION_ACK, token=str(notice.id)),
    )

    assert status == DONE
    result = next(
        row
        for row in await list_deliveries(sc.sessions, sc.archive.id)
        if row.card_type == CARD_RESULT
    )
    assert result.payload is not None
    assert (result.payload["recipient"], result.payload["title"]) == (
        "u_emp",
        "公司级培训上课通知已收到",
    )

    stats = await sc.sender.run()

    assert stats.sent == 1
    result_card_sent = sc.fake.sent_cards("u_emp")[-1]
    assert result_card_sent["header"]["title"]["content"] == "公司级培训上课通知已收到"


# ── 卡片更新不了：补发结果卡 ──


async def test_when_the_card_cannot_be_updated_the_operator_gets_a_result_card(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: ArchiveFactory,
    patch_cards: Callable[[FakeFeishu], CardClient],
) -> None:
    sc = await scene(db_session, shared_session_factory, patch_cards, archive_factory)
    sc.fake.expired_messages.add(sc.task_message_id)  # 卡片发出太久，改不动了

    status = await schedule(sc, {"start_date": "2026-12-10 +0800"})

    assert status == DONE  # 档案照常推进，不因为卡片改不动而卡住
    level = await company_level(sc.sessions, sc.archive.id)
    assert level.level_status == LEVEL_TRAINING
    assert await card_types(sc) == ["welcome", "task", "notice", "result"]
    result = next(row for row in await list_deliveries(sc.sessions, sc.archive.id) if row.card_type == CARD_RESULT)
    assert result.payload is not None
    assert (result.audience, result.payload["recipient"], result.payload["title"]) == (
        AUDIENCE_RESULT,
        "u_trainer",
        "公司级培训已约课",
    )
    assert result.payload["lines"] == [
        f"员工：{sc.archive.name}（{sc.archive.department}）",
        "培训日期：2026-12-10",
        "员工会收到上课通知。",
    ]

    stats = await sc.sender.run()

    assert stats.sent == 2  # 结果卡给培训师，上课通知卡给员工
    result_card_sent = sc.fake.sent_cards("u_trainer")[1]
    assert result_card_sent["header"]["title"]["content"] == "公司级培训已约课"
    assert "员工会收到上课通知。" in text_of(result_card_sent)


async def test_a_retried_click_does_not_advance_again_or_queue_a_second_result_card(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: ArchiveFactory,
    patch_cards: Callable[[FakeFeishu], CardClient],
) -> None:
    sc = await scene(db_session, shared_session_factory, patch_cards, archive_factory)
    sc.fake.expired_messages.add(sc.task_message_id)
    event = click(
        sc.task_message_id,
        user="u_trainer",
        action=ACTION_SCHEDULE,
        token=str(sc.task.id),
        form={"start_date": "2026-12-10 +0800"},
    )
    event_pk = pk(await accept_card_event(sc.sessions, event))
    await process_card_event(
        sc.sessions, event_pk, processor=card_actions.process_card_action
    )
    results_before = await card_types(sc)
    # 处理完之后进程崩了、没来得及记「已处理」：同一条事件被重新处理
    async with sc.sessions() as db:
        inbox_row = await get_card_event(db, event_pk)
        assert inbox_row is not None
        inbox_row.status = "received"

    status = await process_card_event(
        sc.sessions, event_pk, processor=card_actions.process_card_action
    )

    assert status == REJECTED  # 这一步已经做过了，不重复推进
    level = await company_level(sc.sessions, sc.archive.id)
    assert level.training_start_date == date(2026, 12, 10)
    assert await card_types(sc) == results_before  # 结果卡按回调事件去重，没有第二张


async def test_without_credentials_for_updates_the_result_card_is_still_queued(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: ArchiveFactory,
    patch_cards: Callable[[FakeFeishu], CardClient],
) -> None:
    sc = await scene(db_session, shared_session_factory, patch_cards, archive_factory)

    def _no_client() -> CardClient:
        raise AppException(message="未配置安全模块飞书应用凭证")

    with pytest.MonkeyPatch.context() as patcher:
        patcher.setattr(action_support, "open_card_client", _no_client)
        status = await schedule(sc, {"start_date": "2026-12-10 +0800"})

    assert status == DONE
    assert await card_types(sc) == ["welcome", "task", "notice", "result"]


# ── 日期解析 ──


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("2026-12-07 +0800", date(2026, 12, 7)),  # 真机回传的样子
        ("2026-12-07", date(2026, 12, 7)),
        (" 2026-12-07 +0800 ", date(2026, 12, 7)),
        ("", None),
        ("下星期一", None),
        ("2026-13-45", None),
        (None, None),
        (1765065600000, None),
    ],
)
def test_parse_form_date(raw: object, expected: date | None) -> None:
    assert scheduling.parse_form_date(raw) == expected


def test_every_button_on_our_cards_has_a_handler() -> None:
    assert set(card_actions.ACTION_HANDLERS) >= {ACTION_SCHEDULE, ACTION_ACK}


# ── 中转表跟上 ──


async def test_scheduling_reaches_the_transit_table(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: ArchiveFactory,
    patch_cards: Callable[[FakeFeishu], CardClient],
) -> None:
    sc = await scene(db_session, shared_session_factory, patch_cards, archive_factory)
    await bootstrap(
        db_session,
        payload=BootstrapIn(create_base=True),
        operator=Operator.system(),
        client=BitableClient(feishu_of(sc.fake)),
    )
    await schedule(sc, {"start_date": "2026-12-10 +0800"})
    dispatcher = Dispatcher(
        sc.sessions,
        processor=RecordingProcessor(),
        sender=CardSender(sc.sessions, cards=patch_cards(sc.fake), clock=lambda: AT),
        transit=BitableClient(feishu_of(sc.fake)),
        clock=lambda: AT,
    )

    stats = await dispatcher.run()

    assert (stats.cards_sent, stats.transit_synced, stats.transit_failed) == (1, 1, 0)
    settings = await load_settings(db_session)
    progress = [
        fields
        for fields in sc.fake.tables[settings.bitable_table_ids["progress"]]["records"].values()
        if fields.get("档案编号") == sc.archive.archive_no
    ]
    assert progress[0]["公司级状态"] == "培训中"
    assert progress[0]["总状态"] == STATUS_IN_PROGRESS
    assert progress[0]["待办提示"] == "等公司级培训师（许垚鹏）确认培训完成"
    level_rows = [
        fields
        for fields in sc.fake.tables[settings.bitable_table_ids["level"]]["records"].values()
        if fields.get("档案编号") == sc.archive.archive_no
    ]
    assert {fields["级次"]: fields["状态"] for fields in level_rows}["公司级"] == "培训中"
