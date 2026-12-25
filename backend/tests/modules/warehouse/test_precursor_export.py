"""易制毒三表 Excel 导出。

导出件要能直接当报表用：sheet 齐全、标题/表头/日期与手工表一致、平衡表的
批次组纵向合并、无值单元格用「/」占位、日期是真正的日期格式。平衡表的数据来自
飞书月度平衡表（这里用等价的批次组代替），版式不变。
"""

from __future__ import annotations

import io
from dataclasses import replace
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from openpyxl import load_workbook

from app.modules.warehouse.precursor.balance import (
    BalanceGroup,
    BalanceLine,
    BalanceRead,
    PrecursorReport,
    Signoff,
    build_report,
)
from app.modules.warehouse.precursor.excel_export import (
    EXPORT_SHEETS,
    export_filename,
    export_report_workbook,
)
from app.modules.warehouse.precursor.records import Direction, MovementRecord

MATERIALS = frozenset({"盐酸", "丙酮"})


def _record(
    direction: Direction,
    cert: str,
    batch: str,
    name: str,
    qty: str | float,
    day: date,
    grade: str = "工业级",
    unit: str = "吨",
    dept: str = "",
) -> MovementRecord:
    return MovementRecord(
        direction=direction,
        record_id=f"{direction}-{batch}-{day}-{dept}",
        cert=cert,
        batch=batch,
        name=name,
        grade=grade,
        qty=Decimal(str(qty)),
        unit=unit,
        day=day,
        dept=dept,
        supplier="福州八方联众科学仪器有限公司" if direction == "inbound" else "",
        doc_no="",
        issues=(),
    )


def _line(dept: str, qty: str | None, balance: str, day: str | None = None) -> BalanceLine:
    return BalanceLine(dept=dept, qty=qty, date_from=day, date_to=day, balance=balance)


def _balance() -> BalanceRead:
    """与下面流水对应的平衡表批次组（2026-11）：沿用上月结存一批、本月购买两行出库一批、只入库一批。"""
    return BalanceRead(
        ("2026-11",),
        (
            BalanceGroup(
                month="2026-11",
                cert="G35260385808448",
                cert_display="G35260385808448",
                batch="H26092001",
                name="丙酮",
                display_name="丙酮",
                grade="CP级",
                unit="吨",
                has_inbound=False,
                inbound_qty=None,
                inbound_date=None,
                opening="6.08",
                lines=(_line("提炼工程六部", "6.08", "0", "2026-11-03"),),
                closing="0",
                negative=False,
            ),
            BalanceGroup(
                month="2026-11",
                cert="G35260503738660",
                cert_display="*G35260503738660",
                batch="H26112004",
                name="丙酮",
                display_name="丙酮",
                grade="工业级",
                unit="吨",
                has_inbound=True,
                inbound_qty="8",
                inbound_date="2026-11-20",
                opening=None,
                lines=(
                    _line("提炼工程二部", "7.36", "0.64", "2026-11-28"),
                    _line("提炼工程四部", "0.64", "0", "2026-11-26"),
                ),
                closing="0",
                negative=False,
            ),
            BalanceGroup(
                month="2026-11",
                cert="G35260483965622",
                cert_display="*G35260483965622",
                batch="H26112002",
                name="盐酸",
                display_name="盐酸（试剂）",
                grade="AR级",
                unit="L",
                has_inbound=True,
                inbound_qty="1350",
                inbound_date="2026-11-20",
                opening=None,
                lines=(_line("", None, "1350"),),
                closing="1350",
                negative=False,
            ),
        ),
    )


def _report() -> PrecursorReport:
    """两批丙酮（一批沿用上月结存、一批本月购买当月用完）+ 一批本月购买的试剂盐酸。"""
    inbound = [
        _record("inbound", "G35260385808448", "H26092001", "丙酮", 16, date(2026, 9, 20), "CP级"),
        _record("inbound", "G35260503738660", "H26112004", "丙酮", 8, date(2026, 11, 20)),
        _record("inbound", "G35260483965622", "H26112002", "盐酸", 1350, date(2026, 11, 20), "AR级", "L"),
    ]
    outbound = [
        _record("outbound", "G35260385808448", "H26092001", "丙酮", 9.92, date(2026, 10, 10), "CP级", dept="提炼工程六部"),
        _record("outbound", "G35260385808448", "H26092001", "丙酮", 6.08, date(2026, 11, 3), "CP级", dept="提炼工程六部"),
        _record("outbound", "G35260503738660", "H26112004", "丙酮", 0.64, date(2026, 11, 26), dept="提炼工程四部"),
        _record("outbound", "G35260503738660", "H26112004", "丙酮", 7.36, date(2026, 11, 28), dept="提炼工程二部"),
    ]
    return build_report(
        inbound, outbound, date(2026, 11, 1), date(2026, 11, 30), MATERIALS, _balance()
    )


def _load(content: bytes) -> io.BytesIO:
    return io.BytesIO(content)


