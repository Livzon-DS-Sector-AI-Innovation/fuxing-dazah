"""导出工作簿：只有一页「汇总」——全部峰 x 批号 的横向表，格子里是 % 面积。

只写数值、不写公式；配色为深蓝表头 + 暖白隔行，打开即是最终结果，不依赖看表的人装插件。
解析失败的文件、有警告的样品写在表下面；逐峰的保留时间、面积和校验说明不导出，在页面上点样品查看。
"""

from __future__ import annotations

import unicodedata
from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from io import BytesIO
from typing import Any, Literal

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.worksheet import Worksheet

from app.modules.quality.lc_template_parser import active_sheet
from app.modules.quality.service.peak_results._extract import name_key
from app.modules.quality.service.peak_results._sample import (
    Sample,
    main_name_list,
    main_names_text,
)

# 字体名是写给「打开文件的电脑」看的，不是写给生成文件的服务器——质检员的电脑以 Windows 为主，
# 统一用雅黑；Mac 上没有这个字体时 Excel / WPS 会自动换成系统中文字体，不影响阅读。
FONT_NAME = "微软雅黑"
PRIMARY, PRIMARY_LIGHT = "1B2A4A", "D6E4F0"
NEUTRAL_900, NEUTRAL_600, NEUTRAL_200, NEUTRAL_100 = "37352F", "8C8A84", "E9E9E8", "F7F7F5"
ACCENT_WARNING = "D4820A"
TITLE_ROW, SUBTITLE_ROW, HEADER_ROW = 2, 3, 4
CORNER = "RRT（名称）＼批号"  # 汇总表左上角的表头：行是 RRT（名称），列是批号
BLANK = "/"  # 汇总表里没有值的格子（这批没有这个峰，或报告里 % 面积本来就是空的）显示的占位符
DEFAULT_RRT_TOLERANCE = 0.03  # 未命名峰的 RRT 相差不超过这么多就算同一个峰；0 = 要 RRT 完全相同
MAX_RRT_TOLERANCE = 0.5  # 容差填到这么大，0.5 和 1.0（主峰）都能并到一行，没有意义

FILL_HEADER = PatternFill("solid", fgColor=PRIMARY)
FILL_EMPH = PatternFill("solid", fgColor=PRIMARY_LIGHT)
FILL_ALT = PatternFill("solid", fgColor=NEUTRAL_100)
BORDER_HEADER = Border(bottom=Side(style="thin", color=NEUTRAL_200))

Kind = Literal["text", "num", "center"]
ALIGN: dict[Kind, str] = {"text": "left", "num": "right", "center": "center"}

Cell = float | str | None
"""汇总表格子里的值：一个值是数字，没有值是 None（写表时换成占位符），几个值是用「、」连起来的文本。"""


def font(size: float, bold: bool = False, color: str = NEUTRAL_900) -> Font:
    """统一字体；加粗和颜色按用途给。"""
    return Font(name=FONT_NAME, size=size, bold=bold, color=color)


@dataclass
class Col:
    """一列的写法：对齐方式、Excel 数字格式、估列宽用的显示函数、固定宽度。"""

    title: str
    kind: Kind = "text"
    fmt: str | None = None
    render: Callable[[Any], str] | None = None
    width: int | None = None


def display_len(text: str) -> int:
    """显示宽度：中文算 2，其它算 1。"""
    return sum(2 if unicodedata.east_asian_width(ch) in "WF" else 1 for ch in text)


def est_lines(text: Any, width: float) -> int:
    """估计文本在给定列宽下折成几行（用来定行高，避免文字被截）。"""
    total = 0
    for para in str(text).split("\n"):
        cur, n = 0, 1
        for ch in para:
            w = 2 if unicodedata.east_asian_width(ch) in "WF" else 1
            if cur + w > max(width - 1, 1):
                n, cur = n + 1, w
            else:
                cur += w
        total += n
    return total


def put(ws: Worksheet, row: int, col: int, value: Any) -> Any:
    """写单元格并返回它（供调用方接着设字体 / 填充）；以 = 开头的文本强制当文本，免得被 Excel 当成公式。"""
    c = ws.cell(row=row, column=col, value=value)
    if isinstance(value, str) and value.startswith("="):
        c.data_type = "s"
    return c


