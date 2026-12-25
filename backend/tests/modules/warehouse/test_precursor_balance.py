"""易制毒入库表 / 出库表 / 现存量汇总的规则，以及平衡表装进报表的方式。

月度平衡表不在平台计算（直接读飞书，见 test_precursor_balance_records.py）。这些测试
从业务场景出发锁定其余几张表的规则：入库/出库行怎么挑怎么排、现存量怎么按月总结、
流水问题怎么提示、读来的平衡表怎么原样装进报表。
"""

from __future__ import annotations

import itertools
from datetime import date
from decimal import Decimal
from typing import Any

from app.modules.warehouse.precursor.balance import (
    BalanceGroup,
    BalanceLine,
    BalanceRead,
    PrecursorReport,
    build_report,
    dept_rank,
    display_name,
    fmt_qty,
    item_rank,
)
from app.modules.warehouse.precursor.records import (
    ISSUE_MISSING_CERT,
    ISSUE_MULTI_CERT,
    Direction,
    MovementRecord,
)

MATERIALS = frozenset({"盐酸", "硫酸", "丙酮", "三氯甲烷"})
NOVEMBER = (date(2026, 11, 1), date(2026, 11, 30))
_ids = itertools.count(1)


def _record(
    direction: Direction,
    cert: str,
    batch: str,
    name: str,
    qty: str | float,
    day: date | None,
    **extra: Any,
) -> MovementRecord:
    """构造一条已归一化的流水（默认无问题、工业级、吨）。"""
    return MovementRecord(
        direction=direction,
        record_id=f"rec{next(_ids)}",
        cert=cert,
        batch=batch,
        name=name,
        grade=extra.pop("grade", "工业级"),
        qty=Decimal(str(qty)),
        unit=extra.pop("unit", "吨"),
        day=day,
        dept=extra.pop("dept", ""),
        supplier=extra.pop("supplier", ""),
        doc_no="",
        issues=extra.pop("issues", ()),
    )


def _in(
    cert: str, batch: str, name: str, qty: str | float, day: date | None, **extra: Any
) -> MovementRecord:
    return _record("inbound", cert, batch, name, qty, day, **extra)


def _out(
    cert: str,
    batch: str,
    name: str,
    qty: str | float,
    day: date | None,
    dept: str = "",
    **extra: Any,
) -> MovementRecord:
    return _record("outbound", cert, batch, name, qty, day, dept=dept, **extra)


def _november(
    inbounds: list[MovementRecord],
    outbounds: list[MovementRecord],
    balance: BalanceRead | None = None,
) -> PrecursorReport:
    """按 2026-11 整月生成。"""
    return build_report(inbounds, outbounds, *NOVEMBER, MATERIALS, balance)


