"""易制毒三表 Excel 导出（openpyxl → BytesIO）。

版式照手工「三表.xlsx」：标题/日期/表头的字体字号、合并区域、列宽行高、横向
打印；另附「现存量」sheet（各物品月末现存量，按月一列）。签名列留空供手签。
平衡表的数据来自飞书「月度平衡表」（平台不计算），入库表/出库表/现存量来自流水。
"""

from __future__ import annotations

import io
from collections.abc import Iterable, Sequence
from datetime import date
from decimal import Decimal, InvalidOperation

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.page import PageMargins
from openpyxl.worksheet.properties import PageSetupProperties
from openpyxl.worksheet.worksheet import Worksheet

from app.modules.warehouse.precursor.balance import SLASH, PrecursorReport

SHEET_INBOUND = "inbound"
SHEET_OUTBOUND = "outbound"
SHEET_BALANCE = "balance"
SHEET_STOCK = "stock"
SHEET_ALL = "all"
EXPORT_SHEETS: tuple[str, ...] = (
    SHEET_INBOUND,
    SHEET_OUTBOUND,
    SHEET_BALANCE,
    SHEET_STOCK,
)
_SHEET_TITLES: dict[str, str] = {
    SHEET_INBOUND: "入库表",
    SHEET_OUTBOUND: "出库表",
    SHEET_BALANCE: "平衡表",
    SHEET_STOCK: "现存量",
}

INBOUND_TITLE = "福清市易制毒化学品购买使用企业入库表"
OUTBOUND_TITLE = "福清市易制毒化学品购买使用企业出库表"
BALANCE_TITLE = "福清市易制毒化学品购买使用企业月度平衡表"
STOCK_TITLE = "易制毒化学品现存量汇总（月末）"

_DATE_FMT = "yyyy-mm-dd"
# 写入单元格的值类型（openpyxl 只接受这几类）
CellValue = float | str | date | None
_THIN = Side(style="thin")
_BORDER = Border(left=_THIN, right=_THIN, top=_THIN, bottom=_THIN)
_CENTER = Alignment(horizontal="center", vertical="center", wrap_text=True)
_PLAIN_CENTER = Alignment(horizontal="center", vertical="center")
_TITLE_FONT = Font(name="宋体", size=16, bold=True)
_HEADER_FONT = Font(name="宋体", size=12, bold=True)
_DATA_FONT = Font(name="宋体", size=11)
_BALANCE_TITLE_FONT = Font(name="宋体", size=11, bold=True)
_BALANCE_HEADER_FONT = Font(name="宋体", size=11, bold=True)
_BALANCE_HEADER_PLAIN_FONT = Font(name="宋体", size=11)
_DATE_FONT = Font(name="Times New Roman", size=12, bold=True)
_BALANCE_DATE_FONT = Font(name="Times New Roman", size=11, bold=True)
_PAGE_MARGIN = PageMargins(
    left=0.43, right=0.35, top=0.31, bottom=0.24, header=0.16, footer=0.20
)


def _num(text: str | None) -> float | str:
    """数量文本 → 数值；None（无值）→ ``/``。"""
    if text is None:
        return SLASH
    try:
        return float(Decimal(text))
    except InvalidOperation:
        return text


def _date(text: str | None) -> date | str:
    """ISO 日期文本 → 日期；空 → ``/``。"""
    if not text:
        return SLASH
    return date.fromisoformat(text)


def _write(ws: Worksheet, row: int, col: int, value: CellValue) -> None:
    """写单元格值；以 ``=`` 开头的文本强制按文本写入（openpyxl 默认会当成公式）。"""
    cell = ws.cell(row=row, column=col, value=value)
    if isinstance(value, str) and value.startswith("="):
        cell.data_type = "s"