def sheet_frame(ws: Worksheet, title: str, subtitle: str, last_col: int) -> None:
    """每页统一的开头：B2 标题、第 3 行说明、留白边距、关掉网格线。"""
    ws.sheet_view.showGridLines = False
    ws.column_dimensions["A"].width = 3
    ws.row_dimensions[1].height = 15
    ws.merge_cells(start_row=TITLE_ROW, start_column=2, end_row=TITLE_ROW, end_column=last_col)
    c = ws.cell(row=TITLE_ROW, column=2, value=title)
    c.font = font(16, True, PRIMARY)
    c.alignment = Alignment(horizontal="left", vertical="center", wrap_text=True)
    ws.row_dimensions[TITLE_ROW].height = 32
    ws.merge_cells(start_row=SUBTITLE_ROW, start_column=2, end_row=SUBTITLE_ROW, end_column=last_col)
    c = ws.cell(row=SUBTITLE_ROW, column=2, value=subtitle)
    c.font = font(9, False, NEUTRAL_600)
    c.alignment = Alignment(horizontal="left", vertical="center", wrap_text=True)


def write_header(ws: Worksheet, header_rows: Sequence[Sequence[str]], merge_first: int = 0) -> None:
    """写 1~2 行表头；两行时开头 merge_first 列纵向合并。"""
    for r, labels in enumerate(header_rows):
        for j, text in enumerate(labels):
            c = put(ws, HEADER_ROW + r, 2 + j, text)
            c.font, c.fill, c.border = font(11, True, "FFFFFF"), FILL_HEADER, BORDER_HEADER
            c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    if len(header_rows) == 2:
        for j in range(merge_first):
            ws.merge_cells(
                start_row=HEADER_ROW, start_column=2 + j, end_row=HEADER_ROW + 1, end_column=2 + j
            )


def write_data(
    ws: Worksheet,
    start_row: int,
    rows: Sequence[Sequence[Any]],
    cols: Sequence[Col],
    highlight: set[int] | None = None,
    blank: str | None = None,
) -> None:
    """写数据区：隔行浅底、数字右对齐并套格式、highlight 里的行用主色强调。

    blank：数字列没有值时写的占位符（居中、灰色）；不传就留空。
    """
    for i, values in enumerate(rows):
        emph = highlight is not None and i in highlight
        for j, col in enumerate(cols):
            v = values[j] if j < len(values) else None
            gap = blank is not None and v is None and col.kind == "num"
            c = put(ws, start_row + i, 2 + j, blank if gap else v)
            c.font = font(11, emph, PRIMARY if emph else (NEUTRAL_600 if gap else NEUTRAL_900))
            c.fill = FILL_EMPH if emph else (FILL_ALT if i % 2 else PatternFill())
            c.alignment = Alignment(
                horizontal="center" if gap else ALIGN[col.kind], vertical="center", wrap_text=isinstance(v, str)
            )
            if col.kind == "num" and col.fmt and not gap:
                c.number_format = col.fmt


def write_notes(ws: Worksheet, start_row: int, lines: Sequence[tuple[str, str]], last_col: int) -> None:
    """表格下方的说明行；lines = (级别, 文本)，级别 warn 用琥珀色。行高按折行数给足，免得文字被截。"""
    total = sum(ws.column_dimensions[get_column_letter(c)].width or 8.43 for c in range(2, last_col + 1))
    for k, (level, text) in enumerate(lines):
        ws.merge_cells(start_row=start_row + k, start_column=2, end_row=start_row + k, end_column=last_col)
        c = ws.cell(row=start_row + k, column=2, value=text)
        c.font = font(9, False, ACCENT_WARNING if level == "warn" else NEUTRAL_600)
        c.alignment = Alignment(horizontal="left", vertical="top", wrap_text=True)
        ws.row_dimensions[start_row + k].height = max(16, 14 * est_lines(text, total) + 4)


def _col_width(ws: Worksheet, j: int) -> float:
    return ws.column_dimensions[get_column_letter(2 + j)].width or 8.43