class TestListRows:
    def test_rows_outside_period_are_not_listed(self) -> None:
        """入库表/出库表只列时间段内的记录：上月的出入库不进本月的表。"""
        report = _november(
            [_in("G35260000000001", "B1", "丙酮", 10, date(2026, 9, 1))],
            [_out("G35260000000001", "B1", "丙酮", 4, date(2026, 10, 5), "提炼工程一部")],
        )
        assert report.inbound_rows == ()
        assert report.outbound_rows == ()
        assert report.balance_groups == ()  # 没有读平衡表时是空表

    def test_rows_sorted_by_material_order_then_date(self) -> None:
        """入库表/出库表按物品顺序、日期排序。"""
        report = _november(
            [
                _in("G35260000000002", "B2", "盐酸", 30, date(2026, 11, 6)),
                _in("G35260000000001", "B1", "丙酮", 8, date(2026, 11, 20)),
                _in("G35260000000003", "B3", "丙酮", 5, date(2026, 10, 20)),
            ],
            [_out("G35260000000003", "B3", "丙酮", 5, date(2026, 10, 21), "QC")],
        )
        assert [row.name for row in report.inbound_rows] == ["丙酮", "盐酸"]
        assert [row.cert_display for row in report.inbound_rows] == [
            "*G35260000000001",
            "*G35260000000002",
        ]
        assert report.outbound_rows == ()

    def test_star_marks_bought_and_used_in_same_month(self) -> None:
        """证号带「*」表示当月购买当月使用：入库表每行都带；出库表只在本月买本月用时带。"""
        report = _november(
            [
                _in("G35260000000001", "B1", "丙酮", 8, date(2026, 11, 20)),
                _in("G35260000000002", "B2", "丙酮", 5, date(2026, 10, 20)),
            ],
            [
                _out("G35260000000001", "B1", "丙酮", 0.64, date(2026, 11, 26), "提炼工程四部"),
                _out("G35260000000002", "B2", "丙酮", 1, date(2026, 11, 27), "提炼工程四部"),
            ],
        )
        assert [row.cert_display for row in report.outbound_rows] == [
            "*G35260000000001",
            "G35260000000002",
        ]

    def test_outbound_rows_put_the_same_department_together(self) -> None:
        """出库表同一物品内相同领料部门排在一起（部门按固定顺序），部门内才按日期排：提炼工程五部
        11-03 的出库排在提炼工程二部 11-28 的后面，而不是按日期插到二部中间。"""
        report = _november(
            [],
            [
                _out("G35260000000001", "B1", "盐酸", 30, date(2026, 11, 6), "提炼工程二部"),
                _out("G35260000000001", "B1", "盐酸", 6.835, date(2026, 11, 3), "提炼工程五部"),
                _out("G35260000000001", "B1", "盐酸", 22.115, date(2026, 11, 28), "提炼工程二部"),
                _out("G35260000000001", "B1", "盐酸", 8.385, date(2026, 11, 26), "提炼工程五部"),
                _out("G35260000000002", "B2", "丙酮", 1.28, date(2026, 11, 14), "提炼工程六部", grade="CP级"),
            ],
        )
        assert [(row.name, row.dept, row.date) for row in report.outbound_rows] == [
            ("丙酮", "提炼工程六部", "2026-11-14"),
            ("盐酸", "提炼工程二部", "2026-11-06"),
            ("盐酸", "提炼工程二部", "2026-11-28"),
            ("盐酸", "提炼工程五部", "2026-11-03"),
            ("盐酸", "提炼工程五部", "2026-11-26"),
        ]

    def test_outbound_department_grouping_stays_inside_its_item_block(self) -> None:
        """出库表先按物品分段，段内才按领料部门归拢：吨的工业级盐酸和 L 的试剂盐酸是前后两段，
        同一个部门（提炼工程五部）在两段里各有一行，不因为部门相同而并到一起。"""
        report = _november(
            [],
            [
                _out("G35260000000005", "B5", "盐酸", 30, date(2026, 11, 1), "提炼工程五部", grade="AR级", unit="L"),
                _out("G35260000000001", "B1", "盐酸", 6.835, date(2026, 11, 6), "提炼工程五部"),
            ],
        )
        assert [(row.dept, row.unit) for row in report.outbound_rows] == [
            ("提炼工程五部", "吨"),
            ("提炼工程五部", "L"),
        ]

    def test_period_label(self) -> None:
        """整月显示为 YYYY-MM，非整月显示起止日期。"""
        assert _november([], []).period_label == "2026-11"
        partial = build_report([], [], date(2026, 11, 10), date(2026, 11, 20), MATERIALS)
        assert partial.is_whole_month is False
        assert partial.period_label == "20261110-20261120"


class TestRules:
    def test_rank_and_name_rules(self) -> None:
        """排序权重与现存量物品名（试剂后缀）规则本身。"""
        assert item_rank("丙酮", "CP级") < item_rank("三氯甲烷", "AR级") < item_rank("盐酸", "工业级")
        assert item_rank("盐酸", "工业级") < item_rank("盐酸", "AR级") < item_rank("硫酸", "AR级")
        assert item_rank("硫酸", "AR级") < item_rank("硫酸", "工业级") < item_rank("甲苯", "AR级")
        assert display_name("盐酸", "AR级") == "盐酸（试剂）"
        assert display_name("硫酸", "AR级") == "硫酸(试剂)"
        assert display_name("盐酸", "工业级") == "盐酸"
        assert display_name("丙酮", "AR级") == "丙酮"
        assert dept_rank("精制工程一部") < dept_rank("提炼工程五部") < dept_rank("某新部门") < dept_rank("")

    def test_quantity_format(self) -> None:
        """数量保留 3 位小数并去掉多余的 0，负零按 0 显示。"""
        assert fmt_qty(Decimal("6.080")) == "6.08"
        assert fmt_qty(Decimal("1350.000")) == "1350"
        assert fmt_qty(Decimal("0.000")) == "0"
        assert fmt_qty(Decimal("-0.0004")) == "0"
        assert fmt_qty(Decimal("-37.0550")) == "-37.055"


