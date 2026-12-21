"""仓储机器人的易制毒报表工具：听懂「某月」、生成与平台同一份平衡表 Excel、发回会话。

测试不碰飞书：读表（generate_report_with_records）、发文件（send_file_to_chat）、
发卡片（send_card）、给签名人发私信（send_card_to_user）都换成替身；并验证工具已
登记进机器人的工具表、提示词和场景提示都指向它。

- 平衡表里有负数时，工具另发一张数据异常提示卡片；
- 这个月还有没签的地方时，发完表追问「要不要通知签字人」，用户答「需要」才通知；
  这句回答由网关直接执行，不经过模型。
"""

from __future__ import annotations

import io
import json
import time
import uuid
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import date, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from typing import Any, Literal

import pytest
from openpyxl import load_workbook

from app.core.time import APP_TZ
from app.modules.warehouse.agent import gateway, prompts
from app.modules.warehouse.agent import repository as agent_repository
from app.modules.warehouse.agent.tools import precursor as tool
from app.modules.warehouse.agent.tools import query
from app.modules.warehouse.feishu import media, notification
from app.modules.warehouse.precursor import service, sign_notify
from app.modules.warehouse.precursor.balance import (
    BalanceGroup,
    BalanceLine,
    PrecursorReport,
    Signoff,
)
from app.modules.warehouse.precursor.errors import PrecursorFeishuError
from app.modules.warehouse.precursor.records import MovementRecord
from app.platform.audit import service as audit_service

TODAY = date(2026, 12, 17)
CTX = {"chat_id": "oc_chat", "open_id": "ou_asker", "session_id": "s1"}
# 已经签了名的一处签名（签字列里有签名图片）
SIGNED = Signoff(has_signature=True)


def _report(month: str, *, groups: int = 1, keeper: Signoff = Signoff()) -> PrecursorReport:
    """只有平衡表有内容的报表：``month`` 月有 ``groups`` 个丙酮批次，出库行都已签好。"""
    year, number = (int(part) for part in month.split("-"))
    return PrecursorReport(
        start_date=date(year, number, 1),
        end_date=date(year, number, 28),
        inbound_rows=(),
        outbound_rows=(),
        balance_groups=tuple(
            BalanceGroup(
                cert="G35260503738660",
                cert_display="*G35260503738660",
                batch=f"H26112{index:03d}",
                name="丙酮",
                display_name="丙酮",
                grade="工业级",
                unit="吨",
                has_inbound=False,
                inbound_qty=None,
                inbound_date=None,
                opening="1",
                lines=(
                    BalanceLine(
                        "提炼工程四部",
                        "0.5",
                        None,
                        None,
                        "0.5",
                        user_sign=SIGNED,
                        picker_sign=SIGNED,
                    ),
                ),
                closing="0.5",
                negative=False,
                month=month,
                keeper_sign=keeper,
            )
            for index in range(groups)
        ),
        stock_months=(month,),
        stock_items=(),
        warnings=(),
        source_inbound_count=0,
        source_outbound_count=0,
        generated_at=datetime(2026, 12, 17, 9, 0, tzinfo=APP_TZ),
        balance_months=(month,),
    )


class _FakeFiles:
    """替身发文件：记下 (会话, 文件字节, 文件名)，不上传。"""

    def __init__(self) -> None:
        self.calls: list[tuple[str, bytes, str]] = []
        self.ok = True

    async def __call__(self, chat_id: str, file_bytes: bytes, file_name: str) -> bool:
        self.calls.append((chat_id, file_bytes, file_name))
        return self.ok


@pytest.fixture
def files(monkeypatch: pytest.MonkeyPatch) -> _FakeFiles:
    """把飞书发文件换成替身，不发出任何消息。"""
    fake = _FakeFiles()
    monkeypatch.setattr(media, "send_file_to_chat", fake)
    return fake


ServedReport = tuple[PrecursorReport, tuple[MovementRecord, ...], tuple[MovementRecord, ...]]


@pytest.fixture
def generated(monkeypatch: pytest.MonkeyPatch) -> list[tuple[date, date]]:
    """替换「读飞书生成」：按请求的月份回一份有一个批次的报表（没有负数），记下请求的时间段。"""
    calls: list[tuple[date, date]] = []

    async def _generate(start_date: date, end_date: date) -> ServedReport:
        calls.append((start_date, end_date))
        return _report(f"{start_date:%Y-%m}"), (), ()

    monkeypatch.setattr(service, "generate_report_with_records", _generate)
    return calls


def _serve(
    monkeypatch: pytest.MonkeyPatch,
    report: PrecursorReport,
    *,
    inbound: Sequence[MovementRecord] = (),
    outbound: Sequence[MovementRecord] = (),
) -> None:
    """让「读飞书生成」回给定的报表和入库 / 出库流水。"""

    async def _generate(start_date: date, end_date: date) -> ServedReport:
        return report, tuple(inbound), tuple(outbound)

    monkeypatch.setattr(service, "generate_report_with_records", _generate)