def finish_sheet(
    ws: Worksheet,
    cols: Sequence[Col],
    header_rows: Sequence[Sequence[str]],
    data_rows: Sequence[Sequence[Any]],
    start_row: int,
    subtitle: str,
    freeze: int = 0,
    autofilter: bool = True,
) -> None:
    """定列宽/行高、冻结表头、加筛选。"""
    for j, col in enumerate(cols):
        if col.width:
            width = col.width
        else:
            width = 8
            for values in data_rows:
                v = values[j] if j < len(values) else None
                if v not in (None, ""):
                    width = max(width, display_len(col.render(v) if col.render else str(v)) + 2)
            head = max((display_len(r[j]) if j < len(r) else 0) for r in header_rows) if header_rows else 0
            width = min(max(width, min(head, 16) + 1), 40)
        ws.column_dimensions[get_column_letter(2 + j)].width = width
    for r, labels in enumerate(header_rows):
        lines = max([est_lines(t, _col_width(ws, j)) for j, t in enumerate(labels) if t] or [1])
        ws.row_dimensions[HEADER_ROW + r].height = max(28, 16 * lines + 6)
    for i, values in enumerate(data_rows):
        lines = max(
            [
                est_lines(v, _col_width(ws, j))
                for j, v in enumerate(values)
                if j < len(cols) and isinstance(v, str) and v
            ]
            or [1]
        )
        ws.row_dimensions[start_row + i].height = max(22, 16 * lines + 6)
    total = sum(_col_width(ws, j) for j in range(len(cols)))
    title = str(ws.cell(row=TITLE_ROW, column=2).value or "")
    ws.row_dimensions[TITLE_ROW].height = max(32, 22 * est_lines(title, total) + 10)
    ws.row_dimensions[SUBTITLE_ROW].height = max(20, 14 * est_lines(subtitle, total) + 6)
    anchor = get_column_letter(2 + freeze) if freeze else "A"
    ws.freeze_panes = f"{anchor}{start_row}"
    if autofilter and data_rows:
        first = HEADER_ROW + len(header_rows) - 1
        ws.auto_filter.ref = f"B{first}:{get_column_letter(1 + len(cols))}{start_row + len(data_rows) - 1}"


def column_title(label: str, used: set[str], index: int) -> str:
    """样品名转成汇总表的列名（批号）：重名加 (2)、(3)，空名用「样品N」。"""
    base = label.strip() or f"样品{index}"
    title, n = base, 2
    while title in used:
        title, n = f"{base}({n})", n + 1
    used.add(title)
    return title


def assign_columns(samples: Sequence[Sample]) -> None:
    """给每个样品定下在汇总表里的列名（批号）；页面预览和导出用的是同一套列名。"""
    used = {CORNER}
    for n, s in enumerate(samples, 1):
        s.column = column_title(s.label, used, n)


def pct_decimals(samples: Sequence[Sample]) -> int:
    """汇总表格子里 % 面积的显示位数：取各份报告里最多的（没有样品时按两位）。"""
    return max([s.pct_decimals for s in samples] or [2])


def fixed_fmt(decimals: int) -> str:
    """固定位数的 Excel 数字格式；至少 1 位，免得 0.04 显示成 0。"""
    return "0." + "0" * max(decimals, 1)


def _fixed_render(decimals: int) -> Callable[[Any], str]:
    return lambda v: f"{v:.{max(decimals, 1)}f}"


@dataclass
class SummaryRow:
    """汇总表的一行：一个峰（未命名峰按 RRT 并到一起）在各批里的 % 面积。"""

    label: str  # 行名「RRT 0.76（杂质A）」；未命名峰只有「RRT 0.46」，并了几档 RRT 的带范围「RRT 0.48（0.46~0.51）」
    name: str  # 峰名（各批里出现最多的写法）；未命名峰为空
    cells: list[Cell]  # 按样品顺序，和 Sample.column 一一对应
    is_main: bool  # 主峰行，导出时高亮
    aliases: list[str] = field(default_factory=list)  # 同一个峰在报告里的其它写法（已并到这一行）


@dataclass
class _PeakRow:
    """汇总表一行的累计：各批对它的叫法、各批算出的 RRT、每批格子里的值。"""

    names: Counter[str]
    rrts: list[float]
    values: set[float]  # 这一行里出现过的 RRT 值（未命名峰用来看并了多宽）
    cells: list[list[float | None]]