class TestStockSummary:
    def test_month_end_stock_sums_batches_with_movement_that_month(self) -> None:
        """现存量按「物品 × 月份」总结：当月有出入库的批次在该月末的结存之和。"""
        report = _november(
            [_in("G35260000000001", "B1", "丙酮", 10, date(2026, 9, 1), grade="CP级")],
            [
                _out("G35260000000001", "B1", "丙酮", 4, date(2026, 10, 5), "QC"),
                _out("G35260000000001", "B1", "丙酮", 6, date(2026, 11, 3), "QC"),
            ],
        )
        assert report.stock_months == ("2026-09", "2026-10", "2026-11")
        assert [(item.name, item.unit, item.values) for item in report.stock_items] == [
            ("丙酮", "吨", {"2026-09": "10", "2026-10": "6", "2026-11": "0"})
        ]

    def test_dormant_batches_are_not_counted_and_empty_items_hidden(self) -> None:
        """有结存但当月没有任何出入库的批次不计入现存量；全月都是空/0 的物品不列出。"""
        report = _november(
            [
                _in("G35260000000001", "B1", "丙酮", 5, date(2026, 9, 1), grade="CP级"),
                _in("G35260000000002", "B2", "盐酸", 3, date(2026, 9, 1)),
            ],
            [_out("G35260000000002", "B2", "盐酸", 3, date(2026, 9, 15), "QC")],
        )
        (item,) = report.stock_items
        assert (item.name, item.values) == (
            "丙酮",
            {"2026-09": "5", "2026-10": None, "2026-11": None},
        )

    def test_reagent_and_bulk_are_separate_items(self) -> None:
        """试剂级（L）与工业级（吨）的盐酸是两个物品，各自汇总。"""
        report = _november(
            [
                _in("G35260000000001", "B1", "盐酸", 30, date(2026, 11, 1)),
                _in("G35260000000002", "B2", "盐酸", 1350, date(2026, 11, 20), grade="AR级", unit="L"),
            ],
            [_out("G35260000000001", "B1", "盐酸", 20, date(2026, 11, 1), "提炼工程二部")],
        )
        assert [(item.name, item.unit, item.values["2026-11"]) for item in report.stock_items] == [
            ("盐酸", "吨", "10"),
            ("盐酸（试剂）", "L", "1350"),
        ]

    def test_item_with_zero_stock_all_along_is_hidden(self) -> None:
        """当月用完、结存为 0 的物品（如工业级盐酸）不占用现存量表的行。"""
        report = _november(
            [_in("G35260000000001", "B1", "盐酸", 30, date(2026, 11, 1))],
            [_out("G35260000000001", "B1", "盐酸", 30, date(2026, 11, 1), "提炼工程二部")],
        )
        assert report.stock_items == ()


class TestSourceWarnings:
    def _codes(self, report: PrecursorReport) -> list[str]:
        return [warning.code for warning in report.warnings]

    def test_records_without_cert_are_excluded_and_reported(self) -> None:
        """易制毒物料但缺证号的出库记录不进表，页面提示有几条。"""
        report = _november(
            [_in("G35260000000001", "B1", "盐酸", 30, date(2026, 11, 1))],
            [
                _out("G35260000000001", "B1", "盐酸", 30, date(2026, 11, 1), "提炼工程二部"),
                _out("", "", "盐酸", 60, date(2026, 11, 2), "精制工程一部", issues=(ISSUE_MISSING_CERT,)),
            ],
        )
        assert len(report.outbound_rows) == 1
        warning = next(w for w in report.warnings if w.code == "missing_cert")
        assert warning.count == 1
        assert "盐酸" in warning.samples[0]

    def test_multi_cert_records_are_reported(self) -> None:
        """一个批号对应多个证号时同样不进表并提示。"""
        report = _november(
            [],
            [_out("", "", "硫酸", 7.5, date(2026, 11, 20), "QC", issues=(ISSUE_MULTI_CERT,))],
        )
        assert report.outbound_rows == ()
        assert "multi_cert" in self._codes(report)

    def test_missing_department_is_reported(self) -> None:
        """出库记录没填领料部门：仍进出库表（领料部门留空），但提示补填。"""
        report = _november(
            [_in("G35260000000001", "B1", "丙酮", 8, date(2026, 11, 20), grade="CP级")],
            [_out("G35260000000001", "B1", "丙酮", 2, date(2026, 11, 21))],
        )
        assert report.outbound_rows[0].dept == ""
        assert "missing_dept" in self._codes(report)

    def test_outbound_batch_without_inbound_is_reported(self) -> None:
        """出库记在一个入库表里找不到的批次上：提示核对，而不是悄悄放过。"""
        report = _november(
            [], [_out("G35260000000001", "B1", "盐酸", 6.835, date(2026, 11, 6), "提炼工程五部")]
        )
        assert "batch_not_found" in self._codes(report)

    def test_multiple_inbound_records_of_same_batch_are_reported(self) -> None:
        """同一批次本月有多条入库记录：飞书平衡表只取第一条，提示核对。"""
        report = _november(
            [
                _in("G35260000000001", "B1", "丙酮", 5, date(2026, 11, 5)),
                _in("G35260000000001", "B1", "丙酮", 3, date(2026, 11, 6)),
            ],
            [],
        )
        assert len(report.inbound_rows) == 2
        assert "merged_inbound" in self._codes(report)

    def test_problems_outside_period_are_not_reported(self) -> None:
        """时间段之外的问题记录不在本期提示里刷屏。"""
        report = _november(
            [], [_out("", "", "盐酸", 60, date(2026, 10, 2), "QC", issues=(ISSUE_MISSING_CERT,))]
        )
        assert report.warnings == ()