class TestWorkbookLayout:
    def test_workbook_has_four_sheets_with_official_titles(self) -> None:
        """导出全部时包含入库表/出库表/平衡表/现存量四个 sheet，标题与手工表一致。"""
        wb = load_workbook(_load(export_report_workbook(_report(), EXPORT_SHEETS)))
        assert wb.sheetnames == ["入库表", "出库表", "平衡表", "现存量"]
        assert wb["入库表"]["A1"].value == "福清市易制毒化学品购买使用企业入库表"
        assert wb["出库表"]["A1"].value == "福清市易制毒化学品购买使用企业出库表"
        assert wb["平衡表"]["A1"].value == "福清市易制毒化学品购买使用企业月度平衡表"
        assert "A1:H1" in {str(rng) for rng in wb["入库表"].merged_cells.ranges}
        assert "A1:O1" in {str(rng) for rng in wb["平衡表"].merged_cells.ranges}

    def test_list_sheet_headers_date_and_rows(self) -> None:
        """入库表/出库表：表头同手工表，右上角是截止日期，明细行数与计算结果一致。"""
        report = _report()
        wb = load_workbook(_load(export_report_workbook(report, ("inbound", "outbound"))))
        inbound, outbound = wb["入库表"], wb["出库表"]
        assert [c.value for c in inbound[3]] == [
            "备案证号", "品名", "数量", "单位", "时间", "购货单据号", "供货商", "仓管员签名\n（两人签名）",
        ]
        assert [c.value for c in outbound[3]] == [
            "备案证号", "品名", "数量", "单位", "时间", "购货单据号", "领料部门",
            "仓管员签名\n（两人签名）", "使用单位\n签名",
        ]
        assert inbound["G2"].value.date() == date(2026, 11, 30)
        assert inbound["G2"].number_format == "yyyy-mm-dd"
        assert inbound.max_row == 3 + len(report.inbound_rows)
        assert outbound.max_row == 3 + len(report.outbound_rows)
        # 入库表每行都是本期购买：证号带 *；日期是真正的日期而不是数字
        first = [c.value for c in inbound[4]]
        assert first[:5] == ["*G35260503738660", "丙酮", 8, "吨", datetime(2026, 11, 20)]
        assert inbound["E4"].number_format == "yyyy-mm-dd"
        assert inbound["H4"].value is None  # 签名列留空供手签

    def test_balance_sheet_merges_batch_group_vertically(self) -> None:
        """平衡表：本期入库的批次组，证号/上月转存/入库五列纵向合并，出库逐行、节余逐行。"""
        wb = load_workbook(_load(export_report_workbook(_report(), ("balance",))))
        ws = wb["平衡表"]
        assert [ws.cell(3, c).value for c in (1, 2, 3, 8, 15)] == [
            "备案证号", "上月\n转存", "购买入库量", "出库量", "本月\n节余",
        ]
        assert [ws.cell(4, c).value for c in range(3, 15)] == [
            "品名", "数量", "单位", "仓管员签名\n（两人签名）", "入库\n时间",
            "品名", "数量", "单位", "去向", "使用人\n签名", "领料员\n签名", "出库\n时间",
        ]
        # 第 2 个批次组（H26112004）两行出库的先后、节余来自飞书平衡表，导出件照写
        merges = {str(rng) for rng in ws.merged_cells.ranges}
        assert {"A6:A7", "B6:B7", "C6:C7", "D6:D7", "E6:E7", "F6:F7", "G6:G7"} <= merges
        assert [ws.cell(6, c).value for c in (1, 2, 3, 4, 5, 7)] == [
            "*G35260503738660", "/", "丙酮", 8, "吨", datetime(2026, 11, 20),
        ]
        # 两行出库按飞书表里的行序，节余逐行对应
        assert [ws.cell(6, c).value for c in range(8, 16)] == [
            "丙酮", 7.36, "吨", "提炼工程二部", None, None, datetime(2026, 11, 28), 0.64,
        ]
        assert [ws.cell(7, c).value for c in range(8, 16)] == [
            "丙酮", 0.64, "吨", "提炼工程四部", None, None, datetime(2026, 11, 26), 0,
        ]

    def test_carried_batch_and_inbound_only_row_use_slash_placeholders(self) -> None:
        """沿用上月结存的批次入库五列用「/」；只入库没出库的行出库各列用「/」。"""
        ws = load_workbook(_load(export_report_workbook(_report(), ("balance",))))["平衡表"]
        carried = [ws.cell(5, c).value for c in range(1, 16)]
        assert carried == [
            "G35260385808448", 6.08, "丙酮", "/", "/", "/", "/", "丙酮", 6.08, "吨",
            "提炼工程六部", None, None, datetime(2026, 11, 3), 0,
        ]
        inbound_only = [ws.cell(8, c).value for c in range(1, 16)]
        assert inbound_only == [
            "*G35260483965622", "/", "盐酸（试剂）", 1350, "L", None, datetime(2026, 11, 20),
            "盐酸（试剂）", "/", "/", "/", "/", "/", "/", 1350,
        ]

    def test_stock_sheet_is_item_by_month_matrix(self) -> None:
        """现存量 sheet：行为物品、列为月份，附口径说明。"""
        report = _report()
        ws = load_workbook(_load(export_report_workbook(report, ("stock",))))["现存量"]
        assert [ws.cell(2, c).value for c in range(1, 5)] == ["物品", "单位", "2026-09", "2026-10"]
        assert ws.cell(2, 5).value == "2026-11"
        rows = {ws.cell(r, 1).value: [ws.cell(r, c).value for c in range(2, 6)] for r in range(3, 6)}
        assert rows["丙酮"] == ["吨", 16, 6.08, 0]
        assert rows["盐酸（试剂）"] == ["L", None, None, 1350]
        assert str(ws.cell(6, 1).value).startswith("口径：")