def peak_label(rrt: float, name: str, digits: int, span: Iterable[float] = ()) -> str:
    """总表的行名：RRT 值，有名称的用括号带在后面，如「RRT 0.76（杂质A）」；未命名峰只有「RRT 0.46」。

    未命名峰按容差并了好几档 RRT 的（span 是这几档的值），括号里写上范围：「RRT 0.48（0.46~0.51）」，
    一眼看得出这一行合并了多宽。
    """
    if name:
        return f"RRT {rrt:.{digits}f}（{name}）"
    values = set(span)
    if len(values) > 1:
        return f"RRT {rrt:.{digits}f}（{min(values):.{digits}f}~{max(values):.{digits}f}）"
    return f"RRT {rrt:.{digits}f}"


def grid_cell(pcts: Sequence[float | None], decimals: int) -> Cell:
    """总表的一个格子：这批在这个峰上的 % 面积。

    一个值就还是数字；没有值是 None（写表时换成占位符）；几个值（一批有两个峰落在同一行）用「、」连起来。
    """
    if not pcts:
        return None
    if len(pcts) == 1:
        return pcts[0]
    return "、".join(BLANK if v is None else f"{v:.{max(decimals, 1)}f}" for v in pcts)


def unnamed_rows(samples: Sequence[Sample], tolerance: float) -> dict[float, int]:
    """给每个出现过的未命名峰 RRT 值定行号，返回 {RRT 值: 行号}（行号按 RRT 从小到大）。

    同一个峰在不同批里保留时间会漂，RRT 差一点点。RRT 值从小到大一档一档往下接：相邻两档相差不超过容差，
    就接在同一行。但接上去会让同一批在这一行出现两次的就不接——同一批里的两个峰是两个不同的杂质，这时另起一行。
    同一档里本来就有同一批的两个峰（取整后相同）的照旧留在一行，格子里用「、」连着显示。
    容差是 0 时只有 RRT 完全相同的才同行。结果只取决于各档的值和每一档有哪些批，和样品的先后无关。
    """
    batches: dict[float, list[int]] = {}
    for i, s in enumerate(samples):
        for p in s.peaks:
            if not p.name and p.rrt is not None:
                batches.setdefault(p.rrt, []).append(i)
    row_of: dict[float, int] = {}
    rows: list[set[int]] = []
    previous: float | None = None
    for value in sorted(batches):
        here = set(batches[value])
        if rows and previous is not None and value - previous <= tolerance + 1e-9 and not rows[-1] & here:
            rows[-1].update(here)
        else:
            rows.append(here)
        row_of[value] = len(rows) - 1
        previous = value
    return row_of


def summary_table(
    samples: Sequence[Sample], digits: int, pct_dec: int, tolerance: float = DEFAULT_RRT_TOLERANCE
) -> list[SummaryRow]:
    """汇总表：全部峰 x 样品 的横向表，格子里是 % 面积，各行按 RRT 排序。

    已命名峰按名称对应各样品（不分大小写、空格和标点，见 name_key），行名里的 RRT 取各样品的平均值，
    峰名取出现最多的写法、其它写法放进 aliases；未命名峰没有名字可对，按算出来的 RRT 值对应，
    相邻两档相差不超过容差的落在一行、行名括号里写上范围（见 unnamed_rows）。
    """
    row_of = unnamed_rows(samples, tolerance)
    rows: dict[tuple[str, str | int], _PeakRow] = {}
    main_keys = {name_key(s.main_name) for s in samples}
    for i, s in enumerate(samples):
        for p in s.peaks:
            if p.rrt is None:
                continue  # sample_from_table 给每个峰都算了 RRT，到不了这里
            key: tuple[str, str | int] = ("name", name_key(p.name)) if p.name else ("rrt", row_of[p.rrt])
            row = rows.setdefault(
                key, _PeakRow(Counter(), [], set(), [[] for _ in samples])
            )
            row.names[p.name] += 1
            row.rrts.append(p.rrt)
            row.values.add(p.rrt)
            row.cells[i].append(p.pct_area)
    table: list[tuple[tuple[float, bool], SummaryRow]] = []
    for row in rows.values():
        mean = round(sum(row.rrts) / len(row.rrts), digits)
        spellings = [name for name, _ in row.names.most_common()]
        table.append(
            (
                (mean, not spellings[0]),
                SummaryRow(
                    label=peak_label(mean, spellings[0], digits, row.values),
                    name=spellings[0],
                    cells=[grid_cell(c, pct_dec) for c in row.cells],
                    is_main=name_key(spellings[0]) in main_keys,
                    aliases=spellings[1:],
                ),
            )
        )
    table.sort(key=lambda t: t[0])  # 按 RRT 排；RRT 相同时已命名峰排前面
    return [row for _, row in table]