class _FakeCards:
    """替身发卡片：记下 (会话, 卡片)，不发出任何消息。"""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.ok = True

    async def __call__(self, chat_id: str, card: dict[str, Any]) -> str | None:
        self.calls.append((chat_id, card))
        return f"om_{len(self.calls)}" if self.ok else None


@pytest.fixture
def cards(monkeypatch: pytest.MonkeyPatch) -> _FakeCards:
    """把飞书发卡片换成替身，不发出任何消息。"""
    fake = _FakeCards()
    monkeypatch.setattr(notification, "send_card", fake)
    return fake


def _movement(
    record_id: str,
    direction: Literal["inbound", "outbound"],
    day: date,
    qty: str,
    dept: str = "",
) -> MovementRecord:
    """一条丙酮 H26112000 批的流水（按吨计）。"""
    return MovementRecord(
        direction=direction,
        record_id=record_id,
        cert="G35260503738660",
        batch="H26112000",
        name="丙酮",
        grade="工业级",
        qty=Decimal(qty),
        unit="吨",
        day=day,
        dept=dept,
        supplier="",
        doc_no="",
        issues=(),
    )


def _overdrawn() -> ServedReport:
    """11 月的平衡表里一个批次结存为负：入库 1 吨，QC 领走 1.2 吨。"""
    report = _report("2026-11")
    group = replace(
        report.balance_groups[0],
        has_inbound=True,
        inbound_qty="1",
        lines=(BalanceLine("QC", "1.2", None, None, "-0.2"),),
        closing="-0.2",
        negative=True,
    )
    inbound = (_movement("in1", "inbound", date(2026, 11, 1), "1"),)
    outbound = (
        _movement("out1", "outbound", date(2026, 11, 10), "0.4", "QC"),
        _movement("out2", "outbound", date(2026, 11, 20), "0.8", "QC"),
    )
    return replace(report, balance_groups=(group,)), inbound, outbound


def _unsigned(
    month: str, keeper: Signoff = Signoff(("张三",), ("ou_张三",))
) -> PrecursorReport:
    """这个月的平衡表有一个本期入库的批次，仓管员 keeper 还没签字。"""
    report = _report(month, keeper=keeper)
    (group,) = report.balance_groups
    return replace(
        report, balance_groups=(replace(group, has_inbound=True, inbound_qty="8"),)
    )


def _unsigned_lines(month: str) -> PrecursorReport:
    """这个月的平衡表：出库行还没签，使用人、领料人两列都没选人。"""
    report = _report(month)
    (group,) = report.balance_groups
    return replace(
        report,
        balance_groups=(replace(group, lines=(BalanceLine("提炼工程四部", "0.5", None, None, "0.5"),)),),
    )


def _person(name: str, *, signed: bool = False) -> Signoff:
    """「人员」列选的一个人（open_id = ou_姓名）；signed = 签字列里已有签名图片。"""
    return Signoff((name,), (f"ou_{name}",), signed)


def _batch(
    batch: str,
    *,
    has_inbound: bool = False,
    keeper: Signoff = Signoff(),
    lines: tuple[BalanceLine, ...] = (),
) -> BalanceGroup:
    """平衡表上 11 月的一个丙酮批次（批号 = batch）。"""
    return BalanceGroup(
        cert="G35260503738660",
        cert_display="*G35260503738660",
        batch=batch,
        name="丙酮",
        display_name="丙酮",
        grade="工业级",
        unit="吨",
        has_inbound=has_inbound,
        inbound_qty="8" if has_inbound else None,
        inbound_date=None,
        opening=None,
        lines=lines,
        closing=lines[-1].balance if lines else "0",
        negative=False,
        month="2026-11",
        keeper_sign=keeper,
    )


def _outbound_line(
    dept: str, qty: str, *, user: Signoff = Signoff(), picker: Signoff = Signoff()
) -> BalanceLine:
    """一个领料部门的出库行（本月结余 0）。"""
    return BalanceLine(dept, qty, None, None, "0", user_sign=user, picker_sign=picker)


class _FakeSender:
    """替身私信签名人：记下 (open_id, 卡片)，不发出任何消息。"""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def __call__(self, open_id: str, card: dict[str, Any]) -> str | None:
        self.calls.append((open_id, card))
        return f"om_{len(self.calls)}"


@pytest.fixture
def reminders(monkeypatch: pytest.MonkeyPatch) -> _FakeSender:
    """把签名人私信、审计、数据库会话、平衡表链接换成替身：不发消息、不写库。"""
    fake = _FakeSender()
    monkeypatch.setattr(notification, "send_card_to_user", fake)
    monkeypatch.setattr(sign_notify, "balance_table_url", lambda: "")

    async def _record(session: Any, **kwargs: Any) -> None:
        return None

    @asynccontextmanager
    async def _session() -> AsyncIterator[None]:
        yield None

    monkeypatch.setattr(audit_service, "record_audit_log", _record)
    monkeypatch.setattr(sign_notify, "_open_session", _session)
    return fake


