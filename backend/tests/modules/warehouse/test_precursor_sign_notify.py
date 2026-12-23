"""易制毒月度平衡表签字提醒：谁要提醒、卡片长什么样、怎么发出去。

提醒是「平台上生成当月平衡表」之后，仓储机器人私信各签名人去飞书表里在线签字的动作。
测试不碰飞书也不碰数据库：发送、审计、会话都换成替身，只验证业务规则。
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import date, datetime
from typing import Any
from uuid import UUID

import pytest

from app.core.time import APP_TZ
from app.modules.warehouse.feishu import notification, notify_gate
from app.modules.warehouse.precursor import service, sign_notify
from app.modules.warehouse.precursor.balance import (
    BalanceGroup,
    BalanceLine,
    PrecursorReport,
    Signoff,
    build_report,
)
from app.modules.warehouse.precursor.balance_records import read_balance
from app.modules.warehouse.precursor.feishu_reader import ConfigView
from app.modules.warehouse.precursor.sign_notify import (
    SignItem,
    SignRecipient,
    SignReminderPlan,
)
from app.platform.audit import service as audit_service

TODAY = date(2026, 12, 17)
TABLE_URL = "https://example.feishu.cn/base/app?table=tblBAL"
BATCH = "丙酮（批号 H26112004）"
NOVEMBER = (date(2026, 11, 1), date(2026, 11, 30))
HCL = frozenset({"盐酸"})


def _formula_brought(*names: str) -> dict[str, list[dict[str, str]]]:
    """平衡表的人员列是公式从出入库表带出来时，飞书接口给的形态：{"users": [...]}。"""
    return {"users": [{"id": f"ou_{name}", "name": name} for name in names]}


def _hcl_row(record_id: str, **persons: Any) -> dict[str, Any]:
    """2026-11 平衡表的一行：工业级盐酸 10207-261103 当月入库，提炼工程二部领过料；人员列全由公式带出。"""

    def seg(text: str) -> list[dict[str, str]]:
        """公式列在飞书接口里的形态：文本片段数组。"""
        return [{"text": text, "type": "text"}]

    fields: dict[str, Any] = {
        "月份": "2026-11",
        "序": seg("3020261106"),
        "组内序": seg("99999|017|提炼工程二部"),
        "首行": 1,
        "本月入库": 1,
        "证号": seg("G35260454655756"),
        "备案证号": "*G35260454655756",
        "批号": seg("10207-261103"),
        "批次": seg("G35260454655756|10207-261103"),
        "物料名称": seg("盐酸"),
        "品名": seg("盐酸"),
        "级别": seg("工业级"),
        "入库单位": seg("吨"),
        "上月转存": seg("/"),
        "入库数量": seg("30.38"),
        "入库时间": seg("2026-11-06"),
        "领料部门": "提炼工程二部",
        "出库单位": seg("吨"),
        "出库数量": seg("23.545"),
        "出库时间": seg("2026-11-06"),
        "本月结余": seg("6.835"),
    }
    fields.update(persons)
    return {"record_id": record_id, "fields": fields}


def _signed(*names: str, signed: bool = False) -> Signoff:
    """一处签名：人员列选了 names（open_id 为 ou_姓名）；signed = 签字列里已有签名图片。"""
    return Signoff(tuple(names), tuple(f"ou_{name}" for name in names), signed)


def _on_row(record_id: str, *names: str) -> Signoff:
    """一处落在飞书平衡表某一行上的签名：人员列选了 names，记下这一行的 record_id。"""
    return Signoff(
        tuple(names),
        tuple(f"ou_{name}" for name in names),
        False,
        (record_id,) * len(names),
    )


def _group(
    month: str,
    lines: dict[str, tuple[str | None, Signoff, Signoff]] | None = None,
    *,
    has_inbound: bool = False,
    keeper: Signoff | None = None,
) -> BalanceGroup:
    """一个丙酮批次组；lines = {部门: (出库数量, 使用人签名, 领料人签名)}，缺省没有出库行。"""
    outbound = lines or {}
    return BalanceGroup(
        cert="G35260503738660",
        cert_display="*G35260503738660",
        batch="H26112004",
        name="丙酮",
        display_name="丙酮",
        grade="工业级",
        unit="吨",
        has_inbound=has_inbound,
        inbound_qty="8" if has_inbound else None,
        inbound_date="2026-12-20" if has_inbound else None,
        opening="0",
        lines=tuple(
            BalanceLine(
                dept=dept,
                qty=qty,
                date_from="2026-12-05",
                date_to="2026-12-05",
                balance="0",
                user_sign=user,
                picker_sign=picker,
            )
            for dept, (qty, user, picker) in outbound.items()
        ),
        closing="0",
        negative=False,
        month=month,
        keeper_sign=keeper if keeper is not None else Signoff(),
    )


def _report(*groups: BalanceGroup) -> PrecursorReport:
    """只有平衡表有内容的报表（提醒只看平衡表）。"""
    return PrecursorReport(
        start_date=date(2026, 12, 1),
        end_date=date(2026, 12, 31),
        inbound_rows=(),
        outbound_rows=(),
        balance_groups=groups,
        stock_months=(),
        stock_items=(),
        warnings=(),
        source_inbound_count=0,
        source_outbound_count=0,
        generated_at=datetime(2026, 12, 17, 9, 0, tzinfo=APP_TZ),
        balance_months=tuple(dict.fromkeys(group.month for group in groups)),
    )


class _FakeSender:
    """替身发送：记下 (open_id, 卡片)，不发出任何消息。

    fail_for 里的人抛错（飞书接口异常），reject_for 里的人回 None（飞书拒收）。
    """

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.fail_for: set[str] = set()
        self.reject_for: set[str] = set()

    async def __call__(self, open_id: str, card: dict[str, Any]) -> str | None:
        self.calls.append((open_id, card))
        if open_id in self.fail_for:
            raise RuntimeError("feishu down")
        return None if open_id in self.reject_for else f"om_{len(self.calls)}"


class _FakeSession:
    def __init__(self) -> None:
        self.commits = 0

    async def commit(self) -> None:
        self.commits += 1


@pytest.fixture
def sender(monkeypatch: pytest.MonkeyPatch) -> _FakeSender:
    """把飞书发送换成替身（总闸显式设为真发，不依赖环境变量）。"""
    fake = _FakeSender()
    monkeypatch.setattr(notification, "send_card_to_user", fake)
    monkeypatch.setattr(notify_gate, "_dry_run", False)
    return fake


@pytest.fixture
def audit(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """把审计写入和数据库会话换成替身，记下审计参数。"""
    records: list[dict[str, Any]] = []

    async def _record(session: Any, **kwargs: Any) -> None:
        records.append(kwargs)

    @asynccontextmanager
    async def _session() -> AsyncIterator[_FakeSession]:
        yield _FakeSession()

    monkeypatch.setattr(audit_service, "record_audit_log", _record)
    monkeypatch.setattr(sign_notify, "_open_session", _session)
    return records


class TestPlan:
    """提醒名单（纯规则）：谁要被提醒、哪些地方不用提醒。"""

    def test_persons_brought_in_by_a_formula_are_reminded(self) -> None:
        """平衡表的人员列改成公式、跟着出入库表带人（没人在平衡表里手工选）：入库表选了仓管员、
        出库表选了使用人和领料人，生成当月平衡表后机器人照样知道提醒谁，卡片也直达要签的那一行。"""
        row = _hcl_row(
            "recHcl",
            仓管员人员=_formula_brought("张三"),
            使用人人员=_formula_brought("王五"),
            领料人人员=_formula_brought("赵六"),
        )
        balance = read_balance([row], *NOVEMBER, HCL)
        report = build_report([], [], *NOVEMBER, HCL, balance)
        plan = sign_notify.plan_sign_reminders(report, date(2026, 11, 10))
        assert plan is not None
        batch = "盐酸（批号 10207-261103）"
        assert plan.recipients == (
            SignRecipient("ou_张三", "张三", (SignItem("keeper", batch, "recHcl"),)),
            SignRecipient("ou_王五", "王五", (SignItem("user", f"{batch}·提炼工程二部", "recHcl"),)),
            SignRecipient("ou_赵六", "赵六", (SignItem("picker", f"{batch}·提炼工程二部", "recHcl"),)),
        )
        assert plan.unreachable == ()

    def test_users_and_pickers_of_each_outbound_line_are_reminded(self) -> None:
        """有出库的行：使用人、领料人各提醒一次，卡片上写明是哪个批次、哪个部门。"""
        report = _report(
            _group(
                "2026-12",
                {
                    "提炼工程四部": ("0.64", _signed("王五"), _signed("赵六")),
                    "提炼工程二部": (None, _signed("钱七"), _signed("孙八")),
                },
            )
        )
        plan = sign_notify.plan_sign_reminders(report, TODAY)
        assert plan is not None
        assert plan.month == "2026-12"
        assert plan.recipients == (
            SignRecipient("ou_王五", "王五", (SignItem("user", f"{BATCH}·提炼工程四部"),)),
            SignRecipient("ou_赵六", "赵六", (SignItem("picker", f"{BATCH}·提炼工程四部"),)),
        )
        assert plan.unreachable == ()
        assert plan.unsigned == 2

    def test_line_without_outbound_needs_no_signature(self) -> None:
        """没出库的行（数量为 /）没人要签：行上选了人也不提醒。"""
        report = _report(_group("2026-12", {"提炼工程二部": (None, _signed("钱七"), _signed("孙八"))}))
        assert sign_notify.plan_sign_reminders(report, TODAY) is None

    def test_keeper_is_reminded_only_when_the_batch_has_inbound(self) -> None:
        """仓管员签的是入库：本期有入库的批次才提醒仓管员，沿用上月结存的批次不用签。"""
        report = _report(
            _group("2026-12", has_inbound=True, keeper=_signed("张三")),
            _group("2026-12", has_inbound=False, keeper=_signed("李四")),
        )
        plan = sign_notify.plan_sign_reminders(report, TODAY)
        assert plan is not None
        assert plan.recipients == (SignRecipient("ou_张三", "张三", (SignItem("keeper", BATCH),)),)

    def test_same_person_signing_in_several_places_gets_one_card(self) -> None:
        """同一个人在多处要签（既是使用人又是领料人、跨行）：合成一个条目，只发一张卡片。"""
        report = _report(
            _group(
                "2026-12",
                {
                    "提炼工程四部": ("0.64", _signed("王五"), _signed("王五")),
                    "提炼工程二部": ("1.2", _signed("王五"), Signoff()),
                },
            )
        )
        plan = sign_notify.plan_sign_reminders(report, TODAY)
        assert plan is not None
        (recipient,) = plan.recipients
        assert recipient.name == "王五"
        assert recipient.items == (
            SignItem("user", f"{BATCH}·提炼工程四部"),
            SignItem("picker", f"{BATCH}·提炼工程四部"),
            SignItem("user", f"{BATCH}·提炼工程二部"),
        )
        assert plan.unsigned == 3

    def test_place_with_a_signature_image_is_skipped(self) -> None:
        """签字列里已经签了名的这一处不再提醒；这个人的其它待签处照常提醒。"""
        report = _report(
            _group(
                "2026-12",
                {
                    "提炼工程四部": ("0.64", _signed("王五", signed=True), _signed("赵六")),
                    "提炼工程二部": ("1.2", _signed("王五"), Signoff()),
                },
            )
        )
        plan = sign_notify.plan_sign_reminders(report, TODAY)
        assert plan is not None
        assert [(recipient.name, recipient.items) for recipient in plan.recipients] == [
            ("赵六", (SignItem("picker", f"{BATCH}·提炼工程四部"),)),
            ("王五", (SignItem("user", f"{BATCH}·提炼工程二部"),)),
        ]

    def test_everything_signed_means_no_plan(self) -> None:
        """各处都签过名图片：不提醒任何人，也没有名单。"""
        report = _report(
            _group(
                "2026-12",
                {"提炼工程四部": ("0.64", _signed("王五", signed=True), _signed("赵六", signed=True))},
                has_inbound=True,
                keeper=_signed("张三", signed=True),
            )
        )
        assert sign_notify.plan_sign_reminders(report, TODAY) is None

    def test_only_the_current_month_is_reminded(self) -> None:
        """翻看往月的平衡表不提醒；时间段里跨到当月的，只提醒当月的批次。"""
        november = _group("2026-11", {"提炼工程四部": ("0.64", _signed("王五"), Signoff())})
        december = _group("2026-12", {"提炼工程四部": ("0.64", _signed("赵六"), Signoff())})
        assert sign_notify.plan_sign_reminders(_report(november), TODAY) is None
        plan = sign_notify.plan_sign_reminders(_report(november, december), TODAY)
        assert plan is not None
        assert [recipient.name for recipient in plan.recipients] == ["赵六"]

    def test_month_defaults_to_today(self) -> None:
        """不指定生成日时按系统当天算「当月」。"""
        today = date.today()
        month = f"{today:%Y-%m}"
        report = _report(_group(month, {"提炼工程四部": ("0.64", _signed("王五"), Signoff())}))
        plan = sign_notify.plan_sign_reminders(report)
        assert plan is not None
        assert plan.month == month

    def test_people_without_open_id_are_listed_as_unreachable(self) -> None:
        """人员列是手填文本（没有 open_id）：发不到，列进 unreachable 让页面上看得到。"""
        report = _report(
            _group(
                "2026-12",
                {
                    "提炼工程四部": ("0.64", Signoff(("王五",)), Signoff(("孙八",))),
                    "提炼工程二部": ("1.2", Signoff(("王五",)), _signed("赵六")),
                },
            )
        )
        plan = sign_notify.plan_sign_reminders(report, TODAY)
        assert plan is not None
        assert [recipient.name for recipient in plan.recipients] == ["赵六"]
        assert plan.unreachable == ("王五", "孙八")
        assert plan.unsigned == 4

    def test_group_without_a_batch_number_falls_back_to_the_certificate(self) -> None:
        """批次没有批号时卡片上用备案证号指明是哪一批。"""
        group = _group("2026-12", {"提炼工程四部": ("0.64", _signed("王五"), Signoff())})
        report = _report(replace(group, batch="", display_name="", name="丙酮"))
        plan = sign_notify.plan_sign_reminders(report, TODAY)
        assert plan is not None
        (recipient,) = plan.recipients
        assert recipient.items[0].label == "丙酮（*G35260503738660）·提炼工程四部"

    def test_each_place_carries_the_row_to_sign(self) -> None:
        """每一处待签带上这个人要签的那一行的 record_id：仓管员一处一行，使用人 / 领料人逐行。"""
        report = _report(
            _group(
                "2026-12",
                {
                    "提炼工程四部": ("0.64", _on_row("recA", "王五"), _on_row("recA", "赵六")),
                    "提炼工程二部": ("1.2", _on_row("recB", "王五"), Signoff()),
                },
                has_inbound=True,
                keeper=_on_row("recHead", "张三"),
            )
        )
        plan = sign_notify.plan_sign_reminders(report, TODAY)
        assert plan is not None
        assert plan.recipients == (
            SignRecipient("ou_张三", "张三", (SignItem("keeper", BATCH, "recHead"),)),
            SignRecipient(
                "ou_王五",
                "王五",
                (
                    SignItem("user", f"{BATCH}·提炼工程四部", "recA"),
                    SignItem("user", f"{BATCH}·提炼工程二部", "recB"),
                ),
            ),
            SignRecipient(
                "ou_赵六", "赵六", (SignItem("picker", f"{BATCH}·提炼工程四部", "recA"),)
            ),
        )
        assert plan.unsigned == 4

    def test_two_rows_with_the_same_label_are_two_places(self) -> None:
        """两行要签的内容看着一样（同品名同批号、不同备案证号）：是两行就列两处，各直达各的行。"""
        first = _group("2026-12", {"提炼工程四部": ("0.64", _on_row("recA", "王五"), Signoff())})
        second = replace(
            first,
            cert="G35260503738661",
            lines=(replace(first.lines[0], user_sign=_on_row("recB", "王五")),),
        )
        plan = sign_notify.plan_sign_reminders(_report(first, second), TODAY)
        assert plan is not None
        (recipient,) = plan.recipients
        assert [item.record_id for item in recipient.items] == ["recA", "recB"]
        assert plan.unsigned == 2


class TestCard:
    """提醒卡片：让收件人一眼看出要签哪里、点哪里去签。"""

    def _recipient(self) -> SignRecipient:
        return SignRecipient(
            "ou_zhang",
            "张三",
            (
                SignItem("picker", f"{BATCH}·提炼工程二部"),
                SignItem("keeper", BATCH),
                SignItem("user", f"{BATCH}·提炼工程四部"),
            ),
        )

    def _markdowns(self, card: dict[str, Any]) -> list[str]:
        return [
            element["content"]
            for element in card["body"]["elements"]
            if element["tag"] == "markdown"
        ]

    def test_card_lists_places_by_role_with_the_table_link(self) -> None:
        """卡片按仓管员 / 使用人 / 领料人分组列出待签处，并带去签字的表链接。"""
        card = sign_notify.build_sign_reminder_card(self._recipient(), "2026-12", TABLE_URL)
        assert card["header"]["title"]["content"] == "📝 2026-12 易制毒月度平衡表待签字"
        assert card["header"]["template"] == "orange"
        intro, places, link = self._markdowns(card)
        assert intro == "张三 你好，2026-12 易制毒月度平衡表已生成，请在飞书多维表里完成在线签字："
        assert places == (
            f"**仓管员签名**\n• {BATCH}\n\n"
            f"**使用人签名**\n• {BATCH}·提炼工程四部\n\n"
            f"**领料人签名**\n• {BATCH}·提炼工程二部"
        )
        assert link == f"[📋 打开月度平衡表去签字]({TABLE_URL})"

    def test_long_lists_are_capped(self) -> None:
        """要签的地方很多时卡片只列前 20 处，其余报个数（卡片内容有长度上限）。"""
        items = tuple(
            SignItem("user", f"{BATCH}·车间{i}") for i in range(sign_notify.CARD_ITEM_LIMIT + 5)
        )
        card = sign_notify.build_sign_reminder_card(
            SignRecipient("ou_w", "王五", items), "2026-12", TABLE_URL
        )
        places = self._markdowns(card)[1]
        assert places.count("• ") == sign_notify.CARD_ITEM_LIMIT
        assert places.endswith("……另有 5 处，请到表里查看")

    def test_card_without_a_table_link_still_lists_the_places(self) -> None:
        """表链接拿不到时卡片照常列出待签处，只是没有跳转。"""
        card = sign_notify.build_sign_reminder_card(self._recipient(), "2026-12", "")
        assert len(self._markdowns(card)) == 2
        assert "打开月度平衡表" not in str(card)

    def test_each_place_links_straight_to_its_row(self) -> None:
        """卡片上每一处都是直达要签那一行的链接（表链接带 record 参数），开头点明可以点。"""
        recipient = SignRecipient(
            "ou_w",
            "王五",
            (
                SignItem("user", f"{BATCH}·提炼工程四部", "recAbc123"),
                SignItem("picker", f"{BATCH}·提炼工程二部", "recX9"),
            ),
        )
        card = sign_notify.build_sign_reminder_card(recipient, "2026-12", TABLE_URL)
        intro, places, link = self._markdowns(card)
        assert intro == (
            "王五 你好，2026-12 易制毒月度平衡表已生成，点下面每一处可直接打开要签的那一行，"
            "请在飞书多维表里完成在线签字："
        )
        assert places == (
            f"**使用人签名**\n• [{BATCH}·提炼工程四部]({TABLE_URL}&record=recAbc123)\n\n"
            f"**领料人签名**\n• [{BATCH}·提炼工程二部]({TABLE_URL}&record=recX9)"
        )
        assert link == f"[📋 打开月度平衡表去签字]({TABLE_URL})"

    def test_place_without_a_row_is_listed_as_plain_text(self) -> None:
        """拿不到行 id 的那一处只列文字、不出坏链接；同一张卡片里能定位的照常是链接。"""
        recipient = SignRecipient(
            "ou_w",
            "王五",
            (
                SignItem("user", f"{BATCH}·提炼工程四部", "recA"),
                SignItem("picker", f"{BATCH}·提炼工程二部"),
            ),
        )
        places = self._markdowns(
            sign_notify.build_sign_reminder_card(recipient, "2026-12", TABLE_URL)
        )[1]
        assert places == (
            f"**使用人签名**\n• [{BATCH}·提炼工程四部]({TABLE_URL}&record=recA)\n\n"
            f"**领料人签名**\n• {BATCH}·提炼工程二部"
        )

    def test_no_table_link_means_no_row_links_either(self) -> None:
        """表链接拿不到时，有行 id 也不出链接（行链接是在表链接上拼出来的），也不提示可以点。"""
        recipient = SignRecipient("ou_w", "王五", (SignItem("user", BATCH, "recA"),))
        intro, places = self._markdowns(
            sign_notify.build_sign_reminder_card(recipient, "2026-12", "")
        )
        assert intro.endswith("已生成，请在飞书多维表里完成在线签字：")
        assert places == f"**使用人签名**\n• {BATCH}"

    def test_record_id_that_cannot_go_into_a_link_is_ignored(self) -> None:
        """行 id 的形态不像飞书记录 id（带空格、括号等）时只列文字：宁可不能直达，也不出坏链接。"""
        recipient = SignRecipient("ou_w", "王五", (SignItem("user", BATCH, "rec A)x"),))
        places = self._markdowns(
            sign_notify.build_sign_reminder_card(recipient, "2026-12", TABLE_URL)
        )[1]
        assert places == f"**使用人签名**\n• {BATCH}"

    def test_brackets_in_a_label_do_not_break_the_link(self) -> None:
        """批次名里带方括号（会拆坏链接语法）：换成全角后链接仍然指向那一行。"""
        label = "丙酮[工业级]（批号 H26112004）·提炼工程四部"
        recipient = SignRecipient("ou_w", "王五", (SignItem("user", label, "recA"),))
        places = self._markdowns(
            sign_notify.build_sign_reminder_card(recipient, "2026-12", TABLE_URL)
        )[1]
        assert places == (
            f"**使用人签名**\n• [丙酮［工业级］（批号 H26112004）·提炼工程四部]({TABLE_URL}&record=recA)"
        )


class TestDeliver:
    """发提醒：一人一张私聊卡片，受通知总闸管，发完留审计。"""

    def _plan(self) -> SignReminderPlan:
        return SignReminderPlan(
            month="2026-12",
            recipients=(
                SignRecipient("ou_zhang", "张三", (SignItem("keeper", BATCH),)),
                SignRecipient("ou_li", "李四", (SignItem("user", f"{BATCH}·提炼工程四部"),)),
            ),
            unreachable=("孙八",),
            unsigned=3,
        )

    async def test_each_person_gets_one_private_card(
        self, sender: _FakeSender, audit: list[dict[str, Any]]
    ) -> None:
        """名单上每人收到一张发给自己 open_id 的卡片，内容是 TA 自己要签的地方。"""
        summary = await sign_notify.deliver_sign_reminders(
            self._plan(), table_url=TABLE_URL, user_id=UUID(int=7)
        )
        assert [open_id for open_id, _ in sender.calls] == ["ou_zhang", "ou_li"]
        assert "• " + BATCH in str(sender.calls[0][1])
        assert f"{BATCH}·提炼工程四部" in str(sender.calls[1][1])
        assert summary == sign_notify.SendSummary(
            month="2026-12",
            sent=("张三", "李四"),
            failed=(),
            unreachable=("孙八",),
            unsigned=3,
            dry_run=False,
        )

    async def test_sent_card_links_straight_to_the_row_to_sign(
        self, sender: _FakeSender, audit: list[dict[str, Any]]
    ) -> None:
        """发出去的卡片里，这一处是指向要签那一行的直达链接，不只是整张表的入口。"""
        plan = SignReminderPlan(
            month="2026-12",
            recipients=(
                SignRecipient("ou_zhang", "张三", (SignItem("keeper", BATCH, "recHead"),)),
            ),
            unreachable=(),
            unsigned=1,
        )
        await sign_notify.deliver_sign_reminders(plan, table_url=TABLE_URL)
        ((_, card),) = sender.calls
        assert f"[{BATCH}]({TABLE_URL}&record=recHead)" in str(card)

    async def test_one_person_failing_does_not_stop_the_others(
        self, sender: _FakeSender, audit: list[dict[str, Any]]
    ) -> None:
        """一个人发失败（飞书报错）不影响其他人；失败的记进 failed。"""
        sender.fail_for = {"ou_zhang"}
        summary = await sign_notify.deliver_sign_reminders(self._plan(), table_url=TABLE_URL)
        assert summary.sent == ("李四",)
        assert summary.failed == ("张三",)
        assert len(sender.calls) == 2

    async def test_sender_returning_nothing_counts_as_failed(
        self, sender: _FakeSender, audit: list[dict[str, Any]]
    ) -> None:
        """发送接口回 None（飞书拒收）算失败，不抛异常。"""
        sender.reject_for = {"ou_zhang", "ou_li"}
        summary = await sign_notify.deliver_sign_reminders(self._plan(), table_url=TABLE_URL)
        assert summary.failed == ("张三", "李四")
        assert summary.sent == ()

    async def test_sending_follows_the_notify_gate(
        self, sender: _FakeSender, audit: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """调用发送时不绕过总闸（不显式传 dry_run）：演练模式下由总闸自己静默。"""
        await sign_notify.deliver_sign_reminders(self._plan(), table_url=TABLE_URL)
        monkeypatch.setattr(notify_gate, "_dry_run", True)
        summary = await sign_notify.deliver_sign_reminders(self._plan(), table_url=TABLE_URL)
        assert summary.dry_run is True

    async def test_result_is_audited(
        self, sender: _FakeSender, audit: list[dict[str, Any]]
    ) -> None:
        """发完留一条审计：谁触发的、哪个月、提醒了谁、谁没发到。"""
        user_id = UUID(int=7)
        await sign_notify.deliver_sign_reminders(self._plan(), table_url=TABLE_URL, user_id=user_id)
        (record,) = audit
        assert record["action"] == "warehouse.precursor.sign_remind"
        assert record["user_id"] == user_id
        assert record["resource_type"] == "warehouse_precursor_balance"
        assert record["extra"] == {
            "month": "2026-12",
            "sent": ["张三", "李四"],
            "failed": [],
            "unreachable": ["孙八"],
            "unsigned": 3,
            "dry_run": False,
        }

    async def test_audit_failure_does_not_break_the_reminders(
        self, sender: _FakeSender, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """审计写不进去（数据库故障）只记日志，提醒照发、不抛异常。"""

        @asynccontextmanager
        async def _broken() -> AsyncIterator[None]:
            raise RuntimeError("db down")
            yield

        monkeypatch.setattr(sign_notify, "_open_session", _broken)
        monkeypatch.setattr(sign_notify, "balance_table_url", lambda: TABLE_URL)
        summary = await sign_notify.send_sign_reminders(self._plan())
        assert summary.sent == ("张三", "李四")

    async def test_background_entry_never_raises(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """后台任务入口兜底：表链接都算不出来时也不把异常抛进后台。"""

        def _boom() -> str:
            raise RuntimeError("config down")

        monkeypatch.setattr(sign_notify, "balance_table_url", _boom)
        summary = await sign_notify.send_sign_reminders(self._plan())
        assert summary.sent == ()
        assert summary.failed == ("张三", "李四")


class TestTableUrl:
    def test_url_points_at_the_configured_balance_table(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """卡片里的链接打开的就是运行参数里配置的那张月度平衡表。"""
        from app.modules.warehouse.precursor import feishu_reader

        monkeypatch.setattr(
            feishu_reader,
            "resolve_config",
            lambda: ConfigView(
                configured=True,
                missing=(),
                base_token_masked=None,
                inbound=None,
                outbound=None,
                balance=feishu_reader.TableRef("app", "tblBAL"),
                material_names=(),
            ),
        )
        assert sign_notify.balance_table_url() == "https://j0eukrlohu.feishu.cn/base/app?table=tblBAL"

    def test_no_balance_table_means_no_link(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """平衡表坐标没配置：返回空串，卡片不带链接（生成这一步本来就会先报配置错误）。"""
        from app.modules.warehouse.precursor import feishu_reader

        monkeypatch.setattr(
            feishu_reader,
            "resolve_config",
            lambda: ConfigView(True, (), None, None, None, None, ()),
        )
        assert sign_notify.balance_table_url() == ""


class TestServiceWrappers:
    """service 层给接口 / 后台任务用的三个入口。"""

    def test_summary_shows_counts_and_names_but_never_open_ids(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """接口回给页面的是人数、处数和发不到的人名；open_id 不出后端。"""
        monkeypatch.setattr(notify_gate, "_dry_run", False)
        plan = SignReminderPlan(
            "2026-12", (SignRecipient("ou_zhang", "张三", (SignItem("keeper", BATCH),)),), ("孙八",), 2
        )
        summary = service.sign_reminder_summary(plan).model_dump()
        assert summary == {
            "month": "2026-12",
            "recipients": 1,
            "unsigned": 2,
            "unreachable": ["孙八"],
            "dry_run": False,
        }

    async def test_send_delegates_with_the_triggering_user(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """后台发送带着触发人生成报表的用户 id（审计里记是谁触发的）。"""
        calls: list[tuple[Any, UUID | None]] = []

        async def _record(plan: SignReminderPlan, *, user_id: UUID | None = None) -> None:
            calls.append((plan, user_id))

        monkeypatch.setattr(sign_notify, "send_sign_reminders", _record)
        plan = SignReminderPlan("2026-12", (), (), 0)
        await service.send_sign_reminders(plan, user_id=UUID(int=7))
        assert calls == [(plan, UUID(int=7))]
