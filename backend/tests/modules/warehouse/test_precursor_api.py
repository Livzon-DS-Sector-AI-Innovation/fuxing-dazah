"""易制毒三表 HTTP 路由：按前端已保存的报表数据导出（POST /precursor/reports/export）、
生成当月平衡表后的签字提醒（GET /precursor/reports）。

这两条路由都不碰数据库和飞书：导出只排版，生成的读表与提醒的发送都换成替身；
测试只替换登录依赖。
"""

from __future__ import annotations

import io
from collections.abc import AsyncIterator
from datetime import date, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from openpyxl import load_workbook

from app.core.time import APP_TZ
from app.main import app
from app.modules.warehouse.feishu import notify_gate
from app.modules.warehouse.precursor import service
from app.modules.warehouse.precursor.balance import (
    BalanceGroup,
    BalanceLine,
    PrecursorReport,
    Signoff,
)
from app.platform.identity.deps import get_current_user
from app.platform.identity.models import User


@pytest.fixture
async def client() -> AsyncIterator[AsyncClient]:
    """已登录的测试 client：只替换登录依赖。"""
    async def _override_user() -> User:
        return User(name="测试用户", employee_no="EMP-PRECURSOR-TEST")

    app.dependency_overrides[get_current_user] = _override_user
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        yield ac
    app.dependency_overrides.clear()


@pytest.fixture
async def anonymous() -> AsyncIterator[AsyncClient]:
    """不替换任何依赖的 client：用于验证路由要求登录。"""
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        yield ac


def _saved_payload(**overrides: Any) -> dict[str, Any]:
    """一份前端保存后交回的最小报表数据（空表也能导出）。"""
    return {
        "start_date": "2026-11-01",
        "end_date": "2026-11-30",
        "period_label": "2026-11",
        "is_whole_month": True,
        "inbound_rows": [],
        "outbound_rows": [],
        "balance_groups": [],
        "stock_months": ["2026-11"],
        "stock_items": [],
        "warnings": [],
        "source_inbound_count": 0,
        "source_outbound_count": 0,
        "generated_at": "2026-12-16T11:41:01+08:00",
        **overrides,
    }