def _put(
    ws: Worksheet,
    row: int,
    col: int,
    value: CellValue,
    *,
    font: Font,
    number_format: str = "General",
    align: Alignment = _CENTER,
) -> None:
    """写入单元格并套用字体/对齐/细边框/数字格式；日期值自动套日期格式。"""
    if isinstance(value, date) and number_format == "General":
        number_format = _DATE_FMT
    _write(ws, row, col, value)
    cell = ws.cell(row=row, column=col)
    cell.font = font
    cell.alignment = align
    cell.border = _BORDER
    cell.number_format = number_format


def _merge(
    ws: Worksheet,
    row: int,
    col: int,
    row_to: int | None,
    col_to: int | None,
    value: CellValue,
    *,
    font: Font,
    number_format: str = "General",
    align: Alignment = _CENTER,
    border: bool = True,
) -> None:
    """写值并合并区域；区域内每个格子都先写一遍，保证合并后边框完整。"""
    row_to = row if row_to is None else row_to
    col_to = col if col_to is None else col_to
    for r in range(row, row_to + 1):
        for c in range(col, col_to + 1):
            cell = ws.cell(row=r, column=c)
            cell.font = font
            cell.alignment = align
            if border:
                cell.border = _BORDER
            cell.number_format = number_format
    _write(ws, row, col, value)
    if row_to > row or col_to > col:
        ws.merge_cells(
            start_row=row, start_column=col, end_row=row_to, end_column=col_to
        )


def _page_setup(ws: Worksheet) -> None:
    """横向 A4、宽度缩放到一页、水平居中（与手工表打印方向一致）。"""
    ws.page_setup.orientation = "landscape"
    ws.page_setup.paperSize = ws.PAPERSIZE_A4
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0
    ws.sheet_properties.pageSetUpPr = PageSetupProperties(fitToPage=True)
    ws.print_options.horizontalCentered = True
    ws.page_margins = _PAGE_MARGIN


def _write_list_sheet(
    ws: Worksheet,
    *,
    title: str,
    title_height: float,
    header_height: float,
    row_height: float,
    widths: Sequence[float],
    headers: Sequence[str],
    rows: Iterable[Sequence[CellValue]],
    report_date: date,
) -> None:
    """入库表 / 出库表：标题 + 日期 + 单行表头 + 明细。"""
    last_col = len(headers)
    _merge(
        ws, 1, 1, None, last_col, title, font=_TITLE_FONT,
        align=_PLAIN_CENTER, border=False,
    )
    ws.row_dimensions[1].height = title_height
    _merge(
        ws, 2, last_col - 1, None, last_col, report_date,
        font=_DATE_FONT, number_format=_DATE_FMT, align=_PLAIN_CENTER, border=False,
    )
    ws.row_dimensions[2].height = 17
    for col, text in enumerate(headers, start=1):
        _put(ws, 3, col, text, font=_HEADER_FONT)
    ws.row_dimensions[3].height = header_height
    for index, values in enumerate(rows, start=4):
        for col, value in enumerate(values, start=1):
            _put(ws, index, col, value, font=_DATA_FONT)
        ws.row_dimensions[index].height = row_height
    for col, width in enumerate(widths, start=1):
        ws.column_dimensions[get_column_letter(col)].width = width
    _page_setup(ws)


def _write_inbound(ws: Worksheet, report: PrecursorReport) -> None:
    _write_list_sheet(
        ws,
        title=INBOUND_TITLE,
        title_height=18,
        header_height=30,
        row_height=25,
        widths=(18.68, 13.61, 7.88, 7.6, 12.88, 14.0, 28.12, 21.3),
        headers=(
            "备案证号", "品名", "数量", "单位", "时间",
            "购货单据号", "供货商", "仓管员签名\n（两人签名）",
        ),
        rows=(
            (
                row.cert_display, row.name, _num(row.qty), row.unit,
                _date(row.date), row.doc_no, row.supplier, None,
            )
            for row in report.inbound_rows
        ),
        report_date=report.end_date,
    )


