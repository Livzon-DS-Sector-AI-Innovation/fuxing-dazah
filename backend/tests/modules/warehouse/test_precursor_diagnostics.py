"""月度平衡表出现负数时的原因排查：各种出错方式各对应哪句提示。

只验证业务口径，不碰飞书：平衡表批次组和入库 / 出库流水直接按归一化后的结构构造。
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Any, Literal

from app.core.time import APP_TZ
from app.modules.warehouse.precursor.balance import (
    BalanceGroup,
    BalanceLine,
    PrecursorReport,
)
from app.modules.warehouse.precursor.diagnostics import (
    diagnose_group,
    diagnose_report,
    negative_cells,
)
from app.modules.warehouse.precursor.records import MovementRecord

CERT = "G35260503738660"
BATCH = "H26112004"


def _record(
    record_id: str,
    direction: Literal["inbound", "outbound"],
    day: date | None,
    qty: str,
    *,
    dept: str = "",
    batch: str = BATCH,
    cert: str = CERT,
    issues: tuple[str, ...] = (),
) -> MovementRecord:
    """一条已归一化的流水：丙酮某批，按吨计。"""
    return MovementRecord(
        direction=direction,
        record_id=record_id,
        cert=cert,
        batch=batch,
        name="丙酮",
        grade="工业级",
        qty=Decimal(qty),
        unit="吨",
        day=day,
        dept=dept,
        supplier="",
        doc_no="",
        issues=issues,
    )


def _in(record_id: str, day: date | None, qty: str, **kwargs: Any) -> MovementRecord:
    """一条入库流水。"""
    return _record(record_id, "inbound", day, qty, **kwargs)


def _out(
    record_id: str, day: date | None, qty: str, dept: str = "QC", **kwargs: Any
) -> MovementRecord:
    """一条出库流水（默认 QC 领的）。"""
    return _record(record_id, "outbound", day, qty, dept=dept, **kwargs)


def _line(dept: str, qty: str | None, balance: str) -> BalanceLine:
    """平衡表批次组里一个领料部门那行。"""
    return BalanceLine(dept=dept, qty=qty, date_from=None, date_to=None, balance=balance)


def _group(
    *,
    opening: str | None = None,
    inbound_qty: str | None = None,
    lines: tuple[BalanceLine, ...] = (_line("QC", "0.5", "0.5"),),
    batch: str = BATCH,
) -> BalanceGroup:
    """平衡表上 11 月的一个丙酮批次组；本月最终结余 = 最后一行的本月结余。"""
    return BalanceGroup(
        cert=CERT,
        cert_display=f"*{CERT}",
        batch=batch,
        name="丙酮",
        display_name="丙酮",
        grade="工业级",
        unit="吨",
        has_inbound=inbound_qty is not None,
        inbound_qty=inbound_qty,
        inbound_date=None,
        opening=opening,
        lines=lines,
        closing=lines[-1].balance,
        negative=False,
        month="2026-11",
    )


def _report(*groups: BalanceGroup) -> PrecursorReport:
    """只有平衡表有内容的 11 月报表。"""
    return PrecursorReport(
        start_date=date(2026, 11, 1),
        end_date=date(2026, 11, 30),
        inbound_rows=(),
        outbound_rows=(),
        balance_groups=groups,
        stock_months=(),
        stock_items=(),
        warnings=(),
        source_inbound_count=0,
        source_outbound_count=0,
        generated_at=datetime(2026, 11, 30, 9, 0, tzinfo=APP_TZ),
        balance_months=("2026-11",),
    )


class TestNegativeCells:
    """平衡表里哪些格子算「出现了负数」。"""

    def test_all_positive_numbers_are_clean(self) -> None:
        """上月转存、本月入库、各部门的出库和结存都不是负数：没有问题可报。"""
        group = _group(opening="1", inbound_qty="8", lines=(_line("QC", "0.5", "8.5"),))
        assert negative_cells(group) == ()
        assert diagnose_report(_report(group), (), ()) == ()

    def test_negative_cells_are_named_with_their_place(self) -> None:
        """负在哪一格要写明白：上月转存是负的、哪个部门的本月结余是负的。"""
        group = _group(opening="-1", lines=(_line("QC", "0.5", "-0.2"),))
        assert negative_cells(group) == ("上月转存 -1吨", "本月结余（QC） -0.2吨")

    def test_negative_outbound_quantity_counts_too(self) -> None:
        """出库数量本身填成了负数也是填错的数据，照样要指出来。"""
        group = _group(lines=(_line("QC", "-0.5", "1.5"),))
        assert negative_cells(group) == ("QC的本月出库 -0.5吨",)

    def test_inbound_and_outbound_on_the_same_day_do_not_go_negative(self) -> None:
        """同一天先入库再出库、数量相等：结存是 0 不是负的，不报警。"""
        inbound = (_in("in1", date(2026, 11, 10), "1"),)
        outbound = (_out("out1", date(2026, 11, 10), "1"),)
        group = _group(inbound_qty="1", lines=(_line("QC", "1", "0"),))
        assert diagnose_report(_report(group), inbound, outbound) == ()


class TestInboundSide:
    """入库这边出错：没登记入库、入库没被算进去、入库对不上。"""

    def test_batch_without_any_inbound_record(self) -> None:
        """出库表里记了领料，入库表里却找不到这批的任何入库：提示入库漏登记或出库批次填错。"""
        outbound = (
            _out("out1", date(2026, 11, 5), "0.5"),
            _out("out2", date(2026, 11, 12), "0.5", "提炼工程一部"),
            _out("out3", date(2026, 11, 20), "0.5"),
        )
        issue = diagnose_group(
            _group(lines=(_line("QC", "1", "-1"), _line("提炼工程一部", "0.5", "-1.5"))),
            (),
            outbound,
        )
        assert issue.causes == (
            "入库表里没有这批（证号 "
            f"{CERT} / 批号 {BATCH}）的任何入库记录，出库表到月末却有 3 条出库："
            "可能是入库漏登记，或者出库记录的证号 / 批号填错了",
        )
        assert issue.negatives == ("本月结余（QC） -1吨", "本月结余（提炼工程一部） -1.5吨")

    def test_inbound_of_another_batch_does_not_count(self) -> None:
        """别的批次的入库不能拿来抵这批的出库：这批依然算「没有入库记录」。"""
        other = _in("in-other", date(2026, 11, 1), "9", batch="H26999999")
        outbound = (_out("out1", date(2026, 11, 5), "1.5"),)
        issue = diagnose_group(_group(lines=(_line("QC", "1.5", "-1.5"),)), (other,), outbound)
        assert issue.causes[0].startswith("入库表里没有这批")

    def test_several_inbounds_but_balance_counts_only_the_first(self) -> None:
        """本月入库了两次，平衡表只计了第一条：把没算进去的那条指出来。"""
        inbound = (
            _in("in1", date(2026, 11, 3), "5"),
            _in("in2", date(2026, 11, 10), "3"),
        )
        group = _group(
            inbound_qty="5",
            lines=(_line("QC", "6", "-1"),),
        )
        issue = diagnose_group(group, inbound, ())
        assert issue.causes[0] == (
            "本月这批有 2 条入库，平衡表只计入了第一条（2026-11-03 丙酮 5吨），"
            "其余的没有算：2026-11-10 丙酮 3吨"
        )

    def test_balance_inbound_differs_from_inbound_table(self) -> None:
        """平衡表的本月入库和入库表里本月的合计不一样：两边各是多少都写出来。"""
        inbound = (_in("in1", date(2026, 11, 3), "5"),)
        outbound = (_out("out1", date(2026, 11, 10), "5"),)
        group = _group(inbound_qty="3", lines=(_line("QC", "5", "-2"),))
        issue = diagnose_group(group, inbound, outbound)
        assert issue.causes[0] == (
            "平衡表的本月入库是 3吨，入库表里本月合计是 5吨：2026-11-03 丙酮 5吨"
        )

    def test_balance_claims_an_inbound_the_inbound_table_does_not_have(self) -> None:
        """平衡表计了本月入库，入库表里这批本月却没有入库（比如入库日期填成了别的月）。"""
        inbound = (_in("in1", date(2026, 10, 20), "5"),)
        outbound = (_out("out1", date(2026, 11, 10), "5"),)
        group = _group(inbound_qty="5", lines=(_line("QC", "5", "-5"),))
        issue = diagnose_group(group, inbound, outbound)
        assert "平衡表计了本月入库 5吨，入库表里本月却没有这批的入库记录" in issue.causes

    def test_inbound_the_balance_forgot_to_count(self) -> None:
        """入库表里本月有这批的入库，平衡表却没计本月入库：结存因此是负的。"""
        inbound = (_in("in1", date(2026, 11, 3), "5"),)
        outbound = (_out("out1", date(2026, 11, 10), "2"),)
        group = _group(lines=(_line("QC", "2", "-2"),))
        issue = diagnose_group(group, inbound, outbound)
        assert issue.causes[0] == "入库表里本月有这批的入库，平衡表却没有计本月入库：2026-11-03 丙酮 5吨"

    def test_record_with_a_broken_cert_is_pointed_out_as_probably_this_batch(self) -> None:
        """有一条入库证号填坏了、批号和物料都对得上：它没被算进这批，提示里带上这条。"""
        inbound = (
            _in("in1", date(2026, 11, 1), "1"),
            _in("in-bad", date(2026, 11, 3), "5", cert="", issues=("invalid_cert",)),
        )
        outbound = (_out("out1", date(2026, 11, 10), "1.2"),)
        group = _group(inbound_qty="1", lines=(_line("QC", "1.2", "-0.2"),))
        issue = diagnose_group(group, inbound, outbound)
        assert (
            "有记录疑似属于这批，但因为关键字段有问题，没有被算进平衡表："
            "2026-11-03 丙酮 5吨（证号缺失或无法识别）"
        ) in issue.causes

    def test_undated_record_of_this_batch_is_pointed_out(self) -> None:
        """这批有一条入库没填日期：算不进任何月份，等于没入库。"""
        inbound = (
            _in("in1", date(2026, 11, 1), "1"),
            _in("in-nodate", None, "5", issues=("missing_date",)),
        )
        outbound = (_out("out1", date(2026, 11, 10), "1.2"),)
        group = _group(inbound_qty="1", lines=(_line("QC", "1.2", "-0.2"),))
        issue = diagnose_group(group, inbound, outbound)
        assert (
            "有记录疑似属于这批，但因为关键字段有问题，没有被算进平衡表："
            "未填日期 丙酮 5吨（缺日期）"
        ) in issue.causes


class TestOutboundSide:
    """出库这边出错：日期早于入库、领多了、数量填成负数、平衡表多扣。"""

    def test_outbound_before_the_first_inbound(self) -> None:
        """出库日期比这批的首次入库还早：出库日期或批次可能填错了，带上这条出库。"""
        inbound = (_in("in1", date(2026, 11, 20), "8"),)
        outbound = (_out("out1", date(2026, 11, 5), "0.5"),)
        group = _group(inbound_qty="8", lines=(_line("QC", "0.5", "-0.5"),))
        issue = diagnose_group(group, inbound, outbound)
        assert issue.causes == (
            "有出库早于这批的首次入库日期（2026-11-20），出库日期或批次可能填错了："
            "2026-11-05 丙酮 QC 0.5吨",
        )

    def test_outbound_exceeds_inbound_points_to_the_record_that_turns_negative(self) -> None:
        """入库 1 吨、分三次领走 1.2 吨：指出从第三条出库起结存转负。"""
        inbound = (_in("in1", date(2026, 11, 1), "1"),)
        outbound = (
            _out("out1", date(2026, 11, 10), "0.4"),
            _out("out2", date(2026, 11, 12), "0.4", "提炼工程一部"),
            _out("out3", date(2026, 11, 20), "0.4"),
        )
        group = _group(
            inbound_qty="1",
            lines=(_line("QC", "0.8", "-0.2"), _line("提炼工程一部", "0.4", "0.4")),
        )
        issue = diagnose_group(group, inbound, outbound)
        assert issue.causes == (
            "到 2026-11-30 为止入库累计 1吨、出库累计 1.2吨，出库比入库多 0.2吨；"
            "从「2026-11-20 丙酮 QC 0.4吨」这条出库起结存转负——"
            "请核对这条出库的数量和日期，以及是否有入库漏登记",
        )

    def test_next_months_inbound_does_not_rescue_this_month(self) -> None:
        """11 月出超了、12 月才补入库：算 11 月的结存时不看 12 月的入库。"""
        inbound = (_in("in1", date(2026, 11, 1), "1"), _in("in2", date(2026, 12, 5), "5"))
        outbound = (_out("out1", date(2026, 11, 15), "1.2"),)
        group = _group(inbound_qty="1", lines=(_line("QC", "1.2", "-0.2"),))
        issue = diagnose_group(group, inbound, outbound)
        assert issue.causes[0].startswith("到 2026-11-30 为止入库累计 1吨、出库累计 1.2吨")

    def test_negative_quantity_record_is_pointed_out(self) -> None:
        """出库数量填成了负数：正负号填错，把这条流水指出来。"""
        inbound = (_in("in1", date(2026, 11, 1), "1"),)
        outbound = (_out("out1", date(2026, 11, 10), "-0.5"),)
        group = _group(inbound_qty="1", lines=(_line("QC", "-0.5", "1.5"),))
        issue = diagnose_group(group, inbound, outbound)
        assert issue.causes == (
            "这批有数量为负数的流水，正负号可能填错了：2026-11-10 丙酮 QC -0.5吨",
        )

    def test_balance_over_deducted_a_department(self) -> None:
        """平衡表里 QC 本月出库写得比出库表里的大：平衡表多扣了，两个数都写出来。"""
        inbound = (_in("in1", date(2026, 10, 1), "1"),)
        outbound = (_out("out1", date(2026, 11, 10), "0.3"),)
        group = _group(opening="1", lines=(_line("QC", "1.2", "-0.2"),))
        issue = diagnose_group(group, inbound, outbound)
        assert issue.causes[0] == (
            "平衡表里QC的本月出库是 1.2吨，出库表里这个部门本月实际是 0.3吨，平衡表多扣了"
        )


class TestBalanceTableItself:
    """流水都对得上、按流水算不该是负的：问题在平衡表自己的数。"""

    def test_opening_disagrees_with_the_records(self) -> None:
        """上月转存写成 0，但流水算到上月末还有 10 吨：平衡表的期初数和流水对不上。"""
        inbound = (_in("in1", date(2026, 10, 1), "10"),)
        outbound = (_out("out1", date(2026, 11, 10), "1"),)
        group = _group(opening="0", lines=(_line("QC", "1", "-1"),))
        issue = diagnose_group(group, inbound, outbound)
        assert issue.causes == (
            "平衡表的上月转存是 0吨，按入库/出库表算到上月末应是 10吨：平衡表的期初数和流水对不上",
        )

    def test_closing_disagrees_with_the_records(self) -> None:
        """期初对得上、出入库也对得上，平衡表的结余却是负的：请核对这一行的取数。"""
        inbound = (_in("in1", date(2026, 10, 1), "10"),)
        outbound = (_out("out1", date(2026, 11, 10), "1"),)
        group = _group(opening="10", lines=(_line("QC", "1", "-1"),))
        issue = diagnose_group(group, inbound, outbound)
        assert issue.causes == (
            "按入库/出库表算，这批到 2026-11-30 应结余 9吨，平衡表里却是 -1吨："
            "请核对平衡表这一行的取数（上月转存 / 本月入库 / 出库数量）",
        )

    def test_nothing_conclusive_gives_the_totals_for_a_manual_check(self) -> None:
        """中间某行的结余是负的、但两头都对得上流水：查不出明确原因，如实说并给出累计数。"""
        inbound = (_in("in1", date(2026, 11, 1), "1"),)
        outbound = (
            _out("out1", date(2026, 11, 10), "0.4"),
            _out("out2", date(2026, 11, 12), "0.6", "提炼工程一部"),
        )
        group = _group(
            inbound_qty="1",
            lines=(_line("QC", "0.4", "-0.5"), _line("提炼工程一部", "0.6", "0")),
        )
        issue = diagnose_group(group, inbound, outbound)
        assert issue.causes == (
            "入库/出库表里没查出明确原因：到月末入库累计 1吨、出库累计 1吨，"
            "请人工核对平衡表这一行",
        )


class TestReport:
    """一张报表里多个批次都有负数时怎么汇总给机器人。"""

    def test_every_negative_batch_is_diagnosed_on_its_own(self) -> None:
        """两个批次都结存为负：各查各的，各自成一条问题。"""
        first = _group(batch="H26112004", lines=(_line("QC", "1", "-1"),))
        second = _group(batch="H26112501", lines=(_line("QC", "2", "-2"),))
        issues = diagnose_report(_report(first, second), (), ())
        assert [issue.title for issue in issues] == [
            f"丙酮（批号 H26112004 / 证号 *{CERT}）",
            f"丙酮（批号 H26112501 / 证号 *{CERT}）",
        ]
        assert all(issue.month == "2026-11" for issue in issues)

    def test_issue_dict_carries_the_facts_for_the_bot(self) -> None:
        """交给机器人的内容：哪个月、哪一批、负在哪、原因是什么。"""
        group = _group(lines=(_line("QC", "1", "-1"),))
        issue = diagnose_group(group, (), ())
        assert issue.to_dict() == {
            "month": "2026-11",
            "item": f"丙酮（批号 {BATCH} / 证号 *{CERT}）",
            "negative": ["本月结余（QC） -1吨"],
            "causes": list(issue.causes),
        }
        assert "入库表里没有这批" in issue.causes[0]