class TestNovember2026Regression:
    """取自 2026-11 真实数据的缩样：现存量须与手工「现存量」一致。"""

    INBOUND = [
        _in("G35260385808448", "H26092001", "丙酮", 16, date(2026, 9, 20), grade="CP级"),
        _in("G35260415549572", "H26101102", "丙酮", 16, date(2026, 10, 11), grade="CP级"),
        _in("G35260466086248", "H26102803", "丙酮", 3.84, date(2026, 10, 28)),
        _in("G35260463179323", "10405-261101", "丙酮", 9.44, date(2026, 11, 19), grade="CP级"),
        _in("G35260503738660", "H26112004", "丙酮", 8, date(2026, 11, 20)),
        _in("G35260402970936", "H26093002", "三氯甲烷", 4, date(2026, 9, 30), grade="AR级"),
        _in("G35260463184305", "H26110701", "三氯甲烷", 4, date(2026, 11, 7), grade="AR级"),
        _in("G35260385819525", "H26093005", "盐酸", 900, date(2026, 9, 30), grade="AR级", unit="L"),
        _in("G35260424943889", "10208-261001", "盐酸", 200, date(2026, 10, 16), grade="AR级", unit="L"),
        _in("G35260483965622", "H26112002", "盐酸", 1350, date(2026, 11, 20), grade="AR级", unit="L"),
    ]
    OUTBOUND = [
        _out("G35260385808448", "H26092001", "丙酮", 9.92, date(2026, 10, 10), "提炼工程六部", grade="CP级"),
        _out("G35260385808448", "H26092001", "丙酮", 6.08, date(2026, 11, 3), "提炼工程六部", grade="CP级"),
        _out("G35260415549572", "H26101102", "丙酮", 1.28, date(2026, 10, 20), "提炼工程六部", grade="CP级"),
        _out("G35260415549572", "H26101102", "丙酮", 10.56, date(2026, 11, 14), "提炼工程六部", grade="CP级"),
        _out("G35260466086248", "H26102803", "丙酮", 3.84, date(2026, 11, 3), "提炼工程四部"),
        _out("G35260503738660", "H26112004", "丙酮", 0.64, date(2026, 11, 26), "提炼工程四部"),
        _out("G35260402970936", "H26093002", "三氯甲烷", 1.625, date(2026, 10, 20), "提炼工程四部", grade="AR级"),
        _out("G35260402970936", "H26093002", "三氯甲烷", 2.375, date(2026, 11, 1), "提炼工程四部", grade="AR级"),
        _out("G35260463184305", "H26110701", "三氯甲烷", 0.15, date(2026, 11, 28), "提炼工程四部", grade="AR级"),
        _out("G35260385819525", "H26093005", "盐酸", 765, date(2026, 10, 20), "提炼工程二部", grade="AR级", unit="L"),
        _out("G35260385819525", "H26093005", "盐酸", 75, date(2026, 11, 1), "精制工程一部", grade="AR级", unit="L"),
        _out("G35260385819525", "H26093005", "盐酸", 60, date(2026, 11, 3), "提炼工程五部", grade="AR级", unit="L"),
        _out("G35260424943889", "10208-261001", "盐酸", 8.5, date(2026, 10, 20), "提炼工程二部", grade="AR级", unit="L"),
        _out("G35260424943889", "10208-261001", "盐酸", 40, date(2026, 11, 13), "精制工程一部", grade="AR级", unit="L"),
        _out("G35260424943889", "10208-261001", "盐酸", 60, date(2026, 11, 7), "提炼工程六部", grade="AR级", unit="L"),
        _out("G35260424943889", "10208-261001", "盐酸", 91.5, date(2026, 11, 5), "提炼工程五部", grade="AR级", unit="L"),
    ]

    def test_month_end_stock_matches_hand_made_sheet(self) -> None:
        """11 月末现存量：丙酮 20.96 吨、三氯甲烷 3.85 吨（与手工「现存量」sheet 一致）。"""
        report = _november(self.INBOUND, self.OUTBOUND)
        values = {(item.name, item.unit): item.values["2026-11"] for item in report.stock_items}
        assert values[("丙酮", "吨")] == "20.96"
        assert values[("三氯甲烷", "吨")] == "3.85"
        assert values[("盐酸（试剂）", "L")] == "1350"

    def test_inbound_and_outbound_row_counts_match_records(self) -> None:
        """入库表/出库表行数等于时间段内的记录数；时间段外的出库不进出库表。"""
        report = _november(self.INBOUND, self.OUTBOUND)
        assert len(report.inbound_rows) == 4  # 11 月入库：丙酮 2 条 + 三氯甲烷 1 条 + 盐酸（试剂）1 条
        assert len(report.outbound_rows) == 11  # 11 月出库
        assert report.warnings == ()