class TestExportSavedReport:
    async def test_post_saved_payload_returns_xlsx(self, client: AsyncClient) -> None:
        """POST 已保存的报表数据：返回 xlsx，文件名按时间段。"""
        resp = await client.post("/api/v1/warehouse/precursor/reports/export", json=_saved_payload())
        assert resp.status_code == 200
        assert resp.headers["content-type"].startswith(
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        )
        assert "filename*=UTF-8''" in resp.headers["content-disposition"]
        sheets = load_workbook(io.BytesIO(resp.content)).sheetnames
        assert sheets == ["入库表", "出库表", "平衡表", "现存量"]

    async def test_post_single_sheet(self, client: AsyncClient) -> None:
        """sheet=balance 时只导出平衡表一个 sheet。"""
        resp = await client.post(
            "/api/v1/warehouse/precursor/reports/export?sheet=balance", json=_saved_payload()
        )
        assert resp.status_code == 200
        assert load_workbook(io.BytesIO(resp.content)).sheetnames == ["平衡表"]

    async def test_balance_group_read_from_feishu_is_written_to_sheet(
        self, client: AsyncClient
    ) -> None:
        """前端交回的平衡表批次组（读自飞书月度平衡表）按手工表版式写进「平衡表」sheet。"""
        payload = _saved_payload(
            balance_months=["2026-11"],
            balance_groups=[
                {
                    "month": "2026-11",
                    "cert": "G35260385808448",
                    "cert_display": "G35260385808448",
                    "batch": "H26092001",
                    "name": "丙酮",
                    "display_name": "丙酮",
                    "grade": "CP级",
                    "unit": "吨",
                    "has_inbound": False,
                    "inbound_qty": None,
                    "inbound_date": None,
                    "opening": "6.08",
                    "lines": [
                        {
                            "dept": "提炼工程六部",
                            "qty": "6.08",
                            "date_from": "2026-11-03",
                            "date_to": "2026-11-14",
                            "date_text": "2026-11-03-2026-11-14",
                            "balance": "0",
                        }
                    ],
                    "closing": "0",
                    "negative": False,
                }
            ],
        )
        resp = await client.post(
            "/api/v1/warehouse/precursor/reports/export?sheet=balance", json=payload
        )
        assert resp.status_code == 200
        ws = load_workbook(io.BytesIO(resp.content))["平衡表"]
        assert [ws.cell(5, c).value for c in range(1, 16)] == [
            "G35260385808448", 6.08, "丙酮", "/", "/", "/", "/",
            "丙酮", 6.08, "吨", "提炼工程六部", None, None, "2026-11-03-2026-11-14", 0,
        ]

    async def test_platform_signatures_are_not_written_to_the_sheet(
        self, client: AsyncClient
    ) -> None:
        """页面上显示的签名人随数据交回来时照常导出，但不写进导出件（签名列留空供手签）；
        早先保存在浏览器里的数据还带着签字时间（平台已不再读），也照样接受。"""
        payload = _saved_payload(
            balance_months=["2026-11"],
            balance_groups=[
                {
                    "month": "2026-11",
                    "cert": "G35260503738660",
                    "cert_display": "*G35260503738660",
                    "batch": "H26112004",
                    "name": "丙酮",
                    "display_name": "丙酮",
                    "grade": "工业级",
                    "unit": "吨",
                    "has_inbound": True,
                    "inbound_qty": "8",
                    "inbound_date": "2026-11-20",
                    "opening": None,
                    "keeper_sign": {"names": ["张三", "李四"], "signed_at": "2026-11-20 08:50"},
                    "lines": [
                        {
                            "dept": "提炼工程四部",
                            "qty": "0.64",
                            "date_from": "2026-11-26",
                            "date_to": "2026-11-26",
                            "date_text": "2026-11-26",
                            "balance": "7.36",
                            "user_sign": {"names": ["王五"], "signed_at": "2026-11-26 14:20"},
                            "picker_sign": {"names": ["赵六"], "signed_at": None},
                        }
                    ],
                    "closing": "7.36",
                    "negative": False,
                }
            ],
        )
        resp = await client.post(
            "/api/v1/warehouse/precursor/reports/export?sheet=balance", json=payload
        )
        assert resp.status_code == 200
        ws = load_workbook(io.BytesIO(resp.content))["平衡表"]
        assert [ws.cell(5, c).value for c in (6, 12, 13)] == [None, None, None]
        assert ws.cell(5, 11).value == "提炼工程四部"

    async def test_requires_login(self, anonymous: AsyncClient) -> None:
        """未登录不能导出。"""
        resp = await anonymous.post("/api/v1/warehouse/precursor/reports/export", json=_saved_payload())
        assert resp.status_code == 401

    async def test_bad_quantity_is_422(self, client: AsyncClient) -> None:
        """数量不是数字：422 并说明原因，不是 500。"""
        resp = await client.post(
            "/api/v1/warehouse/precursor/reports/export",
            json=_saved_payload(stock_items=[{"name": "丙酮", "unit": "吨", "values": {"2026-11": "很多"}}]),
        )
        assert resp.status_code == 422
        assert "数量" in resp.text

    async def test_reversed_period_is_422(self, client: AsyncClient) -> None:
        """时间段起止颠倒：422。"""
        resp = await client.post(
            "/api/v1/warehouse/precursor/reports/export",
            json=_saved_payload(start_date="2026-11-30", end_date="2026-11-01"),
        )
        assert resp.status_code == 422
        assert "开始日期" in resp.text


def _report_of(month: str, user: Signoff) -> PrecursorReport:
    """``month`` 月的报表：一个丙酮批次，提炼工程四部出库一行（使用人签名取 ``user``）。"""
    year, number = (int(part) for part in month.split("-"))
    return PrecursorReport(
        start_date=date(year, number, 1),
        end_date=date(year, number, 28),
        inbound_rows=(),
        outbound_rows=(),
        balance_groups=(
            BalanceGroup(
                cert="G35260503738660",
                cert_display="*G35260503738660",
                batch="H26112004",
                name="丙酮",
                display_name="丙酮",
                grade="工业级",
                unit="吨",
                has_inbound=False,
                inbound_qty=None,
                inbound_date=None,
                opening="1",
                lines=(BalanceLine("提炼工程四部", "0.5", None, None, "0.5", user_sign=user),),
                closing="0.5",
                negative=False,
                month=month,
            ),
        ),
        stock_months=(month,),
        stock_items=(),
        warnings=(),
        source_inbound_count=0,
        source_outbound_count=0,
        generated_at=datetime(2026, 12, 17, 9, 0, tzinfo=APP_TZ),
        balance_months=(month,),
    )