class TestParseMonth:
    @pytest.mark.parametrize(
        ("text", "first"),
        [
            ("2026-11", date(2026, 11, 1)),
            ("2026年11月", date(2026, 11, 1)),
            ("2026/11", date(2026, 11, 1)),
            ("202611", date(2026, 11, 1)),
            ("2026-11-15", date(2026, 11, 1)),
            ("2026年11月15日", date(2026, 11, 1)),
            ("11月", date(2026, 11, 1)),
            ("11", date(2026, 11, 1)),
            ("本月", date(2026, 12, 1)),
            ("上月", date(2026, 11, 1)),
        ],
    )
    def test_month_sayings_resolve_to_the_whole_month(self, text: str, first: date) -> None:
        """各种月份说法都归到该月 1 日到月末（没说年份的算今年，「本月/上月」按今天推）。"""
        span = tool.parse_month(text, today=TODAY)
        assert span is not None
        start_date, end_date = span
        assert start_date == first
        assert (end_date + timedelta(days=1)).day == 1  # 月末
        assert (end_date.year, end_date.month) == (first.year, first.month)

    def test_last_month_across_a_year_boundary(self) -> None:
        """1 月说「上月」是去年 12 月。"""
        assert tool.parse_month("上月", today=date(2027, 1, 5)) == (
            date(2026, 12, 1),
            date(2026, 12, 31),
        )

    @pytest.mark.parametrize("text", ["2026-13", "13月", "abc", "", "去年", "2026-11-15 09:30", "2026"])
    def test_unreadable_months_are_rejected(self, text: str) -> None:
        """认不出的说法返回 None：工具请用户换个说法，而不是瞎猜一个月。"""
        assert tool.parse_month(text, today=TODAY) is None


