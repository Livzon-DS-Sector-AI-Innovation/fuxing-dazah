"""峰结果汇总测试用的合成报告：用 PyMuPDF 画一份 Empower 样式的 PDF（样品信息 + 带框线的峰结果表）。

仓库不放真实报告——报告文字层里有员工姓名。这里画出来的结构和真实导出一致，覆盖解析器依赖的
全部特征：表头「名称」「保留时间」「% 面积」、按行列画的表格线、两行高的表头格、跨页续表、
Sum 合计行、一份 PDF 里的多个样品、相邻两格文字首尾相接连成一个词。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import cast

import pymupdf

HEADERS = ("", "名称", "保留时间\n(分钟)", "面积\n(微伏*秒)", "% 面积", "高度\n(微伏)")
COL_WIDTHS = (34, 96, 86, 100, 60, 86)
X0 = 40.0
HEAD_H, ROW_H = 22.0, 14.0
LINE_LEAD = 10.5  # 表头居中时两行文字基线的间距，和 insert_text 自己换行的行距一样
FONT, FONT_SIZE = "china-s", 8

SAMPLE1_PAGE1 = (
    ("1", "", "1.867", "30474", "0.32", "12480"),
    ("2", "杂质A", "13.109", "31804", "0.33", "2344"),
    ("3", "万古霉素B", "17.236", "7697478", "98.98", "575684"),
)
SAMPLE1_PAGE2 = (
    ("4", "杂质B", "11.546", "", "", "19219"),
    ("5", "杂质C", "35.236", "46794", "0.38", "5213"),
    ("Sum", "", "", "7806551", "", ""),
)
SAMPLE2 = (
    ("1", "万古霉素B", "17.301", "9000000", "98.10", "600000"),
    ("2", "", "2.084", "33356", "0.36", "9899"),
    ("3", "杂质A", "13.140", "140000", "1.52", "2344"),
    ("Sum", "", "", "9173356", "", ""),
)
# 面积列偏窄的报告：8 位的面积（每个数字 8pt 宽）会越过列线。右边格子里有字时两格文字首尾相接，
# pdfplumber 把它们连成一个词；右边格子是空的时候，数字只是溢出到空格子里。
GLUED_COL_WIDTHS = (34, 96, 86, 66, 60, 86)  # 面积文字和 % 面积文字之间隔 2pt
OVERFLOW_COL_WIDTHS = (34, 96, 86, 60, 60, 86)  # 面积文字越过列线 6pt
GLUED_SAMPLE = (
    ("1", "", "1.867", "1304740", "1.65", "12480"),
    ("2", "万古霉素B", "17.236", "78997218", "98.27", "575684"),
    ("Sum", "", "", "80301959", "99.92", ""),
)
OVERFLOW_SAMPLE = (
    ("1", "", "1.867", "1304740", "", "12480"),
    ("2", "万古霉素B", "17.236", "78997218", "", "575684"),
    ("Sum", "", "", "80301959", "", ""),
)
# 续页粘连的报告（照真实报告里出过问题的样子）：表头多了「拖尾因子」「分离度」两列，各格文字像 Empower 那样居中。
# 第 2 页只剩表头和 Sum 行，而且「分离度」左移到贴死「拖尾因子」、「100.00」左移到贴死面积——
# 两处都是字间距处处一样、没有更宽的接缝（见 build_flush_glued_report_pdf）。
FLUSH_HEADERS = ("", "名称", "保留时间\n(分钟)", "面积\n(微伏*秒)", "% 面积", "拖尾因子", "分离度")
FLUSH_COL_WIDTHS = (34, 96, 86, 72, 60, 40, 40)
FLUSH_PAGE1 = (
    ("1", "", "1.867", "1304740", "1.65", "1.2", "3.3"),
    ("2", "万古霉素B", "17.236", "77692478", "98.27", "0.9", "11.8"),
)
FLUSH_PAGE2 = (("Sum", "", "", "78997218", "100.00", "", ""),)
# HAF25 系报告的表头（照真实报告的毛病画）：「%」和「面积」之间有格间距，文本层里是分开的两个词；
# 「分离度」左移到贴住「面积」，两段文字连成一个词、整词的大头落进「分离度」列（见 build_haf_glued_header_report_pdf）。
HAF_HEADERS = ("", "名称", "保留时间\n(分钟)", "面积\n(微伏*秒)", "% 面积", "分离度")
HAF_COL_WIDTHS = (34, 96, 86, 100, 40, 32)
HAF_PAGE = (
    ("1", "Impurity E", "5.700", "4567", "0.07", ""),
    ("2", "", "7.856", "12073", "1.55", "2.5"),
    ("3", "万古霉素B", "17.034", "6599988", "98.27", "11.8"),
    ("Sum", "", "", "6616628", "99.89", ""),
)


def draw_sample_info(page: pymupdf.Page, name: str, acquired: str, y: float) -> None:
    """画「样品信息」里的两行：样品名称（后面跟着别的字段，值里带空格）和采集时间。"""
    page.insert_text((X0, y), f"样品名称: {name} 采集者: 测试员", fontname="china-s", fontsize=9)
    page.insert_text((X0, y + 14), f"采集时间: {acquired}", fontname="china-s", fontsize=9)


def text_width(text: str) -> float:
    """一行文字用夹具的字体画出来有多宽（这个字体里汉字、数字、字母都是 8pt 等宽）。"""
    return float(pymupdf.get_text_length(text, fontname=FONT, fontsize=FONT_SIZE))


def draw_peak_table(
    page: pymupdf.Page,
    rows: Sequence[Sequence[str]],
    y: float,
    header: Sequence[str] = HEADERS,
    col_widths: Sequence[float] = COL_WIDTHS,
    shifts: Mapping[tuple[int, int], float] | None = None,
    centre_header: bool = False,
) -> float:
    """在页面 (X0, y) 处画一张带框线的表：首行表头（可用换行分两行），其后是数据行。返回表格底边的 y。

    文字默认靠左画（离格子左边线 2pt）；centre_header=True 时表头文字像 Empower 那样在自己格子里居中。
    shifts = {(行, 列): 左右挪动的距离}，行 0 是表头，用来把某一格的文字挪到贴住左边的文字。
    """
    xs = [X0]
    for w in col_widths:
        xs.append(xs[-1] + w)
    ys = [y, y + HEAD_H]
    for _ in rows:
        ys.append(ys[-1] + ROW_H)
    page.insert_text((X0, y - 10), "峰结果", fontname="china-s", fontsize=10)
    for r, row in enumerate([header, *rows]):
        for c, text in enumerate(row):
            if text:
                dx = (shifts or {}).get((r, c), 0.0)
                if r == 0 and centre_header:
                    for i, part in enumerate(text.split("\n")):
                        page.insert_text(
                            (xs[c] + (col_widths[c] - text_width(part)) / 2 + dx, ys[r] + 10 + i * LINE_LEAD),
                            part, fontname=FONT, fontsize=FONT_SIZE,
                        )
                else:
                    page.insert_text((xs[c] + 2 + dx, ys[r] + 10), text, fontname=FONT, fontsize=FONT_SIZE)
    for x in xs:
        page.draw_line((x, ys[0]), (x, ys[-1]), width=0.5)
    for yy in ys:
        page.draw_line((xs[0], yy), (xs[-1], yy), width=0.5)
    return ys[-1]


def _new_document() -> pymupdf.Document:
    """pymupdf.open 没有类型标注，包一层把返回类型收窄。"""
    return pymupdf.open()  # type: ignore[no-untyped-call]


def _pdf_bytes(doc: pymupdf.Document) -> bytes:
    """把文档写成 PDF 字节（tobytes 同样没有类型标注）。"""
    return cast("bytes", doc.tobytes())  # type: ignore[no-untyped-call]


def build_report_pdf() -> bytes:
    """两页、两个样品的报告，两份都是「干净」的（校验不报警）。

    第 1 个样品 5 个峰跨页（第 1 页 1-3 峰、第 2 页 4-5 峰 + Sum），用来验证跨页续表；
    其中杂质B 的面积 / % 面积留空，Sum 行比各峰相加大 1（照真实报告的取整差）。
    第 2 个样品在第 2 页接着排，3 个峰里有未命名的，主峰排在最前。
    """
    doc = _new_document()
    page1 = doc.new_page()
    draw_sample_info(page1, "SYN-001 合成样品", "2026/11/18 22:43:18 CST", 60)
    draw_peak_table(page1, SAMPLE1_PAGE1, y=130)
    page2 = doc.new_page()
    bottom = draw_peak_table(page2, SAMPLE1_PAGE2, y=60)
    draw_sample_info(page2, "SYN-002", "2026/11/19 08:05:00 CST", bottom + 40)
    draw_peak_table(page2, SAMPLE2, y=bottom + 100)
    return _pdf_bytes(doc)


def build_narrow_area_report_pdf(
    rows: Sequence[Sequence[str]], col_widths: Sequence[float], name: str = "SYN-004 窄列"
) -> bytes:
    """一页、一个样品，各列按 col_widths 画（用来把面积列画得偏窄，见 GLUED_COL_WIDTHS / OVERFLOW_COL_WIDTHS）。"""
    doc = _new_document()
    page = doc.new_page()
    draw_sample_info(page, name, "2026/11/19 10:00:00 CST", 60)
    draw_peak_table(page, rows, y=130, col_widths=col_widths)
    return _pdf_bytes(doc)


def build_flush_glued_report_pdf() -> bytes:
    """一页半、一个样品的报告：第 1 页是干净的表头和峰 1-2，第 2 页是续页，只剩表头和 Sum 行。

    续页上照真实报告的毛病画：「分离度」左移到贴死「拖尾因子」，Sum 行的「100.00」左移到贴死面积
    （见 FLUSH_PAGE2 上方的说明）。第 1 页同样的表头是分开的两个词，所以两页的表头要切得一样才认得出是续表。
    """
    doc = _new_document()
    page1 = doc.new_page()
    draw_sample_info(page1, "SYN-005 续页粘连", "2026/11/19 11:00:00 CST", 60)
    draw_peak_table(page1, FLUSH_PAGE1, y=130, header=FLUSH_HEADERS, col_widths=FLUSH_COL_WIDTHS, centre_header=True)
    xs = [X0]
    for w in FLUSH_COL_WIDTHS:
        xs.append(xs[-1] + w)

    def centred(col: int, text: str) -> float:
        return xs[col] + (FLUSH_COL_WIDTHS[col] - text_width(text)) / 2

    head_shift = (
        centred(5, "拖尾因子") + text_width("拖尾因子") - centred(6, "分离度")
    )  # 「分离度」的左端挪到「拖尾因子」的右端
    sum_shift = xs[3] + 2 + text_width("78997218") - centred(4, "100.00")  # 「100.00」的左端挪到面积的右端
    page2 = doc.new_page()
    draw_peak_table(
        page2, FLUSH_PAGE2, y=60, header=FLUSH_HEADERS, col_widths=FLUSH_COL_WIDTHS, centre_header=True,
        shifts={(0, 6): head_shift, (1, 4): sum_shift},
    )
    return _pdf_bytes(doc)


def build_pdf_without_pct_column() -> bytes:
    """没有「% 面积」列的报告：解析必须明确报错，而不是悄悄算一个或留空。"""
    doc = _new_document()
    page = doc.new_page()
    draw_sample_info(page, "SYN-003", "2026/11/19 09:00:00 CST", 60)
    draw_peak_table(
        page,
        [("1", "万古霉素B", "17.236", "7697478"), ("Sum", "", "", "7697478")],
        y=130,
        header=("", "名称", "保留时间\n(分钟)", "面积\n(微伏*秒)"),
        col_widths=(34, 96, 86, 100),
    )
    return _pdf_bytes(doc)


def build_haf_glued_header_report_pdf() -> bytes:
    """一页、一个样品的报告，表头照 HAF25 系报告的毛病画：「% 面积」居中、文本层里「%」和「面积」是分开的
    两个词（中间是真实的空格字符），「分离度」左移到贴住「面积」（隔 2pt，pdfplumber 把它们连成一个词），
    整词的大头落进「分离度」列。修复前 % 面积列的表头只剩「%」，每个样品都报「没有 % 面积列」。
    """
    doc = _new_document()
    page = doc.new_page()
    draw_sample_info(page, "SYN-006 HAF表头", "2026/11/19 12:00:00 CST", 60)
    xs = [X0]
    for w in HAF_COL_WIDTHS:
        xs.append(xs[-1] + w)

    def centred(col: int, text: str) -> float:
        return xs[col] + (HAF_COL_WIDTHS[col] - text_width(text)) / 2

    shift = centred(4, "% 面积") + text_width("% 面积") + 2.0 - centred(5, "分离度")
    draw_peak_table(
        page, HAF_PAGE, y=130, header=HAF_HEADERS, col_widths=HAF_COL_WIDTHS,
        centre_header=True, shifts={(0, 5): shift},
    )
    return _pdf_bytes(doc)