def _group(cert: str, batch: str, lines: list[BalanceLine], **fields: Any) -> BalanceGroup:
    """构造一个批次组（默认 2026-11 的丙酮、沿用上月结存）。"""
    defaults: dict[str, Any] = {
        "month": "2026-11",
        "cert_display": cert,
        "name": "丙酮",
        "display_name": "丙酮",
        "grade": "CP级",
        "unit": "吨",
        "has_inbound": False,
        "inbound_qty": None,
        "inbound_date": None,
        "opening": "6.08",
        "closing": lines[-1].balance,
        "negative": False,
    }
    defaults.update(fields)
    return BalanceGroup(cert=cert, batch=batch, lines=tuple(lines), **defaults)


def _line(dept: str, qty: str | None, balance: str, day: str = "2026-11-03") -> BalanceLine:
    return BalanceLine(
        dept=dept, qty=qty, date_from=day if qty else None, date_to=day if qty else None, balance=balance
    )


class TestBalanceFromFeishu:
    def test_read_groups_are_carried_into_report_unchanged(self) -> None:
        """读来的平衡表原样装进报表：不改行、不重算，平衡表月份一并记录。"""
        groups = (
            _group("G35260385808448", "H26092001", [_line("提炼工程六部", "6.08", "0")]),
            _group(
                "G35260463179323",
                "10405-261101",
                [_line("", None, "9.44")],
                cert_display="*G35260463179323",
                has_inbound=True,
                inbound_qty="9.44",
                inbound_date="2026-11-19",
                opening=None,
            ),
        )
        report = _november([], [], BalanceRead(("2026-11",), groups))
        assert report.balance_groups == groups
        assert report.balance_months == ("2026-11",)
        assert report.warnings == ()

    def test_negative_group_is_reported(self) -> None:
        """读来的批次结存为负时进数据提示，样例带月份与期末结余。"""
        group = _group(
            "G35260415245646",
            "10207-261006",
            [_line("提炼工程五部", "6.835", "-37.055", "2026-11-06")],
            name="盐酸",
            display_name="盐酸",
            grade="工业级",
            opening="-30.22",
            negative=True,
        )
        (warning,) = _november([], [], BalanceRead(("2026-11",), (group,))).warnings
        assert warning.code == "negative_balance"
        assert warning.samples == ("2026-11 盐酸 G35260415245646/10207-261006：-37.055 吨",)

    def test_flags_are_reported(self) -> None:
        """飞书表自带的数据标记（重复 / 缺行 / 多余）逐条进数据提示。"""
        balance = BalanceRead((), (), ("2026-11 丙酮 A|B 提炼工程六部：重复",))
        (warning,) = _november([], [], balance).warnings
        assert (warning.code, warning.count) == ("balance_flag", 1)