class TestSignReminderOnGenerate:
    """GET /reports：生成的是当月平衡表时，响应之后提醒签名人；其余情况不提醒。"""

    @pytest.fixture
    def reminders(self, monkeypatch: pytest.MonkeyPatch) -> list[tuple[Any, UUID | None]]:
        """替换后台发送：记下 (提醒名单, 触发人)，不发出任何消息。"""
        calls: list[tuple[Any, UUID | None]] = []

        async def _send(plan: Any, *, user_id: UUID | None = None) -> None:
            calls.append((plan, user_id))

        monkeypatch.setattr(service, "send_sign_reminders", _send)
        monkeypatch.setattr(notify_gate, "_dry_run", False)
        return calls

    def _stub_generate(
        self, monkeypatch: pytest.MonkeyPatch, month: str, user: Signoff
    ) -> None:
        """替换「读飞书生成」：一律回 ``month`` 月的报表（不碰飞书）。"""

        async def _generate(start_date: date, end_date: date) -> PrecursorReport:
            return _report_of(month, user)

        monkeypatch.setattr(service, "generate_report", _generate)

    async def test_current_month_report_reminds_the_signers(
        self, client: AsyncClient, monkeypatch: pytest.MonkeyPatch, reminders: list[Any]
    ) -> None:
        """生成当月平衡表：响应里带提醒概要，并在响应之后按名单发出提醒（触发人 = 当前登录用户）。"""
        month = f"{date.today():%Y-%m}"
        user_id = uuid4()
        app.dependency_overrides[get_current_user] = lambda: User(id=user_id, name="仓管员")
        self._stub_generate(monkeypatch, month, Signoff(("王五",), ("ou_王五",)))

        resp = await client.get(
            "/api/v1/warehouse/precursor/reports",
            params={"start_date": f"{month}-01", "end_date": f"{month}-28"},
        )

        assert resp.status_code == 200
        assert resp.json()["data"]["sign_reminder"] == {
            "month": month,
            "recipients": 1,
            "unsigned": 1,
            "unreachable": [],
            "dry_run": False,
        }
        ((plan, sent_by),) = reminders
        assert plan.month == month
        assert [recipient.name for recipient in plan.recipients] == ["王五"]
        assert sent_by == user_id

    async def test_other_months_do_not_remind(
        self, client: AsyncClient, monkeypatch: pytest.MonkeyPatch, reminders: list[Any]
    ) -> None:
        """翻看往月的平衡表不打扰签名人：没有提醒概要，也不发提醒。"""
        last_month = f"{(date.today().replace(day=1) - timedelta(days=1)):%Y-%m}"
        self._stub_generate(monkeypatch, last_month, Signoff(("王五",), ("ou_王五",)))

        resp = await client.get(
            "/api/v1/warehouse/precursor/reports",
            params={"start_date": f"{last_month}-01", "end_date": f"{last_month}-28"},
        )

        assert resp.status_code == 200
        assert resp.json()["data"]["sign_reminder"] is None
        assert reminders == []

    async def test_nobody_to_remind_means_no_reminder(
        self, client: AsyncClient, monkeypatch: pytest.MonkeyPatch, reminders: list[Any]
    ) -> None:
        """当月平衡表但人员列还没选人（现状）：照常出表，没有提醒。"""
        month = f"{date.today():%Y-%m}"
        self._stub_generate(monkeypatch, month, Signoff())

        resp = await client.get(
            "/api/v1/warehouse/precursor/reports",
            params={"start_date": f"{month}-01", "end_date": f"{month}-28"},
        )

        assert resp.status_code == 200
        assert resp.json()["data"]["sign_reminder"] is None
        assert reminders == []

    async def test_saved_report_with_a_reminder_summary_still_exports(self, client: AsyncClient) -> None:
        """前端把带提醒概要的报表数据原样交回来导出：照常出 Excel，概要只是被忽略。"""
        payload = _saved_payload(
            sign_reminder={"month": "2026-11", "recipients": 2, "unsigned": 3, "unreachable": []}
        )
        resp = await client.post(
            "/api/v1/warehouse/precursor/reports/export?sheet=balance", json=payload
        )
        assert resp.status_code == 200
        assert load_workbook(io.BytesIO(resp.content)).sheetnames == ["平衡表"]
