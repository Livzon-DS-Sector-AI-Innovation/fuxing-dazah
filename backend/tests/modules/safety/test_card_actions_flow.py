"""按钮处理：在确定培训时间卡上确认时间、在上课通知卡上点「收到」。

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
    ACTION_CONFIRM_SCHEDULE,
    AUDIENCE_RESULT,
    CARD_NOTICE,
    CARD_RESULT,
    CARD_TASK,
    CARD_WELCOME,
    DELIVERY_PENDING,
    DELIVERY_SENT,
    LEVEL_PENDING_CONFIRM,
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
from app.modules.safety.service import schedule_flow as schedule_rules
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
from app.modules.safety.service.schedule_prefill import prefill
from tests.modules.safety.conftest import (
    ArchiveFactory,
    SessionFactory,
    confirm_form,
    set_level_schedule,
)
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

CONFIRM_REASON = "培训师在确定培训时间卡上确认培训时间"
DONE = "done"
REJECTED = "rejected"


def feishu_of(fake: FakeFeishu) -> FeishuClient:
    return FeishuClient(
        app_id="cli_test", app_secret="s", http=httpx.AsyncClient(transport=fake.transport())
    )


@dataclass
class Scene:
    """欢迎卡、确定培训时间卡都已发出的一份档案（三级均已按入职日预选）。"""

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
    # M6 建档后的状态：三级「待确认时间」＋按入职日（2026-12-05）预选
    preselected = prefill(archive.hire_date, {})
    async with sessions() as db:
        for code in ("company", "department", "team"):
            await set_level_schedule(
                db, archive, code, dates=preselected[code]
            )
        await db.commit()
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


async def confirm_dates(sc: Scene, form: dict[str, Any]) -> str:
    """培训师在确定培训时间卡上点「确定培训时间」。"""
    return await process(
        sc.sessions,
        click(
            sc.task_message_id,
            user="u_trainer",
            action=ACTION_CONFIRM_SCHEDULE,
            token=str(sc.task.id),
            form=form,
        ),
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


# ── 确定培训时间 ──


async def test_trainer_confirms_the_dates_on_the_schedule_card(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: ArchiveFactory,
    patch_cards: Callable[[FakeFeishu], CardClient],
) -> None:
    sc = await scene(db_session, shared_session_factory, patch_cards, archive_factory)
    logs_before = await change_logs(sc.sessions, sc.archive.id)

    status = await confirm_dates(sc, confirm_form([date(2026, 12, 7)]))

    assert status == DONE
    level = await company_level(sc.sessions, sc.archive.id)
    # 起始日（12-07）就是今天：确认即「培训中」；学时＝天数×8 自动算
    assert (level.level_status, level.actual_hours) == (LEVEL_TRAINING, 8)
    assert (level.training_start_date, level.training_end_date) == (date(2026, 12, 7), date(2026, 12, 7))
    assert (level.trainer_confirmed_name, level.trainer_confirmed_at is not None) == ("许垚鹏", True)
    # 逐字段留痕：操作人是点按钮的培训师（飞书用户）；后续两级预选级联顺延；
    # 总状态随「培训中」从待启动变引导中
    logs = (await change_logs(sc.sessions, sc.archive.id))[len(logs_before) :]
    assert [(log[0], log[1]) for log in logs] == [
        ("level_progress", "scheduled_dates"),
        ("level_progress", "training_start_date"),
        ("level_progress", "training_end_date"),
        ("level_progress", "level_started_date"),
        ("level_progress", "actual_hours"),
        ("level_progress", "trainer_confirmed_name"),
        ("level_progress", "trainer_confirmed_feishu_user_id"),
        ("level_progress", "trainer_confirmed_at"),
        ("level_progress", "level_status"),
        ("level_progress", "scheduled_dates"),  # 部门级级联
        ("level_progress", "scheduled_dates"),  # 班组级级联
        ("archive", "overall_status"),
    ]
    assert logs[0][2:4] == (
        json.dumps(["2026-12-05"], ensure_ascii=False),
        json.dumps(["2026-12-07"], ensure_ascii=False),
    )
    assert logs[-3][2:4] == (
        json.dumps(["2026-12-06", "2026-12-07"], ensure_ascii=False),
        json.dumps(["2026-12-08", "2026-12-09"], ensure_ascii=False),
    )
    assert logs[-2][2:4] == (
        json.dumps(
            ["2026-12-08", "2026-12-09", "2026-12-10", "2026-12-11", "2026-12-12", "2026-12-13"],
            ensure_ascii=False,
        ),
        json.dumps(
            ["2026-12-10", "2026-12-11", "2026-12-12", "2026-12-13", "2026-12-14", "2026-12-15"],
            ensure_ascii=False,
        ),
    )
    assert {(log[4], log[5]) for log in logs} == {
        ("feishu", CONFIRM_REASON),
        ("feishu", "前一级培训时间确认，本级预选顺延"),
        ("system", CONFIRM_REASON),  # 总状态刷新
    }
    # 收件箱里记下了这次点击落在哪张卡、哪份档案上，以及是谁点的
    events = await list_card_events(sc.sessions, archive_id=sc.archive.id)
    assert [(row.status, row.operator_feishu_user_id, row.delivery_id) for row in events] == [
        (DONE, "u_trainer", sc.task.id)
    ]
    # 卡片原地变成「培训中」的形态：显示日期，只剩「培训已完成」
    updated = last_update(sc.fake, sc.task_message_id)
    assert updated["header"]["title"]["content"] == "请确认公司级培训已完成"
    assert "2026-12-07" in text_of(updated)
    assert buttons_of(updated) == ["complete"]
    # 给员工排上课通知卡；部门级的确定培训时间卡已由级联排队（级联先于通知卡入队）
    assert await card_types(sc) == ["welcome", "task", "task", "notice"]
    notice = await card(sc.sessions, sc.archive, CARD_NOTICE)
    assert (notice.status, notice.audience, notice.level_code) == (
        DELIVERY_PENDING,
        "employee",
        "company",
    )

    stats = await sc.sender.run()

    assert stats.sent == 1  # 部门级培训师没配账号：那张卡「无法触达」等补账号
    sent = sc.fake.sent_cards("u_emp")
    assert [message["header"]["title"]["content"] for message in sent] == [
        "欢迎加入 · 三级安全培训",
        "公司级培训上课通知",
    ]
    notice_text = text_of(sent[1])
    assert sc.archive.name in notice_text
    assert "2026-12-07" in notice_text
    assert str(notice.id) in notice_text  # 「收到」按钮里带这张卡的投递标识


async def test_past_dates_are_accepted(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: ArchiveFactory,
    patch_cards: Callable[[FakeFeishu], CardClient],
) -> None:
    sc = await scene(db_session, shared_session_factory, patch_cards, archive_factory)

    # 日期早于今天也行（补确认）
    status = await confirm_dates(sc, confirm_form([date(2026, 12, 1)]))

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
        ({}, schedule_rules.MISSING_DATES_MESSAGE),  # 手机端会拦必填项，服务端再防一道
        ({"day1": "2026-12-08 +0800", "day2": ""}, schedule_rules.MISSING_DATES_MESSAGE),
        ({"day1": "下星期一"}, schedule_rules.BAD_DATE_MESSAGE),
        ({"day1": "2026-13-45"}, schedule_rules.BAD_DATE_MESSAGE),
        (
            {"day1": "2026-12-08 +0800", "day2": "2026-12-08 +0800"},
            schedule_rules.DUPLICATE_DATE_MESSAGE,
        ),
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

    status = await confirm_dates(sc, form)

    assert status == REJECTED
    level = await company_level(sc.sessions, sc.archive.id)
    assert (level.level_status, level.scheduled_dates) == (
        LEVEL_PENDING_CONFIRM,
        ["2026-12-05"],
    )
    assert await change_logs(sc.sessions, sc.archive.id) == logs_before  # 档案没动
    assert await card_types(sc) == ["welcome", "task"]  # 没排通知卡、没有级联的卡
    # 提示写在表单上方，表单还在：改了可以再交
    updated = last_update(sc.fake, sc.task_message_id)
    assert f"**{message}**" in text_of(updated)
    assert updated["header"]["title"]["content"] == "请确定公司级培训时间"
    assert buttons_of(updated) == ["confirm_schedule"]


async def test_a_stale_click_does_not_advance_again(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: ArchiveFactory,
    patch_cards: Callable[[FakeFeishu], CardClient],
) -> None:
    sc = await scene(db_session, shared_session_factory, patch_cards, archive_factory)
    await confirm_dates(sc, confirm_form([date(2026, 12, 7)]))
    logs_before = await change_logs(sc.sessions, sc.archive.id)

    # 已经确认过了再点一次（连点、或更正后重发的旧卡）
    status = await confirm_dates(sc, confirm_form([date(2026, 12, 20)]))

    assert status == REJECTED
    level = await company_level(sc.sessions, sc.archive.id)
    assert level.scheduled_dates == ["2026-12-07"]  # 日期没被改
    assert await change_logs(sc.sessions, sc.archive.id) == logs_before
    assert await card_types(sc) == ["welcome", "task", "task", "notice"]  # 没排第二张通知卡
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
            user=stranger,  # 别人，甚至员工本人，都不能替培训师确认
            action=ACTION_CONFIRM_SCHEDULE,
            token=str(sc.task.id),
            form=confirm_form([date(2026, 12, 7)]),
        ),
    )

    assert status == REJECTED
    level = await company_level(sc.sessions, sc.archive.id)
    assert level.level_status == LEVEL_PENDING_CONFIRM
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
            action=ACTION_CONFIRM_SCHEDULE,
            token="00000000-0000-0000-0000-000000000000",
            form=confirm_form([date(2026, 12, 7)]),
        ),
    )
    unknown_card = await process(
        sc.sessions, click("om_nobody_sent_this", user="u_trainer", action=ACTION_ACK)
    )

    assert (wrong_token, unknown_card) == (REJECTED, REJECTED)
    level = await company_level(sc.sessions, sc.archive.id)
    assert level.level_status == LEVEL_PENDING_CONFIRM


# ── 「收到」 ──


async def acknowledged_scene(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: ArchiveFactory,
    patch_cards: Callable[[FakeFeishu], CardClient],
) -> tuple[Scene, CardDelivery]:
    """确认过时间、上课通知卡已发出的档案；返回（场景，那张通知卡的出口行）。"""
    sc = await scene(db_session, shared_session_factory, patch_cards, archive_factory)
    await confirm_dates(sc, confirm_form([date(2026, 12, 7)]))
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

    status = await confirm_dates(sc, confirm_form([date(2026, 12, 7)]))

    assert status == DONE  # 档案照常推进，不因为卡片改不动而卡住
    level = await company_level(sc.sessions, sc.archive.id)
    assert level.level_status == LEVEL_TRAINING
    assert await card_types(sc) == ["welcome", "task", "task", "notice", "result"]
    result = next(row for row in await list_deliveries(sc.sessions, sc.archive.id) if row.card_type == CARD_RESULT)
    assert result.payload is not None
    assert (result.audience, result.payload["recipient"], result.payload["title"]) == (
        AUDIENCE_RESULT,
        "u_trainer",
        "公司级培训时间已确定",
    )
    assert result.payload["lines"] == [
        f"员工：{sc.archive.name}（{sc.archive.department}）",
        "培训日期：2026-12-07",
        "实际学时：8 学时",
        "员工会收到上课通知。",
        "接下来是部门级培训，确定培训时间卡已排队发出。",
    ]

    stats = await sc.sender.run()

    assert stats.sent == 2  # 结果卡给培训师，上课通知卡给员工（部门级的卡等账号）
    result_card_sent = sc.fake.sent_cards("u_trainer")[1]
    assert result_card_sent["header"]["title"]["content"] == "公司级培训时间已确定"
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
        action=ACTION_CONFIRM_SCHEDULE,
        token=str(sc.task.id),
        form=confirm_form([date(2026, 12, 10)]),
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
        status = await confirm_dates(sc, confirm_form([date(2026, 12, 7)]))

    assert status == DONE
    assert await card_types(sc) == ["welcome", "task", "task", "notice", "result"]


# ── 表单日期解析（read_submitted_dates 的边界） ──


@pytest.mark.parametrize(
    ("form", "expected"),
    [
        ({"day1": "2026-12-07 +0800"}, [date(2026, 12, 7)]),  # 真机回传的样子
        ({"day1": "2026-12-07"}, [date(2026, 12, 7)]),
        ({"day1": " 2026-12-07 +0800 "}, [date(2026, 12, 7)]),
        (
            {"day2": "2026-12-08 +0800", "day1": "2026-12-07 +0800"},
            [date(2026, 12, 7), date(2026, 12, 8)],
        ),
        ({"day1": ""}, schedule_rules.MISSING_DATES_MESSAGE),
        ({"day1": "下星期一"}, schedule_rules.BAD_DATE_MESSAGE),
        ({"day1": "1765065600000"}, schedule_rules.BAD_DATE_MESSAGE),
    ],
)
def test_read_submitted_dates(form: dict[str, str], expected: object) -> None:
    assert schedule_rules.read_submitted_dates(form) == expected


def test_every_button_on_our_cards_has_a_handler() -> None:
    assert set(card_actions.ACTION_HANDLERS) >= {ACTION_CONFIRM_SCHEDULE, ACTION_ACK}


# ── 中转表跟上 ──


async def test_confirming_reaches_the_transit_table(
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
    await confirm_dates(sc, confirm_form([date(2026, 12, 7)]))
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
        for fields in sc.fake.tables[settings.bitable_table_ids["person"]]["records"].values()
        if fields.get("档案编号") == sc.archive.archive_no
    ]
    assert progress[0]["公司级状态"] == "培训中"
    assert progress[0]["公司级培训日"] == json.dumps(["2026-12-07"], ensure_ascii=False)
    assert progress[0]["公司级学时"] == 8
    assert progress[0]["总状态"] == STATUS_IN_PROGRESS
    assert progress[0]["待办提示"] == "等公司级培训师（许垚鹏）确认培训完成"
    assert len(progress) == 1  # M6 一人一行：级次状态就在人员档案行上，没有级次表了