def _write_outbound(ws: Worksheet, report: PrecursorReport) -> None:
    _write_list_sheet(
        ws,
        title=OUTBOUND_TITLE,
        title_height=35,
        header_height=33,
        row_height=24,
        widths=(18.4, 9.75, 7.6, 7.3, 12.2, 12.5, 15.62, 21.38, 16.88),
        headers=(
            "备案证号", "品名", "数量", "单位", "时间", "购货单据号", "领料部门",
            "仓管员签名\n（两人签名）", "使用单位\n签名",
        ),
        rows=(
            (
                row.cert_display, row.name, _num(row.qty), row.unit,
                _date(row.date), row.doc_no, row.dept, None, None,
            )
            for row in report.outbound_rows
        ),
        report_date=report.end_date,
    )


def _write_balance(ws: Worksheet, report: PrecursorReport) -> None:
    """平衡表：两行表头（购买入库量 / 出库量 各跨列），每个批次组纵向合并。"""
    _merge(ws, 1, 1, None, 15, BALANCE_TITLE, font=_BALANCE_TITLE_FONT, border=False)
    ws.row_dimensions[1].height = 27
    _merge(
        ws, 2, 14, None, 15, report.end_date, font=_BALANCE_DATE_FONT,
        number_format=_DATE_FMT, border=False,
    )
    ws.row_dimensions[2].height = 16

    bold, plain = _BALANCE_HEADER_FONT, _BALANCE_HEADER_PLAIN_FONT
    _merge(ws, 3, 1, 4, None, "备案证号", font=bold)
    _merge(ws, 3, 2, 4, None, "上月\n转存", font=plain)
    _merge(ws, 3, 3, None, 7, "购买入库量", font=bold)
    _merge(ws, 3, 8, None, 14, "出库量", font=bold)
    _merge(ws, 3, 15, 4, None, "本月\n节余", font=bold)
    for col, text in enumerate(
        ("品名", "数量", "单位", "仓管员签名\n（两人签名）", "入库\n时间"), start=3
    ):
        _put(ws, 4, col, text, font=bold)
    for col, text in enumerate(
        ("品名", "数量", "单位", "去向", "使用人\n签名", "领料员\n签名", "出库\n时间"), start=8
    ):
        _put(ws, 4, col, text, font=bold)
    ws.row_dimensions[3].height = 20
    ws.row_dimensions[4].height = 31

    data = _DATA_FONT
    row = 5
    for group in report.balance_groups:
        first, last = row, row + len(group.lines) - 1
        _merge(ws, first, 1, last, None, group.cert_display, font=data)
        _merge(ws, first, 2, last, None, _num(group.opening), font=data)
        if group.has_inbound:
            _merge(ws, first, 3, last, None, group.display_name, font=data)
            _merge(ws, first, 4, last, None, _num(group.inbound_qty), font=data)
            _merge(ws, first, 5, last, None, group.unit, font=data)
            _merge(ws, first, 6, last, None, None, font=data)  # 仓管员签名留空
            _merge(
                ws, first, 7, last, None, _date(group.inbound_date),
                font=data, number_format=_DATE_FMT,
            )
        for offset, line in enumerate(group.lines):
            current = first + offset
            if not group.has_inbound:
                for col, value in enumerate(
                    (group.display_name, SLASH, SLASH, SLASH, SLASH), start=3
                ):
                    _put(ws, current, col, value, font=data)
            has_outbound = line.qty is not None
            _put(ws, current, 8, group.display_name, font=data)
            _put(ws, current, 9, _num(line.qty), font=data)
            _put(ws, current, 10, group.unit if has_outbound else SLASH, font=data)
            _put(
                ws, current, 11,
                (line.dept or None) if has_outbound else SLASH, font=data,
            )
            _put(ws, current, 12, None if has_outbound else SLASH, font=data)  # 使用人签名
            _put(ws, current, 13, None if has_outbound else SLASH, font=data)  # 领料员签名
            if not has_outbound:
                _put(ws, current, 14, SLASH, font=data)
            elif line.date_from == line.date_to:
                _put(ws, current, 14, _date(line.date_from), font=data, number_format=_DATE_FMT)
            else:
                _put(ws, current, 14, line.date_text, font=data)
            _put(ws, current, 15, _num(line.balance), font=data)
            ws.row_dimensions[current].height = 30
        row = last + 1

    widths = (18.75, 6.6, 9.16, 6.38, 4.55, 12.98, 11.0, 8.94, 8.75, 4.75, 14.12, 8.9, 8.8, 11.75, 6.75)
    for col, width in enumerate(widths, start=1):
        ws.column_dimensions[get_column_letter(col)].width = width
    _page_setup(ws)