def build_workbook(
    samples: Sequence[Sample], failures: Sequence[tuple[str, str]], main_name: str, digits: int,
    tolerance: float = DEFAULT_RRT_TOLERANCE,
) -> Workbook:
    """生成汇总工作簿：只有一页「汇总」，全部峰 x 批号 的横向表，格子里是 % 面积。

    tolerance 是未命名峰并行的 RRT 容差（见 unnamed_rows）。解析失败的文件、有警告的样品、连着几个值的格子
    写在表下面（没有就不写）；峰名有几种写法、已并到一行的，在表下面交代一声。
    """
    assign_columns(samples)
    pct_dec = pct_decimals(samples)
    n_peaks = sum(len(s.peaks) for s in samples)
    source = f"RRT = 保留时间 / 主峰{main_names_text(main_name_list(main_name))}保留时间，四舍五入保留 {digits} 位小数。"

    wb = Workbook()
    ws = active_sheet(wb)
    ws.title = "汇总"
    # 列名只用批号（报告里的样品名称）。一个文件里常有几个甚至十几个样品，文件名不过是把它们连起来念一遍，
    # 每列再写一遍既长又多余；样品靠批号识别，文件名只在「哪份文件没解析出来」时才需要。
    head = [CORNER] + [s.column for s in samples]
    cols = [Col(CORNER)] + [
        Col(s.column, "num", fixed_fmt(pct_dec), _fixed_render(pct_dec), 12) for s in samples
    ]
    table = summary_table(samples, digits, pct_dec, tolerance)
    rows: list[list[Cell]] = [[r.label, *r.cells] for r in table]
    subtitle = (
        f"行 = 峰，列 = 批号（报告里的样品名称），值为 %面积，没有值显示「{BLANK}」；主峰行高亮。"
        f"已命名峰按名称对应（不分大小写、空格和标点），行首 RRT 是各批的平均值；"
        + (
            f"未命名峰 RRT 相差不超过 {tolerance:g} 的并到一行，行首是各批的平均值、括号里是并进来的范围；"
            f"同一批里挨得再近的两个峰也分行。"
            if tolerance > 0
            else "未命名峰按算出来的 RRT 值对应，RRT 相同才落在同一行。"
        )
        + source
        + f"共 {len(samples)} 个批号、{n_peaks} 个峰。"
    )
    sheet_frame(ws, "液相峰结果汇总 - %面积", subtitle, 1 + len(cols))
    write_header(ws, [head])
    first_row = HEADER_ROW + 1
    write_data(ws, first_row, rows, cols, {i for i, r in enumerate(table) if r.is_main}, blank=BLANK)
    finish_sheet(ws, cols, [head], rows, first_row, subtitle, freeze=1, autofilter=False)
    notes = [("warn", f"{filename} 解析失败，没有进表: {reason}") for filename, reason in failures]
    notes += [("warn", f"{s.column}: {text}") for s in samples for level, text in s.notes if level == "warn"]
    if any(isinstance(c, str) for r in table for c in r.cells):
        notes.append(
            ("warn", "有的格子里连着几个值（用「、」隔开）：这一批有两个峰落在同一行，"
                     "比如 RRT 小数位太少、两个未命名峰取整后相同。")
        )
    merged = [(r.name, r.aliases) for r in table if r.aliases]
    if merged:
        notes.append(
            ("info", "同一个峰在报告里写法不同、已并到一行的（比较时不分大小写、空格和标点）: "
                     + "、".join(f"{name}（也写作 {'、'.join(aliases)}）" for name, aliases in merged))
        )
    write_notes(ws, first_row + len(rows) + 1, notes, 1 + len(cols))

    wb.properties.creator = "质量管理 · 峰结果汇总"
    return wb


def build_workbook_bytes(
    samples: Sequence[Sample], failures: Sequence[tuple[str, str]], main_name: str, digits: int,
    tolerance: float = DEFAULT_RRT_TOLERANCE,
) -> bytes:
    """生成工作簿并写进内存，供接口直接返回下载。"""
    buf = BytesIO()
    build_workbook(samples, failures, main_name, digits, tolerance).save(buf)
    return buf.getvalue()