class TestExportTool:
    async def test_sends_the_months_balance_sheet_to_the_chat(
        self, files: _FakeFiles, generated: list[tuple[date, date]]
    ) -> None:
        """用户要 11 月的平衡表：按整个 11 月生成，把平台同一份平衡表 Excel 发到当前会话。"""
        result = await tool.export_precursor_balance_sheet("2026年11月", _ctx=CTX)
        assert result == {
            "sent": True,
            "month": "2026-11",
            "filename": "易制毒平衡表-2026-11.xlsx",
            "groups": 1,
            "note": "Excel 已发送到当前会话",
        }
        assert generated == [(date(2026, 11, 1), date(2026, 11, 30))]
        ((chat_id, content, filename),) = files.calls
        assert (chat_id, filename) == ("oc_chat", "易制毒平衡表-2026-11.xlsx")
        assert load_workbook(io.BytesIO(content)).sheetnames == ["平衡表"]

    async def test_month_without_data_sends_nothing(
        self, files: _FakeFiles, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """飞书表里那个月还没有数据：不发空文件，告诉机器人没数据。"""
        _serve(monkeypatch, _report("2026-10", groups=0))
        result = await tool.export_precursor_balance_sheet("2026-10", _ctx=CTX)
        assert result == {
            "sent": False,
            "month": "2026-10",
            "note": "飞书月度平衡表里还没有 2026-10 的数据，没有可生成的表",
        }
        assert files.calls == []

    async def test_unreadable_month_is_an_error(self, files: _FakeFiles) -> None:
        """月份没听懂：请用户换个说法，不去读表也不发文件。"""
        result = await tool.export_precursor_balance_sheet("去年", _ctx=CTX)
        assert "没听懂月份" in result["error"]
        assert files.calls == []

    async def test_missing_chat_id_is_an_error(self, files: _FakeFiles) -> None:
        """拿不到当前会话就无处可发：直接报错，不白读一遍飞书。"""
        result = await tool.export_precursor_balance_sheet("2026-11", _ctx={})
        assert "chat_id" in result["error"]
        assert files.calls == []

    async def test_failed_upload_is_reported(self, files: _FakeFiles, generated: list[Any]) -> None:
        """文件发不出去：如实报错并提示到平台导出，不说成已发送。"""
        files.ok = False
        result = await tool.export_precursor_balance_sheet("2026-11", _ctx=CTX)
        assert result == {"error": "易制毒平衡表-2026-11.xlsx 发送失败，请稍后重试或到 Web 端易制毒页面导出"}

    async def test_feishu_failure_is_reported_not_raised(
        self, files: _FakeFiles, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """读飞书失败：把原因作为工具结果交还给机器人转告，不让异常打断对话。"""

        async def _down(start_date: date, end_date: date) -> ServedReport:
            raise PrecursorFeishuError("读取飞书多维表失败：99991663")

        monkeypatch.setattr(service, "generate_report_with_records", _down)
        result = await tool.export_precursor_balance_sheet("2026-11", _ctx=CTX)
        assert result == {"error": "易制毒月度平衡表生成失败：读取飞书多维表失败：99991663"}
        assert files.calls == []

    async def test_bot_export_asks_before_reminding_any_signer(
        self, files: _FakeFiles, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """找机器人要当月报表不会顺带提醒签名人：发完表只追问，用户答「需要」才发。"""
        month = f"{date.today():%Y-%m}"
        _serve(monkeypatch, _unsigned(month))

        async def _must_not_send(*args: Any, **kwargs: Any) -> None:
            raise AssertionError("机器人发报表时不应自行触发签字提醒")

        monkeypatch.setattr(service, "send_sign_reminders", _must_not_send)
        monkeypatch.setattr(sign_notify, "send_sign_reminders", _must_not_send)
        result = await tool.export_precursor_balance_sheet(month, _ctx=CTX)
        assert result["sent"] is True
        assert result["sign_reminder"] == {"recipients": 1, "unsigned": 1, "unreachable": []}
        assert "请追问用户是否需要通知签字人签字" in result["note"]


class TestNegativeBalance:
    """平衡表里有负数时：文件照发，另发提示卡片告诉用户哪批有问题、是哪条流水的错。"""

    async def test_file_is_still_sent_and_a_warning_card_follows(
        self, files: _FakeFiles, cards: _FakeCards, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """有批次结存为负：Excel 照常发到会话，随后另发一张卡片写明哪批、负在哪、从哪条出库起转负。"""
        report, inbound, outbound = _overdrawn()
        _serve(monkeypatch, report, inbound=inbound, outbound=outbound)
        result = await tool.export_precursor_balance_sheet("2026年11月", _ctx=CTX)
        assert result["sent"] is True
        assert [name for _, _, name in files.calls] == ["易制毒平衡表-2026-11.xlsx"]
        ((chat_id, card),) = cards.calls
        assert chat_id == "oc_chat"
        assert card["header"]["title"]["content"] == "⚠️ 2026-11 易制毒平衡表数据异常"
        text = json.dumps(card, ensure_ascii=False)
        assert "丙酮（批号 H26112000 / 证号 *G35260503738660）" in text
        assert "本月结余（QC） -0.2吨" in text
        assert "从「2026-11-20 丙酮 QC 0.8吨」这条出库起结存转负" in text
        cause = (
            "到 2026-11-30 为止入库累计 1吨、出库累计 1.2吨，出库比入库多 0.2吨；"
            "从「2026-11-20 丙酮 QC 0.8吨」这条出库起结存转负——"
            "请核对这条出库的数量和日期，以及是否有入库漏登记"
        )
        assert result["data_issues"] == [
            {
                "month": "2026-11",
                "item": "丙酮（批号 H26112000 / 证号 *G35260503738660）",
                "negative": ["本月结余（QC） -0.2吨"],
                "causes": [cause],
            }
        ]
        assert "1 个批次出现负数" in result["note"]
        assert "已另发数据异常提示卡片" in result["note"]

    async def test_no_negative_numbers_means_no_warning_card(
        self, files: _FakeFiles, cards: _FakeCards, generated: list[tuple[date, date]]
    ) -> None:
        """表里没有负数：只发 Excel，不发提示卡片，结果里也没有 data_issues。"""
        result = await tool.export_precursor_balance_sheet("2026-11", _ctx=CTX)
        assert result["note"] == "Excel 已发送到当前会话"
        assert "data_issues" not in result
        assert cards.calls == []

    async def test_warning_card_failure_keeps_the_causes_in_the_result(
        self, files: _FakeFiles, cards: _FakeCards, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """提示卡片发不出去：Excel 不受影响，原因仍留在结果里让机器人转告，并说明卡片没发出去。"""
        cards.ok = False
        report, inbound, outbound = _overdrawn()
        _serve(monkeypatch, report, inbound=inbound, outbound=outbound)
        result = await tool.export_precursor_balance_sheet("2026-11", _ctx=CTX)
        assert result["sent"] is True and len(files.calls) == 1
        assert "2026-11-20 丙酮 QC 0.8吨" in result["data_issues"][0]["causes"][0]
        assert "提示卡片发送失败" in result["note"]
        assert "原样转告" in result["note"]

    async def test_missing_inbound_is_explained_on_the_card(
        self, files: _FakeFiles, cards: _FakeCards, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """入库表里找不到这批的入库：卡片里直说入库漏登记或出库批次填错。"""
        report, _, outbound = _overdrawn()
        _serve(monkeypatch, report, outbound=outbound)
        result = await tool.export_precursor_balance_sheet("2026-11", _ctx=CTX)
        assert result["sent"] is True
        assert "入库表里没有这批" in json.dumps(cards.calls[0][1], ensure_ascii=False)


class TestRouting:
    """机器人得知道什么时候用这个工具：工具表、提示词、场景提示三处都要到位。"""

    def test_tool_is_registered(self) -> None:
        """工具登记进机器人的工具表与函数表，模型才能调用到。"""
        assert query.TOOL_FUNCS["export_precursor_balance_sheet"] is (
            tool.export_precursor_balance_sheet
        )
        assert [schema["function"]["name"] for schema in query.TOOLS].count(
            "export_precursor_balance_sheet"
        ) == 1

    async def test_prompt_tells_the_model_when_to_use_it(self) -> None:
        """系统提示词写明：用户要易制毒平衡表/报表时调用它，月份换算成 YYYY-MM。"""
        prompt = await prompts.build_system_prompt("", "")
        rule = next(line for line in prompt.splitlines() if "export_precursor_balance_sheet" in line)
        assert "易制毒" in rule and "YYYY-MM" in rule and "自动发送到当前会话" in rule

    async def test_prompt_requires_telling_the_user_about_negative_data(self) -> None:
        """系统提示词要求：结果带 data_issues 时必须告诉用户哪批有问题，不能说成数据正常。"""
        prompt = await prompts.build_system_prompt("", "")
        rule = next(line for line in prompt.splitlines() if "export_precursor_balance_sheet" in line)
        assert "data_issues" in rule and "出现负数" in rule
        assert "不要说成数据正常" in rule and "不要自行编造或改写原因" in rule

    async def test_prompt_tells_the_model_to_ask_before_reminding(self) -> None:
        """系统提示词：有待签的地方时先追问，不自行发提醒；另有一个通知签字人的工具。"""
        prompt = await prompts.build_system_prompt("", "")
        export_rule = next(
            line for line in prompt.splitlines() if "export_precursor_balance_sheet" in line
        )
        assert "sign_reminder" in export_rule and "只追问，不要自行发送提醒" in export_rule
        remind_rule = next(
            line for line in prompt.splitlines() if "remind_precursor_signers" in line
        )
        assert "通知 / 提醒签字人" in remind_rule and "YYYY-MM" in remind_rule

    def test_remind_tool_is_registered(self) -> None:
        """通知签字人的工具也登记进机器人的工具表，模型才能调用到。"""
        assert query.TOOL_FUNCS["remind_precursor_signers"] is tool.remind_precursor_signers
        assert [schema["function"]["name"] for schema in query.TOOLS].count(
            "remind_precursor_signers"
        ) == 1

    @pytest.mark.parametrize("text", ["提醒一下11月平衡表的签字人", "通知易制毒平衡表的签字人去签字"])
    def test_scene_hint_routes_signer_reminder_requests(self, text: str) -> None:
        """要通知签字人的话给出场景提示，指向通知工具，而不是再去发一份平衡表文件。"""
        hint = gateway._scene_hint(text)
        assert hint is not None
        assert "remind_precursor_signers" in hint
        assert "export_precursor_balance_sheet" not in hint

    @pytest.mark.parametrize(
        "text",
        ["生成11月的易制毒平衡表", "把上月易制毒报表发我", "易制毒三表导出一下", "发一下 2026年11月 易制毒 平衡表"],
    )
    def test_scene_hint_routes_precursor_report_requests(self, text: str) -> None:
        """提到易制毒平衡表/报表的消息给出场景提示，指向这个工具。"""
        hint = gateway._scene_hint(text)
        assert hint is not None
        assert "export_precursor_balance_sheet" in hint

    def test_scene_hint_wins_over_the_picking_keyword(self) -> None:
        """「易制毒领料报表」里有「领料」二字：仍按报表处理，不能被带去走领料登记。"""
        hint = gateway._scene_hint("生成11月的易制毒领料报表")
        assert hint is not None
        assert "create_picking_draft" not in hint

    def test_other_scenes_are_untouched(self) -> None:
        """不相关的话不受影响：领料登记照旧给领料提示，闲聊没有提示。"""
        assert "create_picking_draft" in (gateway._scene_hint("领料 丙酮 5kg") or "")
        assert gateway._scene_hint("易制毒仓库在哪") is None
        assert gateway._scene_hint("今天天气怎么样") is None


class TestSignReminderFollowUp:
    """发完平衡表后什么情况追问「要不要通知签字人」。"""

    async def test_signers_without_a_person_column_do_not_trigger_the_question(
        self, files: _FakeFiles, cards: _FakeCards, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """待签的地方人员列没选人：通知不到，不追问，直接告诉用户人工跟进。"""
        _serve(monkeypatch, _unsigned("2026-11", keeper=Signoff(("张三",))))
        result = await tool.export_precursor_balance_sheet("2026-11", _ctx=CTX)
        assert result["sent"] is True
        assert "sign_reminder" not in result
        assert "1 处还没签字" in result["note"]
        assert "「人员」列没有选人" in result["note"]

    async def test_unsigned_places_with_nobody_selected_are_reported_not_asked(
        self, files: _FakeFiles, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """有没签的地方、但「人员」列一个人都没选：不追问（不知道该通知谁），如实说有几处没签、要先去选人。"""
        _serve(monkeypatch, _unsigned_lines("2026-11"))
        result = await tool.export_precursor_balance_sheet("2026-11", _ctx=CTX)
        assert result["sent"] is True
        assert "sign_reminder" not in result
        assert "2 处还没签字" in result["note"]
        assert "请先在飞书表的「仓管员人员 / 使用人人员 / 领料人人员」列选上人" in result["note"]

    async def test_fully_signed_table_asks_nothing(
        self, files: _FakeFiles, generated: list[tuple[date, date]]
    ) -> None:
        """表里没有待签的地方：不追问。"""
        result = await tool.export_precursor_balance_sheet("2026-11", _ctx=CTX)
        assert "sign_reminder" not in result
        assert result["note"] == "Excel 已发送到当前会话"


class TestRemindSigners:
    """用户答「需要」之后：通知那个月的签字人去签字。"""

    async def test_notifies_each_signer_and_reports_back(
        self, reminders: _FakeSender, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """重新读表后给还没签的仓管员发提醒，并告诉机器人通知了几个人、几处待签。"""
        _serve(monkeypatch, _unsigned("2026-11"))
        result = await tool.remind_precursor_signers("2026年11月", _ctx=CTX)
        assert result["sent"] is True
        assert result["recipients"] == 1 and result["unsigned"] == 1
        assert result["note"].startswith("已通知 1 位签名人，共 1 处待签字")
        assert [open_id for open_id, _ in reminders.calls] == ["ou_张三"]

    async def test_nothing_left_to_sign_sends_nothing(
        self, reminders: _FakeSender, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """要通知的那个月都已经签好：不发任何提醒，告诉机器人没有需要提醒的地方。"""
        _serve(monkeypatch, _report("2026-11"))
        result = await tool.remind_precursor_signers("2026-11", _ctx=CTX)
        assert result == {
            "sent": False,
            "month": "2026-11",
            "note": "2026-11 的平衡表没有需要提醒签字的地方（都已签好）",
        }
        assert reminders.calls == []

    async def test_signer_without_a_person_column_cannot_be_reached(
        self, reminders: _FakeSender, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """人员列没选人：通知不到，如实告诉机器人，别报成已通知。"""
        _serve(monkeypatch, _unsigned("2026-11", keeper=Signoff(("张三",))))
        result = await tool.remind_precursor_signers("2026-11", _ctx=CTX)
        assert result["sent"] is False and result["unreachable"] == ["张三"]
        assert "通知不到" in result["note"]
        assert reminders.calls == []

    async def test_unsigned_with_nobody_selected_says_why(
        self, reminders: _FakeSender, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """要通知，但没签的地方人员列没选人：不发，说清楚有几处没签、要先选人，而不是说成都签好了。"""
        _serve(monkeypatch, _unsigned_lines("2026-11"))
        result = await tool.remind_precursor_signers("2026-11", _ctx=CTX)
        assert result["sent"] is False and result["month"] == "2026-11"
        assert "2 处还没签字" in result["note"]
        assert "「人员」列没有选人" in result["note"]
        assert reminders.calls == []

    async def test_reading_failure_is_reported_not_raised(
        self, reminders: _FakeSender, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """读飞书失败：把原因交还给机器人转告，不让异常打断对话。"""

        async def _down(start_date: date, end_date: date) -> ServedReport:
            raise PrecursorFeishuError("读取飞书多维表失败：99991663")

        monkeypatch.setattr(service, "generate_report_with_records", _down)
        result = await tool.remind_precursor_signers("2026-11", _ctx=CTX)
        assert result == {"error": "通知签字人失败：读取飞书多维表失败：99991663"}


class TestWhoGetsReminded:
    """机器人只提醒「这次生成的那张月度平衡表里、需要签字且还没签的人」。"""

    async def test_only_people_with_an_unsigned_place_get_a_message(
        self, reminders: _FakeSender, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """该提醒：本期有入库的批次的仓管员、有出库的行的使用人和领料人，且都还没签。
        不提醒：本期没有入库的批次仓管员、已经签了的、没有出库量的行上选的人。"""
        report = replace(
            _report("2026-11"),
            balance_groups=(
                _batch(
                    "A",
                    has_inbound=True,
                    keeper=_person("仓管甲"),
                    lines=(_outbound_line("提炼工程一部", "0.5", user=_person("王五"), picker=_person("赵六")),),
                ),
                _batch("B", keeper=_person("仓管乙")),
                _batch(
                    "C",
                    has_inbound=True,
                    keeper=_person("仓管丙", signed=True),
                    lines=(_outbound_line("QC", "0.3", user=_person("钱七", signed=True), picker=_person("孙八")),),
                ),
                _batch(
                    "D",
                    lines=(BalanceLine("环保工程中心", None, None, None, "0", user_sign=_person("周九"), picker_sign=_person("吴十")),),
                ),
            ),
        )
        _serve(monkeypatch, report)
        result = await tool.remind_precursor_signers("2026-11", _ctx=CTX)
        assert result["sent"] is True
        assert result["recipients"] == 4 and result["unsigned"] == 4
        assert sorted(open_id for open_id, _ in reminders.calls) == sorted(
            ["ou_仓管甲", "ou_王五", "ou_赵六", "ou_孙八"]
        )

    async def test_each_card_lists_only_that_persons_own_places(
        self, reminders: _FakeSender, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """每个人收到的卡片只列自己要签的地方，不夹带别人的；卡片上写明是哪个月的表。"""
        report = replace(
            _report("2026-11"),
            balance_groups=(
                _batch(
                    "A",
                    has_inbound=True,
                    keeper=_person("仓管甲"),
                    lines=(_outbound_line("提炼工程一部", "0.5", user=_person("王五"), picker=_person("赵六")),),
                ),
                _batch(
                    "C",
                    has_inbound=True,
                    keeper=_person("仓管丙", signed=True),
                    lines=(_outbound_line("QC", "0.3", picker=_person("孙八")),),
                ),
            ),
        )
        _serve(monkeypatch, report)
        await tool.remind_precursor_signers("2026-11", _ctx=CTX)
        cards = {open_id: json.dumps(card, ensure_ascii=False) for open_id, card in reminders.calls}
        assert "仓管员签名" in cards["ou_仓管甲"] and "使用人签名" not in cards["ou_仓管甲"]
        assert "使用人签名" in cards["ou_王五"] and "提炼工程一部" in cards["ou_王五"]
        assert "领料人签名" in cards["ou_赵六"] and "仓管员签名" not in cards["ou_赵六"]
        assert "领料人签名" in cards["ou_孙八"] and "QC" in cards["ou_孙八"]
        assert "丙酮（批号 C）" in cards["ou_孙八"] and "批号 A" not in cards["ou_孙八"]
        assert all("2026-11" in text for text in cards.values())

    async def test_one_person_with_several_places_gets_one_card(
        self, reminders: _FakeSender, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """同一个人既是仓管员又是使用人：只收到一张卡片，两处都列在里面。"""
        report = replace(
            _report("2026-11"),
            balance_groups=(
                _batch(
                    "A",
                    has_inbound=True,
                    keeper=_person("王五"),
                    lines=(_outbound_line("提炼工程一部", "0.5", user=_person("王五")),),
                ),
            ),
        )
        _serve(monkeypatch, report)
        result = await tool.remind_precursor_signers("2026-11", _ctx=CTX)
        assert [open_id for open_id, _ in reminders.calls] == ["ou_王五"]
        card = json.dumps(reminders.calls[0][1], ensure_ascii=False)
        assert "仓管员签名" in card and "使用人签名" in card
        assert result["recipients"] == 1 and result["unsigned"] == 2

    async def test_people_in_another_months_table_are_not_reminded(
        self, reminders: _FakeSender, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """要的是 11 月的表：只提醒 11 月表里的人；反过来要 12 月的表，只提醒 12 月的人。"""
        november = _batch("A", has_inbound=True, keeper=_person("十一月仓管"))
        december = replace(_batch("B", has_inbound=True, keeper=_person("十二月仓管")), month="2026-12")
        _serve(
            monkeypatch,
            replace(
                _report("2026-11"),
                balance_groups=(november, december),
                balance_months=("2026-11", "2026-12"),
            ),
        )
        await tool.remind_precursor_signers("2026-11", _ctx=CTX)
        assert [open_id for open_id, _ in reminders.calls] == ["ou_十一月仓管"]
        reminders.calls.clear()
        await tool.remind_precursor_signers("2026-12", _ctx=CTX)
        assert [open_id for open_id, _ in reminders.calls] == ["ou_十二月仓管"]


class TestAnswer:
    """「需要 / 不需要」怎么认。"""

    @pytest.mark.parametrize(
        ("text", "expected"),
        [
            ("需要", True),
            (" 需要。", True),
            ("要", True),
            ("好的", True),
            ("不需要", False),
            ("不用", False),
            ("先不用", False),
            ("再发一份11月的", None),
            ("需要，11月的", None),
        ],
    )
    def test_only_a_bare_yes_or_no_counts_as_the_answer(
        self, text: str, expected: bool | None
    ) -> None:
        """只有干脆的「需要 / 不需要」算回答；带着别的内容的交给模型处理。"""
        assert tool.parse_sign_reminder_answer(text) == expected


class TestOffer:
    """追问记在谁名下、多久以内有效。"""

    def test_offer_is_only_good_for_the_very_next_message(self) -> None:
        """追问只对紧接着的下一条消息有效：取一次就作废，之后的「需要」不会被误当成回答。"""
        tool.remember_sign_reminder_offer("oc_chat", "ou_asker", "2026-11")
        assert tool.take_sign_reminder_offer("oc_chat", "ou_asker") == "2026-11"
        assert tool.take_sign_reminder_offer("oc_chat", "ou_asker") is None

    def test_offer_belongs_to_the_person_who_was_asked(self) -> None:
        """追问是问某个人的：别的会话或别人说「需要」不算。"""
        tool.remember_sign_reminder_offer("oc_chat", "ou_asker", "2026-11")
        assert tool.take_sign_reminder_offer("oc_chat", "ou_other") is None
        assert tool.take_sign_reminder_offer("oc_other", "ou_asker") is None
        assert tool.take_sign_reminder_offer("oc_chat", "ou_asker") == "2026-11"

    def test_stale_offer_is_ignored(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """隔了太久（超过半小时）才回的「需要」不再算回答。"""
        monkeypatch.setattr(tool, "SIGN_REMINDER_OFFER_TTL", -1.0)
        tool.remember_sign_reminder_offer("oc_chat", "ou_asker", "2026-11")
        assert tool.take_sign_reminder_offer("oc_chat", "ou_asker") is None


class _FakeRemind:
    """替身「通知签字人」：记下调用的月份和上下文，不真发。"""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any] | None]] = []

    async def __call__(
        self, month: str, *, _ctx: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        self.calls.append((month, _ctx))
        return {"sent": True, "note": "已通知 1 位签名人，共 1 处待签字"}


def _remind_stub(monkeypatch: pytest.MonkeyPatch) -> _FakeRemind:
    """把「通知签字人」换成替身并返回它。"""
    remind = _FakeRemind()
    monkeypatch.setattr(tool, "remind_precursor_signers", remind)
    return remind


class TestGatewayAnswer:
    """被问过「要不要通知签字人」之后：用户回「需要 / 不需要」由网关直接执行，不经过模型。"""

    @pytest.fixture
    def wired(self, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
        """网关这一轮要用的替身：发卡片、写会话历史、审计、运行参数。"""
        tool._sign_reminder_offers.clear()
        state: dict[str, Any] = {"sent": [], "histories": [], "audits": []}

        async def _send(
            *, chat_id: str, chat_type: str, open_id: str, card: dict[str, Any]
        ) -> None:
            state["sent"].append((chat_id, chat_type, open_id, card))

        @asynccontextmanager
        async def _db() -> AsyncIterator[None]:
            yield None

        async def _update_history(db: Any, session_id: Any, history: dict[str, Any]) -> None:
            state["histories"].append(history)

        async def _audit(**kwargs: Any) -> None:
            state["audits"].append(kwargs)

        monkeypatch.setattr(gateway, "_send_card_to", _send)
        monkeypatch.setattr(gateway, "_db_session", _db)
        monkeypatch.setattr(
            agent_repository, "update_session_history", _update_history
        )
        monkeypatch.setattr(gateway, "_record_gateway_audit", _audit)
        monkeypatch.setattr(
            gateway, "runtime_store", SimpleNamespace(get_value=lambda key: 20)
        )
        return state

    async def _answer(self, text: str, session: Any) -> bool:
        return await gateway._answer_sign_reminder_offer(
            chat_id="oc_chat",
            chat_type="p2p",
            open_id="ou_asker",
            text=text,
            started=time.monotonic(),
            session=session,
        )

    async def test_answering_yes_notifies_the_signers(
        self, wired: dict[str, Any], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """用户答「需要」：直接通知那个月的签字人，回复通知结果，这一轮也进会话历史。"""
        tool.remember_sign_reminder_offer("oc_chat", "ou_asker", "2026-11")
        remind = _FakeRemind()
        monkeypatch.setattr(tool, "remind_precursor_signers", remind)
        session = SimpleNamespace(
            id=uuid.uuid4(), history={"messages": [{"role": "user", "content": "发11月平衡表"}]}
        )
        assert await self._answer("需要", session) is True
        assert [(m, c) for m, c in remind.calls] == [
            (
                "2026-11",
                {"chat_id": "oc_chat", "open_id": "ou_asker", "session_id": str(session.id)},
            )
        ]
        assert [(c, t, o) for c, t, o, _ in wired["sent"]] == [("oc_chat", "p2p", "ou_asker")]
        assert "已通知 1 位签名人" in json.dumps(wired["sent"][0][3], ensure_ascii=False)
        (history,) = wired["histories"]
        assert history["messages"] == [
            {"role": "user", "content": "发11月平衡表"},
            {"role": "user", "content": "需要"},
            {"role": "assistant", "content": "已通知 1 位签名人，共 1 处待签字"},
        ]
        assert wired["audits"][0]["tool_name"] == "precursor_sign_reminder_answer"
        assert wired["audits"][0]["result_status"] == "ok"

    async def test_answering_no_just_closes_the_topic(
        self, wired: dict[str, Any], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """用户答「不需要」：不发提醒，回一句确认。"""
        tool.remember_sign_reminder_offer("oc_chat", "ou_asker", "2026-11")
        remind = _remind_stub(monkeypatch)
        session = SimpleNamespace(id=uuid.uuid4(), history={})
        assert await self._answer("不需要", session) is True
        assert remind.calls == []
        assert "这次不通知签字人签字" in json.dumps(wired["sent"][0][3], ensure_ascii=False)

    async def test_anything_else_goes_to_the_model_and_the_offer_is_spent(
        self, wired: dict[str, Any], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """用户没正面回答（换了话题）：追问作废交给模型；之后再冒出一句「需要」也不算回答。"""
        tool.remember_sign_reminder_offer("oc_chat", "ou_asker", "2026-11")
        remind = _remind_stub(monkeypatch)
        session = SimpleNamespace(id=uuid.uuid4(), history={})
        assert await self._answer("11月的现存量是多少", session) is False
        assert await self._answer("需要", session) is False
        assert remind.calls == [] and wired["sent"] == []

    async def test_without_an_offer_yes_is_not_an_answer(
        self, wired: dict[str, Any], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """没人被问过的时候，一句「需要」不算回答：照常交给模型。"""
        remind = _remind_stub(monkeypatch)
        session = SimpleNamespace(id=uuid.uuid4(), history={})
        assert await self._answer("需要", session) is False
        assert remind.calls == []