def _write_stock(ws: Worksheet, report: PrecursorReport) -> None:
    """现存量：物品 × 月份；空白 = 当月没有有出入库的批次。"""
    months = report.stock_months
    last_col = 2 + max(len(months), 1)
    _merge(ws, 1, 1, None, last_col, STOCK_TITLE, font=Font(name="宋体", size=14, bold=True), border=False)
    ws.row_dimensions[1].height = 24
    _put(ws, 2, 1, "物品", font=_HEADER_FONT)
    _put(ws, 2, 2, "单位", font=_HEADER_FONT)
    for col, month in enumerate(months, start=3):
        _put(ws, 2, col, month, font=_HEADER_FONT)
    ws.row_dimensions[2].height = 20
    row = 3
    for item in report.stock_items:
        _put(ws, row, 1, item.name, font=_DATA_FONT, align=Alignment(horizontal="left", vertical="center"))
        _put(ws, row, 2, item.unit, font=_DATA_FONT)
        for col, month in enumerate(months, start=3):
            value = item.values.get(month)
            _put(ws, row, col, None if value is None else _num(value), font=_DATA_FONT)
        ws.row_dimensions[row].height = 20
        row += 1
    note = ws.cell(
        row=row + 1, column=1,
        value="口径：按入库/出库流水计算，当月有出入库的批次在该月末的结存之和；空白 = 当月无出入库批次。",
    )
    note.font = Font(name="宋体", size=10, color="666666")
    ws.column_dimensions["A"].width = 16
    ws.column_dimensions["B"].width = 8
    for col in range(3, last_col + 1):
        ws.column_dimensions[get_column_letter(col)].width = 12
    _page_setup(ws)


_WRITERS = {
    SHEET_INBOUND: _write_inbound,
    SHEET_OUTBOUND: _write_outbound,
    SHEET_BALANCE: _write_balance,
    SHEET_STOCK: _write_stock,
}


def export_report_workbook(report: PrecursorReport, sheets: Sequence[str]) -> bytes:
    """生成 Excel；``sheets`` 为需要的表（见 ``EXPORT_SHEETS``），含 ``all`` 或为空时导出全部。"""
    wb = Workbook()
    default = wb.active
    if default is not None:
        wb.remove(default)
    selected = (
        EXPORT_SHEETS
        if not sheets or SHEET_ALL in sheets
        else tuple(key for key in EXPORT_SHEETS if key in sheets)
    )
    for key in selected:
        _WRITERS[key](wb.create_sheet(title=_SHEET_TITLES[key]), report)
    buffer = io.BytesIO()
    wb.save(buffer)
    return buffer.getvalue()


def export_filename(report: PrecursorReport, sheets: Sequence[str]) -> str:
    """导出文件名：``易制毒三表-2026-11.xlsx`` / ``易制毒平衡表-2026-11.xlsx``。"""
    label = report.period_label
    if not sheets or SHEET_ALL in sheets or len(sheets) > 1:
        return f"易制毒三表-{label}.xlsx"
    return f"易制毒{_SHEET_TITLES.get(sheets[0], '三表')}-{label}.xlsx"
