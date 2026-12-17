"""仓储机器人的易制毒报表工具：听懂「某月」、生成与平台同一份平衡表 Excel、发回会话。

测试不碰飞书：读表（generate_report）与发文件（send_file_to_chat）都换成替身；
并验证工具已登记进机器人的工具表、提示词和场景提示都指向它。
"""

from __future__ import annotations

import io
from datetime import date, datetime, timedelta
from typing import Any

import pytest
from openpyxl import load_workbook

from app.core.time import APP_TZ
from app.modules.warehouse.agent import gateway, prompts
from app.modules.warehouse.agent.tools import precursor as tool
from app.modules.warehouse.agent.tools import query
from app.modules.warehouse.feishu import media
from app.modules.warehouse.precursor import service
from app.modules.warehouse.precursor.balance import (
    BalanceGroup,
    BalanceLine,
    PrecursorReport,
    Signoff,
)
from app.modules.warehouse.precursor.errors import PrecursorFeishuError

TODAY = date(2026, 12, 17)
CTX = {"chat_id": "oc_chat", "open_id": "ou_asker", "session_id": "s1"}


def _report(month: str, *, groups: int = 1, keeper: Signoff = Signoff()) -> PrecursorReport:
    """只有平衡表有内容的报表：``month`` 月有 ``groups`` 个丙酮批次。"""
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
                lines=(BalanceLine("提炼工程四部", "0.5", None, None, "0.5"),),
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


@pytest.fixture
def generated(monkeypatch: pytest.MonkeyPatch) -> list[tuple[date, date]]:
    """替换「读飞书生成」：按请求的月份回一份有一个批次的报表，并记下请求的时间段。"""
    calls: list[tuple[date, date]] = []

    async def _generate(start_date: date, end_date: date) -> PrecursorReport:
        calls.append((start_date, end_date))
        return _report(f"{start_date:%Y-%m}")

    monkeypatch.setattr(service, "generate_report", _generate)
    return calls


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

        async def _empty(start_date: date, end_date: date) -> PrecursorReport:
            return _report(f"{start_date:%Y-%m}", groups=0)

        monkeypatch.setattr(service, "generate_report", _empty)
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

        async def _down(start_date: date, end_date: date) -> PrecursorReport:
            raise PrecursorFeishuError("读取飞书多维表失败：99991663")

        monkeypatch.setattr(service, "generate_report", _down)
        result = await tool.export_precursor_balance_sheet("2026-11", _ctx=CTX)
        assert result == {"error": "易制毒月度平衡表生成失败：读取飞书多维表失败：99991663"}
        assert files.calls == []

    async def test_bot_export_does_not_remind_signers(
        self, files: _FakeFiles, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """找机器人要当月报表只发文件，不顺带提醒签名人（提醒只在平台上生成时发）。"""
        month = f"{date.today():%Y-%m}"

        async def _generate(start_date: date, end_date: date) -> PrecursorReport:
            return _report(f"{start_date:%Y-%m}", keeper=Signoff(("张三",), ("ou_张三",)))

        async def _must_not_send(*args: Any, **kwargs: Any) -> None:
            raise AssertionError("机器人发报表时不应触发签字提醒")

        monkeypatch.setattr(service, "generate_report", _generate)
        monkeypatch.setattr(service, "send_sign_reminders", _must_not_send)
        result = await tool.export_precursor_balance_sheet(month, _ctx=CTX)
        assert result["sent"] is True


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