class TestExportSelection:
    def test_single_sheet_export_and_filename(self) -> None:
        """只导出平衡表时工作簿只有一个 sheet，文件名带表名与时间段。"""
        report = _report()
        wb = load_workbook(_load(export_report_workbook(report, ("balance",))))
        assert wb.sheetnames == ["平衡表"]
        assert export_filename(report, ("balance",)) == "易制毒平衡表-2026-11.xlsx"

    def test_full_export_filename(self) -> None:
        """导出全部时文件名为「易制毒三表-YYYY-MM」。"""
        assert export_filename(_report(), ()) == "易制毒三表-2026-11.xlsx"

    def test_partial_month_filename_uses_date_range(self) -> None:
        """非整月的时间段，文件名用起止日期。"""
        report = build_report([], [], date(2026, 11, 10), date(2026, 11, 20), MATERIALS)
        assert export_filename(report, ()) == "易制毒三表-20261110-20261120.xlsx"

    def test_empty_report_still_exports_headers(self) -> None:
        """时间段内没有任何记录时仍能导出只有表头的空表。"""
        report = build_report([], [], date(2026, 11, 1), date(2026, 11, 30), MATERIALS)
        wb = load_workbook(_load(export_report_workbook(report, EXPORT_SHEETS)))
        assert wb["入库表"].max_row == 3
        assert wb["平衡表"].max_row == 4


class TestOutboundSheetRowOrder:
    def test_exported_outbound_sheet_keeps_one_department_together(self) -> None:
        """导出的出库表与页面同一行序：同一物品内相同领料部门排在一起，部门内按日期——日期更早的
        提炼工程五部不会插到提炼工程二部中间。"""
        outbound = [
            _record("outbound", "G35260510008946", "B1", "盐酸", 30, date(2026, 11, 6), dept="提炼工程二部"),
            _record("outbound", "G35260510008946", "B1", "盐酸", 6.835, date(2026, 11, 3), dept="提炼工程五部"),
            _record("outbound", "G35260510008946", "B1", "盐酸", 22.115, date(2026, 11, 28), dept="提炼工程二部"),
            _record("outbound", "G35260510008946", "B1", "盐酸", 8.385, date(2026, 11, 26), dept="提炼工程五部"),
        ]
        report = build_report([], outbound, date(2026, 11, 1), date(2026, 11, 30), MATERIALS)
        ws = load_workbook(_load(export_report_workbook(report, ("outbound",))))["出库表"]
        # 明细从第 4 行起，取 领料部门 / 时间
        rows = [(row[6], f"{row[4]:%Y-%m-%d}") for row in ws.iter_rows(min_row=4, values_only=True)]
        assert rows == [
            ("提炼工程二部", "2026-11-06"),
            ("提炼工程二部", "2026-11-28"),
            ("提炼工程五部", "2026-11-03"),
            ("提炼工程五部", "2026-11-26"),
        ]


def _balance_sheet(content: bytes) -> tuple[list[list[Any]], set[str]]:
    """平衡表 sheet 的逐格内容与合并区域。"""
    ws = load_workbook(_load(content))["平衡表"]
    return (
        [[cell.value for cell in row] for row in ws.iter_rows()],
        {str(rng) for rng in ws.merged_cells.ranges},
    )


class TestPlatformSignaturesStayOutOfTheSheet:
    def test_workbook_is_the_same_with_or_without_signatures(self) -> None:
        """签名只在页面上显示：有没有签的人，导出的平衡表逐格一致，签名列留空供手签。"""
        unsigned = _report()
        signed = replace(
            unsigned,
            balance_groups=tuple(
                replace(
                    group,
                    keeper_sign=Signoff(("张三", "李四")),
                    lines=tuple(
                        replace(
                            line,
                            user_sign=Signoff(("王五",)),
                            picker_sign=Signoff(("赵六",)),
                        )
                        for line in group.lines
                    ),
                )
                for group in unsigned.balance_groups
            ),
        )
        assert _balance_sheet(export_report_workbook(signed, ("balance",))) == _balance_sheet(
            export_report_workbook(unsigned, ("balance",))
        )
