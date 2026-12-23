"""峰结果汇总：解析规则、样品校验、汇总表、导出工作簿。

规则类用例用内存里合成的「词 + 表格线」，不依赖 PDF；端到端用例用代码画出来的合成报告
（peak_results_fixtures）。真实报告的对账用例默认跳过——仓库不放真实报告（文字层里有员工姓名），
本机有报告时用环境变量指过去即可运行：

    QUALITY_PEAK_RESULTS_SAMPLE_PDF=/path/报告.pdf uv run pytest tests/modules/quality/test_peak_results.py
"""

from __future__ import annotations

import io
import os
from collections.abc import Sequence
from datetime import datetime
from io import BytesIO
from pathlib import Path
from typing import Any, cast

import pdfplumber
import pytest
from openpyxl import Workbook, load_workbook
from openpyxl.worksheet.worksheet import Worksheet

from app.modules.quality.service.peak_results import (
    BLANK,
    CORNER,
    DEFAULT_MAIN,
    DEFAULT_RRT_DIGITS,
    DEFAULT_RRT_TOLERANCE,
    ParseError,
    Sample,
    name_key,
    sample_from_table,
    summarize,
    summary_rows,
)
from app.modules.quality.service.peak_results._extract import (
    ACQUIRED_RE,
    SAMPLE_NAME_RE,
    Char,
    Edge,
    Fragment,
    Word,
    build_fragment,
    column_role,
    continues_table,
    extract_tables,
    field_value,
    merge_fragments,
    split_glued,
)
from app.modules.quality.service.peak_results._workbook import (
    ACCENT_WARNING,
    NEUTRAL_600,
    PRIMARY_LIGHT,
    build_workbook_bytes,
    column_title,
    peak_label,
    summary_table,
    unnamed_rows,
)
from tests.modules.quality.peak_results_fixtures import (
    GLUED_COL_WIDTHS,
    GLUED_SAMPLE,
    OVERFLOW_COL_WIDTHS,
    OVERFLOW_SAMPLE,
    SAMPLE1_PAGE1,
    SAMPLE1_PAGE2,
    SAMPLE2,
    build_flush_glued_report_pdf,
    build_haf_glued_header_report_pdf,
    build_narrow_area_report_pdf,
    build_pdf_without_pct_column,
    build_report_pdf,
)

SMALL_REPORT = [
    ["", "名称", "保留时间(分钟)", "面积(微伏*秒)", "% 面积", "高度(微伏)"],
    ["1", "", "1.867", "30474", "0.32", "12480"],
    ["2", "杂质A", "13.109", "31804", "0.33", "2344"],
    ["3", "万古霉素B", "17.236", "7697478", "79.60", "575684"],
    ["Sum", "", "", "7759756", "", ""],
]
LABELS5 = ["", "名称", "保留时间", "面积", "%面积"]

# 几个批号的合成峰表：批1 和批2 的主峰保留时间不同（10.0 / 17.0），未命名峰 4.61/10.0 与 7.837/17.0 的 RRT 都是 0.461
BATCH_LABELS = ["", "名称", "保留时间", "面积", "% 面积"]
BATCH1 = [(1, "", "4.61", "100", "0.20"), (2, "杂质A", "7.64", "95", "0.19"), (3, "万古霉素B", "10.0", "49805", "99.61")]
BATCH2 = [(1, "", "7.837", "120", "0.24"), (2, "杂质A", "13.088", "85", "0.17"), (3, "万古霉素B", "17.0", "49795", "99.59")]
BATCH3 = [(1, "杂质A", "15.0", "90", "0.18"), (2, "万古霉素B", "20.0", "49910", "99.82")]

# 粘连用的表：面积列偏窄，8 位的面积紧挨着 % 面积；表头的「拖尾因子」「分离度」也粘住
GLUED_WIDTHS = (22, 50, 56, 50, 30, 26, 24)
GLUED_REPORT = [
    ["", "名称", "保留时间(分钟)", "面积(微伏*秒)", "% 面积", "拖尾因子", "分离度"],
    ["1", "", "1.867", "1304740", "1.65", "1.2", "3.3"],
    ["2", "万古霉素B", "17.236", "77692478", "98.27", "0.9", "11.8"],
    ["Sum", "", "", "78997218", "99.92", "", ""],
]
GLUED_PAIRS = [("拖尾因子", "分离度"), ("78997218", "99.92")]
DIGIT_PITCH = 0.533  # 照真实报告：同一个数里相邻两个字符之间都隔着这么宽
GLUED_SEAM = 2.0  # 粘连的两段文字之间的间隙：各自排版起点不同，比词内字距宽

# 合成报告（两个样品）按 3 位小数汇总后的各行：(行名, 峰名, 两个样品格子里的 % 面积)。
# 默认容差下，两个样品各有一个未命名峰（0.108 / 0.120），相差不到容差，并成一行
SYNTHETIC_TABLE: list[tuple[str, str, list[float | None]]] = [
    ("RRT 0.114（0.108~0.120）", "", [0.32, 0.36]),
    ("RRT 0.670（杂质B）", "杂质B", [None, None]),
    ("RRT 0.760（杂质A）", "杂质A", [0.33, 1.52]),
    ("RRT 1.000（万古霉素B）", "万古霉素B", [98.98, 98.1]),
    ("RRT 2.044（杂质C）", "杂质C", [0.38, None]),
]
# 同一份报告容差填 0（RRT 完全相同才同行）时的表
SYNTHETIC_TABLE_EXACT: list[tuple[str, str, list[float | None]]] = [
    ("RRT 0.108", "", [0.32, None]),
    ("RRT 0.120", "", [None, 0.36]),
    *SYNTHETIC_TABLE[1:],
]


def synthetic_table(
    cells: Sequence[Sequence[str]],
    col_w: Sequence[float] = (40, 50, 45, 34, 28, 34),
    left: float = 70.0,
    top: float = 50.0,
    row_h: float = 16.0,
    shifts: dict[tuple[int, int], tuple[float, float]] | None = None,
) -> tuple[list[Word], list[Edge], list[float], list[float]]:
    """把二维文本画成「词 + 表格线」，模拟一页 PDF。shifts = {(行, 列): (右移, 下移)}。"""
    xs = [left]
    for w in col_w:
        xs.append(xs[-1] + w)
    ys = [top]
    for _ in cells:
        ys.append(ys[-1] + row_h)
    words: list[Word] = []
    edges: list[Edge] = []
    for r, row in enumerate(cells):
        for c, text in enumerate(row):
            if not text:
                continue
            dx, dy = (shifts or {}).get((r, c), (0, 0))
            x0, t0 = xs[c] + 2 + dx, ys[r] + 4 + dy
            words.append({"text": text, "x0": x0, "x1": x0 + 5.5 * len(text), "top": t0, "bottom": t0 + 8})
    edges += [{"orientation": "v", "x0": x, "x1": x, "top": top, "bottom": ys[-1]} for x in xs]
    edges += [{"orientation": "h", "x0": left, "x1": xs[-1], "top": y, "bottom": y} for y in ys]
    return words, edges, xs, ys


def fragment(
    rows: Sequence[Sequence[str]], labels: Sequence[str], context_id: int = 1, pages: tuple[int, ...] = (1,)
) -> Fragment:
    """直接拼一个已切好的峰表段。"""
    return Fragment(
        page=pages[0], order=(pages[0], 0.0), labels=list(labels),
        rows=[list(r) for r in rows], context_id=context_id, pages=list(pages),
    )


def anchor_of(words: Sequence[Word]) -> float:
    """「保留时间(分钟)」表头词的竖直中心，即 build_fragment 的锚点。"""
    anchor = next(w for w in words if w["text"] == "保留时间(分钟)")
    return (float(anchor["top"]) + float(anchor["bottom"])) / 2


def chars_of(word: Word, pitch: float = 0.0) -> list[Char]:
    """把一个词拆成字符，模拟 PDF 的字符对象：每个字符宽 5.5，相邻字符之间留 pitch 的间隙。"""
    x = float(word["x0"])
    chars: list[Char] = []
    for ch in str(word["text"]):
        chars.append({"text": ch, "x0": x, "x1": x + 5.5, "top": word["top"], "bottom": word["bottom"]})
        x += 5.5 + pitch
    return chars


def with_chars(word: Word, pitch: float) -> tuple[Word, list[Char]]:
    """给词配上字符；词的右边界按字符实际占的宽度重算（字符之间留了间隙时会比画的时候宽）。"""
    chars = chars_of(word, pitch)
    return {**word, "x1": chars[-1]["x1"]}, chars


def chars_from(text: str, x0: float, width: float = 5.5, top: float = 54.0) -> list[Char]:
    """把文字摆成从 x0 起、每个字符宽 width 的一串字符（字间距为 0，像贴死的两段文字）。"""
    return [
        {"text": ch, "x0": x0 + i * width, "x1": x0 + (i + 1) * width, "top": top, "bottom": top + 8}
        for i, ch in enumerate(text)
    ]


def glued_table(
    cells: Sequence[Sequence[str]],
    top: float = 50.0,
    glue: Sequence[tuple[str, str]] = GLUED_PAIRS,
    pitch: float = DIGIT_PITCH,
    seam: float = GLUED_SEAM,
    widths: Sequence[float] = GLUED_WIDTHS,
) -> tuple[Fragment, Fragment]:
    """画一张表，把 glue 里的每对词并成一个词（两格文字首尾相接时 pdfplumber 就连成一个词）。

    并成一个词的两段文字各配字符：词内字间距 pitch，两段文字之间留 seam。
    返回 (带字符信息切出的表段, 不带字符信息切出的表段)。
    """
    words, edges, _, _ = synthetic_table(cells, col_w=widths, top=top)
    chars: list[Char] = []
    for left, right in glue:
        a = next(w for w in words if w["text"] == left)
        b = next(w for w in words if w["text"] == right)
        first = chars_of(a, pitch)
        second = chars_of({**b, "x0": first[-1]["x1"] + seam}, pitch)
        merged: Word = {
            "text": a["text"] + b["text"], "x0": a["x0"], "x1": second[-1]["x1"],
            "top": a["top"], "bottom": a["bottom"],
        }
        words = [w for w in words if w is not a and w is not b] + [merged]
        chars += first + second
    yc = anchor_of(words)
    return build_fragment(yc, words, edges, 1, chars), build_fragment(yc, words, edges, 1)


def batch(label: str, peaks: Sequence[tuple[int, str, str, str, str]], filename: str = "x.pdf") -> Sample:
    """用合成峰表造一个样品（批号 = label）。peaks = [(峰号, 名称, 保留时间, 面积, %面积)]。"""
    frag = fragment([[str(no), name, rt, area, pct] for no, name, rt, area, pct in peaks], BATCH_LABELS)
    frag.label = label
    return sample_from_table(frag, filename, "万古霉素B", 3)


def grid_values(ws: Worksheet, first_row: int, last_row: int, first_col: int, last_col: int) -> list[list[Any]]:
    """读一块单元格的值（含首尾行列）。"""
    return [[c.value for c in r[first_col - 1 : last_col]] for r in ws.iter_rows(min_row=first_row, max_row=last_row)]


# ── 切格：按表格线，不按文字对齐 ──


def test_table_is_cut_by_ruling_lines_not_by_text_alignment() -> None:
    """表头各格基线不齐（「保留时间」在上、「名称」偏下）时，仍按表格线正确切出每格。"""
    words, edges, xs, _ = synthetic_table(SMALL_REPORT, shifts={(0, 2): (0, -3), (0, 1): (0, 4)})
    frag = build_fragment(anchor_of(words), words, edges, 1)
    assert frag.labels == ["", "名称", "保留时间(分钟)", "面积(微伏*秒)", "% 面积", "高度(微伏)"]
    assert frag.rows == SMALL_REPORT[1:]
    assert frag.bbox == (xs[0], 50.0, xs[-1], 50.0 + 16.0 * len(SMALL_REPORT))


def test_peak_name_overflowing_its_cell_is_not_split() -> None:
    """峰名太长、溢出到左边峰号列时，整词仍归在「名称」列，不会被切成两半。"""
    words, edges, _, _ = synthetic_table(SMALL_REPORT, shifts={(3, 1): (-8, 0)})
    frag = build_fragment(anchor_of(words), words, edges, 1)
    assert frag.rows[2][0] == "3"
    assert frag.rows[2][1] == "万古霉素B"


def test_row_lines_broken_into_segments_are_still_recognised() -> None:
    """横线被竖线切成几段（有些导出工具就这样画）时，行照样切得出来。"""
    words, edges, xs, ys = synthetic_table(SMALL_REPORT)
    edges = [e for e in edges if e["orientation"] == "h"]
    for y in ys:
        for a, b in zip(xs, xs[1:], strict=False):
            edges.append({"orientation": "h", "x0": a, "x1": b, "top": y, "bottom": y})
    edges += [{"orientation": "v", "x0": x, "x1": x, "top": ys[0], "bottom": ys[-1]} for x in xs]
    frag = build_fragment(anchor_of(words), words, edges, 1)
    assert len(frag.rows) == 4


def test_column_lines_broken_into_segments_are_still_recognised() -> None:
    """竖线被按行切成小段（逐格描边的导出方式）时，表格的上下边界仍能拼出来，不会只读到表头。"""
    words, edges, xs, ys = synthetic_table(SMALL_REPORT)
    edges = [e for e in edges if e["orientation"] == "h"]
    for x in xs:
        for a, b in zip(ys, ys[1:], strict=False):
            edges.append({"orientation": "v", "x0": x, "x1": x, "top": a, "bottom": b})
    frag = build_fragment(anchor_of(words), words, edges, 1)
    assert frag.bbox == (xs[0], ys[0], xs[-1], ys[-1])
    assert frag.rows == SMALL_REPORT[1:]


# ── 粘连的文字：切开，但不能切错 ──


def test_glued_words_are_cut_at_the_column_line() -> None:
    """面积 78997218 和面积% 99.92 粘成 7899721899.92、表头「拖尾因子」「分离度」也粘成一个词时，
    按字符位置在列线前切开、各回各格；没有字符信息就切不了，只能原样保留。"""
    frag, plain = glued_table(GLUED_REPORT)
    assert plain.labels[5:] == ["拖尾因子分离度", ""]
    assert plain.rows[-1] == ["Sum", "", "", "7899721899.92", "", "", ""]
    assert frag.labels == GLUED_REPORT[0]
    assert frag.rows == [list(r) for r in GLUED_REPORT[1:]]


def test_glued_text_in_a_pdf_is_split_back_into_its_cells() -> None:
    """端到端：面积列偏窄，8 位的面积和 % 面积首尾相接连成一个词（合计行也是）——读出来仍各归各格，
    主峰面积、% 面积、合计行都是报告上印的数，校验不报警。"""
    data = build_narrow_area_report_pdf(GLUED_SAMPLE, GLUED_COL_WIDTHS)
    with pdfplumber.open(io.BytesIO(data)) as pdf:
        glued = [
            w["text"] for w in pdf.pages[0].extract_words()
            if w["text"].startswith(("78997218", "80301959"))
        ]
    assert glued == ["7899721898.27", "8030195999.92"], "夹具要真的复现粘连，否则这条用例什么也验不到"
    samples, failures = summarize([("窄列.pdf", data)], "万古霉素B", 3)
    assert failures == []
    (sample,) = samples
    assert [(p.name, p.area, p.pct_area) for p in sample.peaks] == [("", 1304740, 1.65), ("万古霉素B", 78997218, 98.27)]
    assert (sample.report_total_area, sample.status) == (80301959, "OK")


def test_long_number_overflowing_into_an_empty_cell_is_not_cut() -> None:
    """数字自己太长、越过列线溢到右边的空格子时字间距是均匀的：不切，整词仍是一个完整的数
    （78997218 若被劈成 7899721 和 8，主峰面积会少一位、% 面积会凭空多出 8）。"""
    cells = [GLUED_REPORT[0], ["Sum", "", "", "78997218", "", "", ""]]
    words, edges, _, _ = synthetic_table(cells, col_w=(22, 50, 56, 40, 30, 26, 24))
    number = next(w for w in words if w["text"] == "78997218")
    widened, chars = with_chars(number, DIGIT_PITCH)
    frag = build_fragment(anchor_of(words), [widened if w is number else w for w in words], edges, 1, chars)
    assert frag.rows == [["Sum", "", "", "78997218", "", "", ""]]


def test_long_number_overflowing_into_an_empty_cell_is_read_whole_from_a_pdf() -> None:
    """端到端：面积列更窄、右边的 % 面积留空——长数字越过列线也只是溢出到空格子，读出来还是报告上那个完整的数。"""
    data = build_narrow_area_report_pdf(OVERFLOW_SAMPLE, OVERFLOW_COL_WIDTHS)
    samples, failures = summarize([("窄列.pdf", data)], "万古霉素B", 3)
    assert failures == []
    (sample,) = samples
    main = sample.peaks[1]
    assert (main.name, main.area, main.pct_area) == ("万古霉素B", 78997218, None)
    assert (sample.report_total_area, sample.status) == (80301959, "OK")


def test_text_flush_against_its_neighbour_is_still_cut() -> None:
    """两段文字贴得连间隙都没有、字间距处处一样（真实报告里「分离度」就是左移到贴死「拖尾因子」）：
    表头按字符边界在竖线处切开，合计行的数字按「整数 + 小数」切开，照样各回各格；没有字符信息才切不了。"""
    frag, plain = glued_table(GLUED_REPORT, seam=DIGIT_PITCH)
    assert plain.labels[5:] == ["拖尾因子分离度", ""]
    assert plain.rows[-1] == ["Sum", "", "", "7899721899.92", "", "", ""]
    assert frag.labels == GLUED_REPORT[0]
    assert frag.rows == [list(r) for r in GLUED_REPORT[1:]]


def test_glued_numbers_are_not_split_before_a_leading_zero() -> None:
    """7269604 和 100.00 贴死成 7269604100.00 时，离竖线最近的字符边界会把它们切成 72696041 和 00.00——
    报告里的数不带前导零，这个切法不成立；要看竖线另一侧的边界，切成 7269604 和 100.00。"""
    xs = [200.0, 217.68, 269.76, 306.96, 340.0]  # 面积列 | % 面积列，照真实报告的列线
    x0, char_w = 231.36, 4.98  # 面积右对齐到这里；这个字体里数字和小数点都是 4.98 宽
    word: Word = {"text": "7269604100.00", "x0": x0, "x1": x0 + 13 * char_w, "top": 114.04, "bottom": 123.0}
    parts = split_glued([word], xs, chars_from(word["text"], x0, char_w, word["top"]))
    assert [p["text"] for p in parts] == ["7269604", "100.00"]
    assert (parts[0]["x1"], parts[1]["x0"]) == (x0 + 7 * char_w, x0 + 7 * char_w), "切点在竖线左侧 3.48 处的字符边界"
    assert (parts[0]["x0"], parts[1]["x1"]) == (x0, word["x1"]), "切开以后还是原来那个词的范围"


def test_header_seam_just_past_the_line_is_found() -> None:
    """「理论塔板数」自己就比列宽出一点，「分离度」紧跟着它：接缝落在竖线右边 1.56 处。
    只在竖线左边找最后一个字符边界会切成「理论塔板」和「数分离度」，要在线的两侧找。"""
    xs = [300.0, 323.88, 366.12, 394.44, 420.0]
    word: Word = {"text": "理论塔板数分离度", "x0": 327.48, "x1": 390.84, "top": 471.13, "bottom": 479.0}
    parts = split_glued([word], xs, chars_from(word["text"], word["x0"], 7.92, word["top"]), header=True)
    assert [p["text"] for p in parts] == ["理论塔板数", "分离度"]
    assert (parts[0]["x1"], parts[1]["x0"]) == (327.48 + 5 * 7.92, 327.48 + 5 * 7.92), "切点在竖线右侧"


def test_short_centred_header_label_glued_to_its_neighbour() -> None:
    """表头标签在自己的格子里居中、左右留白都比半个字宽多，「分离度」左移贴在它后面时，
    离竖线最近的字符边界在「分」的后面；按「切完后左边正好居中」找，才能切回「拖尾因子」和「分离度」。"""
    xs = [70.0, 110.0, 160.0, 220.0, 254.0, 290.0]  # 「拖尾因子」在 34 宽的格子里居中，左右各留 6
    word: Word = {"text": "拖尾因子分离度", "x0": 226.0, "x1": 264.5, "top": 54.0, "bottom": 62.0}
    parts = split_glued([word], xs, chars_from(word["text"], word["x0"]), header=True)
    assert [(p["text"], p["x0"], p["x1"]) for p in parts] == [
        ("拖尾因子", 226.0, 248.0), ("分离度", 248.0, 264.5),
    ]


def test_flush_glued_continuation_page_with_only_the_totals_row() -> None:
    """端到端，照真实报告里出过问题的样子：第 2 页只剩表头和 Sum 行，「分离度」贴死「拖尾因子」、
    「100.00」贴死面积（都没有更宽的接缝）。表头切得和第 1 页一样才算续表，合计行跟着并回去、
    面积和 % 面积各归各格，校验不报警——修复前这段续表会被当成另一张只有 Sum 行的表，报「没有可用的峰行」。"""
    data = build_flush_glued_report_pdf()
    with pdfplumber.open(io.BytesIO(data)) as pdf:
        glued = [
            w["text"] for w in pdf.pages[1].extract_words() if w["text"].startswith(("拖尾因子", "78997218"))
        ]
    assert glued == ["拖尾因子分离度", "78997218100.00"], "夹具要真的复现粘连，否则这条用例什么也验不到"
    samples, failures = summarize([("续页粘连.pdf", data)], "万古霉素B", 3)
    assert failures == []
    (sample,) = samples
    assert sample.pages == [1, 2], "第 2 页的合计行要并回第 1 页的表"
    assert [p.no for p in sample.peaks] == [1, 2]
    assert (sample.report_total_area, sample.status, sample.notes) == (78997218, "OK", [])


def test_haf_style_glued_header_keeps_pct_area_column() -> None:
    """端到端，照 HAF25 系报告的样子：「%」和「面积」是分开的两个词，「面积」又和「分离度」首尾相接
    连成一个词、大头落进「分离度」列——% 面积列仍要认得出来，样品照常解析出 % 面积和 RRT
    （修复前这样的报告每个样品都报「没有 % 面积列」）。"""
    data = build_haf_glued_header_report_pdf()
    with pdfplumber.open(io.BytesIO(data)) as pdf:
        words = [w["text"] for w in pdf.pages[0].extract_words()]
    assert "%" in words and "面积分离度" in words, "夹具要真的复现粘连，否则这条用例什么也验不到"
    samples, failures = summarize([("HAF表头.pdf", data)], "万古霉素B", 3)
    assert failures == []
    (sample,) = samples
    assert [(p.name, p.pct_area) for p in sample.peaks] == [
        ("Impurity E", 0.07), ("", 1.55), ("万古霉素B", 98.27),
    ]
    assert [p.rrt for p in sample.peaks] == [round(5.700 / 17.034, 3), round(7.856 / 17.034, 3), 1.0]
    assert (sample.report_total_area, sample.status, sample.notes) == (6616628, "OK", [])


def test_left_label_glued_into_right_column_is_cut_back() -> None:
    """「%面积」的「面积」和右边的「分离度」首尾相接连成一个词、整词的大头落在「分离度」列里（HAF25 表头）：
    词起头在 %面积 列、身子在分离度列，要在分离度列的左竖线附近切开，「面积」才回得到 %面积 列。"""
    xs = [79.3, 101.2, 157.4, 192.7, 229.3, 259.7, 287.9, 311.9, 354.1]  # 照 HAF25 报告的列线
    word: Word = {"text": "面积分离度", "x0": 242.04, "x1": 281.16, "top": 471.13, "bottom": 479.0}
    parts = split_glued([word], xs, chars_from(word["text"], 242.04, 39.12 / 5, 471.13), header=True)
    assert [p["text"] for p in parts] == ["面积", "分离度"]
    assert parts[0]["x1"] == parts[1]["x0"], "只切一处，两段相邻"
    assert parts[0]["x1"] < 259.7, "切点在本格左竖线附近"
    assert [column_role("% 面积", 4)] == ["pct"], "切开拼回表头以后认得出 %面积 列"


def test_label_hanging_over_its_left_line_is_not_two_labels() -> None:
    """标签比格子宽、居中后字头压过本格左竖线（压过不到一个字宽）的：只是标签往左溢了一点，
    不是左格粘过来的两段文字，不切（镜像切分要有「线左边放得下一个整字」的证据）。"""
    xs = [70.0, 110.0, 160.0, 220.0, 254.0, 290.0]
    word: Word = {"text": "分离度", "x0": 155.0, "x1": 179.0, "top": 54.0, "bottom": 62.0}  # 左竖线 160，字头只出头 5
    parts = split_glued([word], xs, chars_from(word["text"], 155.0), header=True)
    assert [p["text"] for p in parts] == ["分离度"]


def test_two_character_word_straddling_a_line_is_not_cut() -> None:
    """只有两个字符的词骑在列线上、两边都没有字间距可作参照：没有证据说明它是两段文字，不切。"""
    xs = [70.0, 110.0, 160.0, 200.0]
    a: Char = {"text": "A", "x0": 104.3, "x1": 109.8, "top": 70.0, "bottom": 78.0}
    b: Char = {"text": "B", "x0": 110.05, "x1": 115.55, "top": 70.0, "bottom": 78.0}
    word: Word = {"text": "AB", "x0": 104.3, "x1": 115.55, "top": 70.0, "bottom": 78.0}
    assert split_glued([word], xs, [a, b]) == [word]


def test_totals_row_on_its_own_page_joins_the_table_before_it() -> None:
    """第 2 页只剩表头和 Sum 行（文字粘住了）：表头切对才算上一张表的续表，合计行跟着并回去。"""
    header = GLUED_REPORT[0]
    page1, _ = glued_table([header, *GLUED_REPORT[1:3]], glue=())
    page2, _ = glued_table([header, GLUED_REPORT[3]], top=500.0)
    page2.page = 2
    tables = merge_fragments([page1, page2])
    assert [t.pages for t in tables] == [[1, 2]]
    sample = sample_from_table(tables[0], "x.pdf", "万古霉素B", 3)
    assert [p.no for p in sample.peaks] == [1, 2]
    assert (sample.report_total_area, sample.status) == (78997218, "OK")


def test_overflowing_peak_name_is_one_word_even_with_characters() -> None:
    """峰名太长、溢出到左边的峰号列或右边的保留时间列时，有字符信息也不切，整词仍归「名称」列。"""
    for shift in ((-8, 0), (30, 0)):
        words, edges, _, _ = synthetic_table(SMALL_REPORT, shifts={(3, 1): shift})
        name = next(w for w in words if w["text"] == "万古霉素B")
        widened, chars = with_chars(name, DIGIT_PITCH)
        frag = build_fragment(anchor_of(words), [widened if w is name else w for w in words], edges, 1, chars)
        assert frag.rows[2][:2] == ["3", "万古霉素B"], shift


def test_header_wider_than_its_column_is_one_word() -> None:
    """表头比列宽、居中后两边都压线（它不是和邻格粘住了）：仍是整词，照常认列。"""
    words, edges, _, _ = synthetic_table(SMALL_REPORT, col_w=(40, 50, 34, 50, 34, 34), shifts={(0, 2): (-7, 0)})
    label = next(w for w in words if w["text"] == "保留时间(分钟)")
    widened, chars = with_chars(label, DIGIT_PITCH)
    frag = build_fragment(anchor_of(words), [widened if w is label else w for w in words], edges, 1, chars)
    assert frag.labels == SMALL_REPORT[0]
    assert frag.rows == [list(r) for r in SMALL_REPORT[1:]]


# ── 认列、取数、主峰 ──


def test_columns_are_found_by_header_text() -> None:
    """列的位置或叫法变了（单位括注、多一列、顺序不同），仍按表头文字找对保留时间和 % 面积。"""
    frag = fragment(
        [
            ["杂质A", "13.109", "2344", "0.33", "31804", "2.4", ""],
            ["万古霉素B", "17.236", "575684", "79.60", "7697478", "", "1.2"],
        ],
        ["峰名称", "保留时间(min)", "高度", "面积%", "峰面积", "分离度", "拖尾因子"],
    )
    sample = sample_from_table(frag, "x.pdf", DEFAULT_MAIN, 3)
    a, main = sample.peaks
    assert (a.rt, a.pct_area, a.area) == (13.109, 0.33, 31804)
    assert (main.pct_area, main.area) == (79.60, 7697478)
    assert a.rrt == 0.761
    assert [p.no for p in sample.peaks] == [1, 2], "报告没有峰号列时按顺序编号"


def test_missing_required_column_is_reported() -> None:
    """表里没有 % 面积列时明确报错，而不是悄悄算一个或留空。"""
    frag = fragment([["1", "", "1.867", "30474", "12480"]], ["", "名称", "保留时间", "面积", "高度"])
    with pytest.raises(ParseError, match="%面积"):
        sample_from_table(frag, "x.pdf", DEFAULT_MAIN, 3)


def test_main_peak_matches_ignoring_spaces() -> None:
    """报告里写成「万古霉素 B」(中间带空格) 也要认得出是主峰。"""
    frag = fragment([["1", "万古霉素 B", "17.236", "100", "100.00"]], LABELS5)
    sample = sample_from_table(frag, "x.pdf", DEFAULT_MAIN, 3)
    assert sample.peaks[0].rrt == 1.0
    assert sample.main_name == "万古霉素 B", "主峰名照报告里的写法带回去"


def test_main_peak_accepts_several_names() -> None:
    """主峰名称可以填多个（逗号、分号或顿号隔开）：报告里写「Vancomycin B」或「万古霉素B」都认得出，默认值就同时带中英文。"""
    labels = LABELS5
    for name in ("Vancomycin B", "万古霉素 B"):
        rows = [["1", "杂质A", "13.109", "31804", "0.33"], ["2", name, "17.236", "7697478", "79.60"]]
        sample = sample_from_table(fragment(rows, labels), "x.pdf", DEFAULT_MAIN, 3)
        assert (sample.main.name, sample.main_name, sample.main.rrt) == (name, name, 1.0)
        assert sample.peaks[0].rrt == 0.761
    frag = fragment([["1", "Vancomycin B", "17.236", "7697478", "79.60"]], labels)
    for setting in ("Vancomycin B，万古霉素B", "Vancomycin B;万古霉素B", "Vancomycin B、万古霉素B"):
        assert sample_from_table(frag, "x.pdf", setting, 3).main.rrt == 1.0, setting


def test_main_peak_setting_ignores_case_and_punctuation() -> None:
    """主峰名称设置和报告里的峰名比较时也不分大小写、空格和标点：设置写 vancomycin-b，报告里是 Vancomycin B，照样认得出；
    主峰名用的是报告里的写法。"""
    frag = fragment([["1", "Vancomycin B", "17.236", "7697478", "79.60"]], LABELS5)
    sample = sample_from_table(frag, "x.pdf", "vancomycin-b", 3)
    assert (sample.main.name, sample.main_name, sample.main.rrt) == ("Vancomycin B", "Vancomycin B", 1.0)


def test_name_key_ignores_case_spaces_and_punctuation() -> None:
    """峰名的比对键不分大小写、空格、标点和全半角：impurity L / Impurity L / IMPURITY-L 是同一个键；
    「杂质A」和「Impurity A」不是同一个杂质，键必须不同；只有标点的峰名原样返回。"""
    same = ["Impurity L", "impurity L", "IMPURITY-L", "Impurity  L", "Ｉｍｐｕｒｉｔｙ　Ｌ", "impurity_l"]
    assert {name_key(x) for x in same} == {name_key("impurity l")}
    assert name_key("杂质A") != name_key("Impurity A")
    assert name_key("杂质 A") == name_key("杂质A")
    assert name_key("vancomycin b") == name_key("Vancomycin B")
    assert name_key("-") != name_key("/")


def test_missing_main_peak_lists_every_name_tried() -> None:
    """表里没有主峰时报错，把找过的名字和表里实际有的已命名峰都列出来；主峰名称只剩分隔符时明确说没指定。"""
    frag = fragment([["1", "杂质A", "13.109", "31804", "0.33"]], LABELS5)
    with pytest.raises(ParseError, match="没有找到主峰「万古霉素B」或「Vancomycin B」.*杂质A"):
        sample_from_table(frag, "x.pdf", DEFAULT_MAIN, 3)
    with pytest.raises(ParseError, match="没有指定主峰名称"):
        sample_from_table(frag, "x.pdf", " , ", 3)


def test_falls_back_to_filename_when_report_has_no_sample_name() -> None:
    """报告里没写样品名称时用文件名（去扩展名、去目录）当样品名，空名不会进汇总。"""
    frag = fragment([["1", "万古霉素B", "17.236", "100", "100.00"]], LABELS5)
    assert sample_from_table(frag, "C:\\报告\\SYN-009.pdf", DEFAULT_MAIN, 3).label == "SYN-009"
    assert sample_from_table(frag, ".pdf", DEFAULT_MAIN, 3).label == ".pdf"


# ── 跨页与多张表 ──


def test_page_break_continuation_and_new_table() -> None:
    """峰号接着上一页的是跨页续表；峰号从 1 重新开始或换了样品，就是另一张表。"""
    page1 = fragment([["1", "", "1.867", "30474", "0.32"], ["2", "", "2.084", "33356", "0.34"]], LABELS5)
    page2 = fragment([["3", "杂质A", "13.109", "31804", "0.33"]], LABELS5, pages=(2,))
    restarted = fragment([["1", "杂质A", "13.109", "31804", "0.33"]], LABELS5, pages=(2,))
    other_sample = fragment([["3", "杂质A", "13.109", "31804", "0.33"]], LABELS5, context_id=2, pages=(2,))
    assert continues_table(page1, page2)
    assert not continues_table(page1, restarted)
    assert not continues_table(page1, other_sample)
    merged = merge_fragments([page1, page2])
    assert len(merged) == 1
    assert [r[0] for r in merged[0].rows] == ["1", "2", "3"]
    assert merged[0].pages == [1, 2]
    assert [r[0] for r in page1.rows] == ["1", "2"], "合并不能改动原来的表段"
    assert len(merge_fragments([page1, restarted])) == 2
    assert merge_fragments([page1, restarted])[0].unjoined == [], "峰号从头再数的是另一张表，不是没接上的续表"


def test_continuation_whose_header_differs_but_columns_line_up_is_joined() -> None:
    """续页的表头和首页不完全一样（「拖尾因子」「分离度」粘成一个词没切开），但列线位置相同、
    认得出的列（峰号 / 名称 / 保留时间 / 面积 / % 面积）都一样：仍是同一张表的续表，并上来以后按首页的表头取数。"""
    header = GLUED_REPORT[0]
    page1, _ = glued_table([header, *GLUED_REPORT[1:3]], glue=())
    odd = [*header[:-2], "拖尾因子分离度", ""]  # 续页上这两格的表头粘成了一个词
    page2, _ = glued_table([odd, GLUED_REPORT[3]], glue=(), top=500.0)
    page2.page = 2
    assert page1.layout != page2.layout
    tables = merge_fragments([page1, page2])
    assert [t.pages for t in tables] == [[1, 2]]
    sample = sample_from_table(tables[0], "x.pdf", "万古霉素B", 3)
    assert (sample.report_total_area, sample.status) == (78997218, "OK")


def test_continuation_that_does_not_line_up_is_not_joined_and_the_table_warns() -> None:
    """续页多了一列、行却接着上一页：列对不上不能硬并，这一段自己成表。前一张表要带警告说明后面还有一段没接上——
    不然它缺了后面的峰和合计行，看起来却是「OK」。"""
    header = GLUED_REPORT[0]
    page1, _ = glued_table([header, *GLUED_REPORT[1:3]], glue=())
    page2, _ = glued_table([[*header, "s/n"], [*GLUED_REPORT[3], "5"]], glue=(), top=500.0, widths=(*GLUED_WIDTHS, 24))
    page2.page = 2
    tables = merge_fragments([page1, page2])
    assert [t.pages for t in tables] == [[1], [2]]
    sample = sample_from_table(tables[0], "x.pdf", "万古霉素B", 3)
    assert sample.status == "警告"
    assert any("第 2 页" in text and "没有接到" in text for _, text in sample.notes), sample.notes


def test_continuation_without_peak_numbers_needs_missing_total() -> None:
    """报告没有峰号列时：上一段没有合计行才当跨页续表，避免把两个样品拼成一个。"""
    labels = ["名称", "保留时间", "面积", "%面积"]
    open_ended = fragment([["甲", "1.0", "10", "10.00"]], labels)
    closed = fragment([["甲", "1.0", "10", "10.00"], ["合计", "", "10", "100.00"]], labels)
    nxt = fragment([["乙", "2.0", "90", "90.00"]], labels)
    assert continues_table(open_ended, nxt)
    assert not continues_table(closed, nxt)


def test_field_value_stops_at_the_next_label() -> None:
    """读样品名称时值里的空格要保留，遇到下一个「xxx:」字段就停。"""

    def word(text: str, x: float) -> Word:
        return {"text": text, "x0": x, "x1": x + 5 * len(text), "top": 10.0, "bottom": 18.0}

    line: dict[str, Any] = {
        "yc": 14.0,
        "words": [word("样品名称:", 0), word("HA-302B-2026-222", 40), word("发酵液", 130), word("采集者:", 150), word("某甲", 175)],
    }
    assert field_value(line, SAMPLE_NAME_RE) == "HA-302B-2026-222 发酵液"
    line = {
        "yc": 14.0,
        "words": [
            word("采集时间:", 0), word("2026/11/18", 40), word("22:43:18", 95), word("CST", 130),
            word("处理时间:", 150), word("2026/11/19", 180),
        ],
    }
    assert field_value(line, ACQUIRED_RE) == "2026/11/18 22:43:18 CST"


def test_column_role_rules() -> None:
    """表头识别规则：去单位、中英文都认、相对保留时间(RRT)不能当成保留时间。"""
    cases = {
        "名称": "name", "峰名称": "name", "Peak Name": "name", "保留时间(分钟)": "rt", "RT": "rt",
        "% 面积": "pct", "%Area": "pct", "面积%": "pct", "面积\n(微伏*秒)": "area", "峰面积": "area",
        "": "no", "峰号": "no", "#": "no", "相对保留时间": "col:相对保留时间", "s/n": "col:s/n",
    }
    for label, role in cases.items():
        assert column_role(label, 0) == role, label
    assert column_role("名称", 3) == "name", "名称列不在第一列也要认得"


def test_column_title_keeps_the_whole_name_and_stays_unique() -> None:
    """样品名转成汇总表的列名：重名加 (2)、(3)，空名用「样品N」；列名是单元格文字，不受页签 31 字符的限制。"""
    used = {CORNER}
    long_name = "A/B:C*sample-with-a-very-long-name-超过三十一个字符的批号"
    a = column_title(long_name, used, 1)
    b = column_title(long_name, used, 2)
    assert (a, b) == (long_name, long_name + "(2)")
    assert column_title("", used, 3) == "样品3"
    assert column_title(CORNER, used, 4) == CORNER + "(2)", "不能和左上角的表头重名"


# ── 校验：有问题必须报警，取整差不能误报 ──


def test_dropped_row_and_area_mismatch_raise_warnings() -> None:
    """漏读了一行（峰号跳号）或面积合计和报告对不上时，必须在备注里报警而不是静默通过。"""
    rows = [
        ["1", "", "1.867", "30474", "0.32"], ["3", "杂质A", "13.109", "31804", "0.33"],
        ["4", "万古霉素B", "17.236", "7697478", "79.60"], ["Sum", "", "", "8000000", ""],
    ]
    sample = sample_from_table(fragment(rows, LABELS5), "x.pdf", DEFAULT_MAIN, 3)
    messages = [text for _, text in sample.notes]
    assert sample.status == "警告"
    assert any("峰号不连续" in t for t in messages), messages
    assert any("对不上" in t for t in messages), messages


def test_rounding_difference_in_total_is_not_a_warning() -> None:
    """Empower 的面积取整显示，各峰相加和 Sum 行差几个单位属正常，不能当错误。"""
    rows = [
        ["1", "", "1.867", "10", "10.00"], ["2", "万古霉素B", "17.236", "89", "90.00"],
        ["Sum", "", "", "100", ""],
    ]
    sample = sample_from_table(fragment(rows, LABELS5), "x.pdf", DEFAULT_MAIN, 3)
    assert [t for level, t in sample.notes if level == "warn"] == []


# ── 端到端：PDF 字节 → 样品 ──


def test_pdf_is_read_back_exactly_as_drawn_across_pages_and_samples() -> None:
    """合成报告逐格对账：第 1 个样品跨页的两段拼回一张表，第 2 个样品单独成表，样品名称和采集时间读对。"""
    tables = extract_tables(build_report_pdf())
    assert len(tables) == 2
    first, second = tables
    assert first.pages == [1, 2], "第 1 页的 1-3 峰和第 2 页的 4-5 峰是同一张表"
    assert second.pages == [2]
    assert first.rows == [list(r) for r in SAMPLE1_PAGE1 + SAMPLE1_PAGE2]
    assert second.rows == [list(r) for r in SAMPLE2]
    assert (first.label, first.collected_at) == ("SYN-001 合成样品", "2026/11/18 22:43:18 CST")
    assert (second.label, second.collected_at) == ("SYN-002", "2026/11/19 08:05:00 CST")


def test_summarize_computes_rrt_and_keeps_blank_cells_blank() -> None:
    """RRT = 保留时间 / 主峰保留时间；报告里留空的面积、% 面积保持为空，不补 0；主峰自己是 1。"""
    samples, failures = summarize([("合成报告.pdf", build_report_pdf())], rrt_digits=3)
    assert failures == []
    assert len(samples) == 2
    s1, s2 = samples
    by_name = {p.name: p for p in s1.peaks if p.name}
    assert s1.main_name == "万古霉素B" and s1.main.rt == 17.236
    assert [p.rrt for p in s1.peaks] == [0.108, 0.761, 1.0, 0.67, 2.044]
    assert by_name["杂质B"].area is None and by_name["杂质B"].pct_area is None
    assert (by_name["万古霉素B"].area, by_name["万古霉素B"].pct_area) == (7697478, 98.98)
    assert s2.main is s2.peaks[0] and s2.main.rt == 17.301
    assert s2.peaks[2].rrt == 0.759, "杂质A 13.140 / 17.301"


def test_rrt_digits_default_to_two() -> None:
    """不指定小数位时 RRT 默认保留 2 位（汇总表按 RRT 值并行，位数少一点各批的未命名峰才对得到一起）。"""
    assert DEFAULT_RRT_DIGITS == 2
    samples, _ = summarize([("合成报告.pdf", build_report_pdf())])
    assert (samples[0].rrt_digits, samples[0].peaks[1].rrt, samples[0].peaks[4].rrt) == (2, 0.76, 2.04)


def test_summarize_uses_requested_digits() -> None:
    """小数位按请求来：要求保留 4 位时 RRT 就是四位小数的结果。"""
    samples, _ = summarize([("合成报告.pdf", build_report_pdf())], rrt_digits=4)
    assert (samples[0].peaks[1].rrt, samples[0].rrt_digits) == (0.7606, 4)


def test_clean_report_passes_integrity_checks() -> None:
    """干净的报告不报警：Sum 行与各峰相加只差 1、% 面积合计 100.01、峰号连续；留空的 % 面积只给提示。"""
    samples, _ = summarize([("合成报告.pdf", build_report_pdf())])
    s1 = samples[0]
    assert (s1.area_sum, s1.report_total_area, s1.pct_sum) == (7806550, 7806551, 100.01)
    assert (s1.peak_range, s1.status) == ("1-5", "OK")
    assert s1.notes == [("info", "这些峰在报告里 % 面积本来就是空的，已原样留空: 杂质B")], s1.notes
    assert samples[1].status == "OK" and samples[1].notes == []


def test_missing_pct_column_reports_that_sample_only() -> None:
    """没有 % 面积列的那份报告进失败列表并点名是哪个样品，原因说清缺哪一列。"""
    samples, failures = summarize([("缺列.pdf", build_pdf_without_pct_column())])
    assert samples == []
    assert len(failures) == 1
    assert failures[0][0] == "缺列.pdf"
    assert "SYN-003" in failures[0][1] and "%面积" in failures[0][1]


def test_one_bad_file_or_sample_does_not_hide_the_rest() -> None:
    """一批里有坏文件、有缺列的报告：其余样品照常解析，失败的两份各自带着原因回来。"""
    samples, failures = summarize([
        ("合成报告.pdf", build_report_pdf()),
        ("坏文件.pdf", b"not a pdf"),
        ("缺列.pdf", build_pdf_without_pct_column()),
    ])
    assert [s.label for s in samples] == ["SYN-001 合成样品", "SYN-002"]
    assert [f for f, _ in failures] == ["坏文件.pdf", "缺列.pdf"]
    assert "No /Root object" in failures[0][1], "坏文件的原因带 pdfminer 的原始报错，方便对着日志查"


# ── 汇总表：各批的峰怎么对到同一行 ──


def shown(table: Sequence[Any]) -> list[tuple[str, str, list[Any]]]:
    """汇总表各行按 (行名, 峰名, 各批格子) 摊开，方便比对。"""
    return [(r.label, r.name, r.cells) for r in table]


def test_named_peaks_match_by_name_and_unnamed_by_rrt() -> None:
    """杂质A 在三批里 RRT 各不相同（0.764/0.770/0.750），按名称并成一行、行首是平均值 0.761；
    两个未命名峰 4.61/10.0 和 7.837/17.0 算出来都是 0.461，落在同一行；批3 没有这个峰，格子里没有值；主峰行有标记。"""
    table = summary_table([batch("批1", BATCH1), batch("批2", BATCH2), batch("批3", BATCH3)], 3, 2)
    assert shown(table) == [
        ("RRT 0.461", "", [0.20, 0.24, None]),
        ("RRT 0.761（杂质A）", "杂质A", [0.19, 0.17, 0.18]),
        ("RRT 1.000（万古霉素B）", "万古霉素B", [99.61, 99.59, 99.82]),
    ]
    assert [r.is_main for r in table] == [False, False, True]


def test_unnamed_peaks_within_tolerance_share_a_row() -> None:
    """未命名峰 0.461 和 0.462 只差一位小数（同一个峰在不同批里保留时间漂了一点）：默认容差 0.03 内，并成一行，
    行首是平均值、括号里写上并进来的范围；各批的值归到同一格。"""
    near = [(1, "", "4.62", "110", "0.22"), (2, "万古霉素B", "10.0", "49890", "99.78")]
    table = summary_table([batch("批1", BATCH1), batch("批4", near)], 3, 2)
    assert shown(table)[0] == ("RRT 0.462（0.461~0.462）", "", [0.20, 0.22])
    assert peak_label(0.462, "", 3, {0.461, 0.462}) == "RRT 0.462（0.461~0.462）"


def test_zero_tolerance_keeps_unnamed_peaks_apart() -> None:
    """容差填 0 就回到「RRT 完全相同才同行」：0.461 和 0.462 各占一行，行名不带范围，各批的值不会串到一起。"""
    near = [(1, "", "4.62", "110", "0.22"), (2, "万古霉素B", "10.0", "49890", "99.78")]
    table = summary_table([batch("批1", BATCH1), batch("批4", near)], 3, 2, 0)
    assert shown(table)[:2] == [("RRT 0.461", "", [0.20, None]), ("RRT 0.462", "", [None, 0.22])]
    assert peak_label(0.462, "", 3, {0.462}) == "RRT 0.462", "只有一档 RRT 的行不带范围"


def test_peaks_beyond_tolerance_stay_in_separate_rows() -> None:
    """相差超过容差的未命名峰是不同的峰：0.461 和 0.500（差 0.039 > 0.03）各占一行。"""
    far = [(1, "", "5.0", "110", "0.22"), (2, "万古霉素B", "10.0", "49890", "99.78")]
    table = summary_table([batch("批1", BATCH1), batch("批5", far)], 3, 2)
    assert [(r.label, r.name) for r in table][:2] == [("RRT 0.461", ""), ("RRT 0.500", "")]


def test_two_peaks_of_one_batch_never_share_a_row() -> None:
    """同一批里有两个未命名峰（0.461 和 0.480，相差不到容差）：它们是两个不同的峰，不能因为容差并到一行；
    0.480 另起一行，别的批挨得近的峰照常接到这一行上。"""
    twin_impurities = [(1, "", "4.61", "100", "0.20"), (2, "", "4.80", "60", "0.12"), (3, "万古霉素B", "10.0", "49820", "99.68")]
    other = [(1, "", "4.61", "105", "0.21"), (2, "", "4.782", "70", "0.14"), (3, "万古霉素B", "10.0", "49790", "99.85")]
    table = summary_table([batch("批1", twin_impurities), batch("批2", other)], 3, 2)
    assert shown(table)[:3] == [
        ("RRT 0.461", "", [0.20, 0.21]),
        ("RRT 0.479（0.478~0.480）", "", [0.12, 0.14]),
        ("RRT 1.000（万古霉素B）", "万古霉素B", [99.68, 99.85]),
    ]


def test_drift_across_batches_is_followed() -> None:
    """同一个峰跨批慢慢漂（0.46 → 0.47 → 0.48，相邻两批都只差 0.01）：三批并成一行，范围是 0.460~0.480。"""
    drifting = [[(1, "", f"{4.6 + 0.1 * k:.1f}", "100", "0.21"), (2, "万古霉素B", "10.0", "49879", "99.79")] for k in range(3)]
    table = summary_table([batch(f"批{k + 1}", peaks) for k, peaks in enumerate(drifting)], 3, 2)
    assert shown(table)[0] == ("RRT 0.470（0.460~0.480）", "", [0.21, 0.21, 0.21])


def test_grouping_does_not_depend_on_batch_order() -> None:
    """各批加进来的先后不影响未命名峰怎么分行：换一批顺序，哪些 RRT 并在一行是一样的。"""
    specs = [
        [(1, "", "4.61", "100", "0.20"), (2, "", "4.80", "60", "0.12"), (3, "万古霉素B", "10.0", "49820", "99.68")],
        [(1, "", "4.62", "100", "0.20"), (2, "", "4.81", "60", "0.12"), (3, "万古霉素B", "10.0", "49820", "99.68")],
        [(1, "", "4.62", "100", "0.20"), (2, "", "4.79", "60", "0.12"), (3, "万古霉素B", "10.0", "49820", "99.68")],
        [(1, "", "7.85", "70", "0.14"), (2, "万古霉素B", "10.0", "49930", "99.86")],
    ]
    samples = [batch(f"批{k + 1}", peaks) for k, peaks in enumerate(specs)]

    def partitions(order: Sequence[int]) -> list[list[float]]:
        """按行号归并后的分组：每组是这一行的全部 RRT 值。"""
        row_of = unnamed_rows([samples[i] for i in order], DEFAULT_RRT_TOLERANCE)
        groups: dict[int, list[float]] = {}
        for value, row in row_of.items():
            groups.setdefault(row, []).append(value)
        return sorted(sorted(values) for values in groups.values())

    expected = partitions(range(len(samples)))
    assert expected == [[0.461, 0.462], [0.479, 0.48, 0.481], [0.785]]
    assert partitions([3, 1, 0, 2]) == expected
    assert partitions([2, 3, 1, 0]) == expected


def test_same_impurity_spelled_differently_is_one_row() -> None:
    """同一个杂质在不同批的报告里写法不同（impurity L / Impurity L）：并成一行，行名用出现最多的那种写法，
    不能因为大小写分成两行；其它写法放进 aliases 供页面提示。"""
    lower = [(1, "impurity L", "6.4", "90", "0.05"), (2, "万古霉素B", "10.0", "49810", "99.75")]
    upper = [(1, "Impurity L", "6.4", "90", "0.05"), (2, "万古霉素B", "10.0", "49810", "99.75")]
    table = summary_table([batch("批1", lower), batch("批2", upper), batch("批3", upper)], 3, 2)
    assert shown(table) == [
        ("RRT 0.640（Impurity L）", "Impurity L", [0.05, 0.05, 0.05]),
        ("RRT 1.000（万古霉素B）", "万古霉素B", [99.75, 99.75, 99.75]),
    ]
    assert [(r.name, r.aliases) for r in table] == [("Impurity L", ["impurity L"]), ("万古霉素B", [])]


def test_translated_names_are_not_merged() -> None:
    """「杂质A」和「Impurity A」只是看着像译文，不是同一个杂质（中文报告和英文报告是两套命名体系）：
    各占一行，也不算同一个峰的不同写法。"""
    cn = fragment([["1", "杂质A", "1.8", "90", "0.05"], ["2", "万古霉素B", "10.0", "49810", "99.75"]], LABELS5)
    en = fragment([["1", "Impurity A", "7.6", "90", "0.05"], ["2", "Vancomycin B", "10.0", "49810", "99.75"]], LABELS5)
    table = summary_table([sample_from_table(frag, "x.pdf", DEFAULT_MAIN, 3) for frag in (cn, en)], 3, 2)
    assert [(r.label, r.name) for r in table][:2] == [("RRT 0.180（杂质A）", "杂质A"), ("RRT 0.760（Impurity A）", "Impurity A")]
    assert all(r.aliases == [] for r in table)


def test_blank_in_report_and_missing_peak_both_have_no_value() -> None:
    """报告里 % 面积空着的峰、这批根本没有的峰，格子里都是没有值（写进 Excel 是「/」），不补 0。"""
    blank = [(1, "杂质A", "7.5", "90", ""), (2, "万古霉素B", "10", "100", "100.00")]
    table = summary_table([batch("批1", BATCH1), batch("批5", blank)], 3, 2)
    assert shown(table) == [
        ("RRT 0.461", "", [0.20, None]),
        ("RRT 0.757（杂质A）", "杂质A", [0.19, None]),
        ("RRT 1.000（万古霉素B）", "万古霉素B", [99.61, 100.0]),
    ]


def test_two_peaks_of_one_batch_in_one_row_are_joined() -> None:
    """一批里两个未命名峰取整后 RRT 相同（4.61 和 4.614，主峰 10.0）：落在同一行，两个值用「、」连着显示。"""
    twin = [(1, "", "4.61", "100", "0.20"), (2, "", "4.614", "25", "0.05"), (3, "万古霉素B", "10.0", "49875", "99.75")]
    table = summary_table([batch("批1", BATCH1), batch("批6", twin)], 3, 2)
    assert shown(table)[0] == ("RRT 0.461", "", [0.20, "0.20、0.05"])


def test_rows_are_sorted_by_rrt_and_named_first_on_a_tie() -> None:
    """行按 RRT 从小到大排；RRT 相同时已命名峰排在未命名峰前面。"""
    only_a = BATCH1[1:]
    tied = [(1, "万古霉素B", "20.0", "100", "100.00"), (2, "", "15.28", "1", "0.01")]  # 15.28/20.0 = 0.764
    table = summary_table([batch("批1", only_a), batch("批7", tied)], 3, 2)
    assert shown(table) == [
        ("RRT 0.764（杂质A）", "杂质A", [0.19, None]),
        ("RRT 0.764", "", [None, 0.01]),
        ("RRT 1.000（万古霉素B）", "万古霉素B", [99.61, 100.0]),
    ]


def test_label_format_follows_the_digit_setting() -> None:
    """行名里 RRT 的小数位跟着设置走。"""
    assert peak_label(0.461, "", 3) == "RRT 0.461"
    assert peak_label(0.764, "杂质A", 3) == "RRT 0.764（杂质A）"
    assert peak_label(1.0, "万古霉素B", 0) == "RRT 1（万古霉素B）"
    assert peak_label(0.46, "", 2, {0.46, 0.48}) == "RRT 0.46（0.46~0.48）", "并了几档的未命名峰带范围"
    assert peak_label(0.76, "杂质A", 2, {0.75, 0.77}) == "RRT 0.76（杂质A）", "已命名峰的范围不写进行名"


# ── 导出工作簿 ──


def _parsed(extra: Sequence[tuple[str, bytes]] = ()) -> tuple[list[Sample], list[tuple[str, str]]]:
    """合成报告（可再加几份文件）的解析结果，RRT 取 3 位小数。"""
    return summarize([("合成报告.pdf", build_report_pdf()), *extra], "万古霉素B", 3)


def _load(
    samples: Sequence[Sample], failures: Sequence[tuple[str, str]], tolerance: float = DEFAULT_RRT_TOLERANCE
) -> Workbook:
    """把解析结果导出成工作簿再读回来，供各用例核对。"""
    return load_workbook(BytesIO(build_workbook_bytes(samples, failures, "万古霉素B", 3, tolerance)))


def test_workbook_has_only_the_summary_sheet() -> None:
    """工作簿只有一页「汇总」：没有样品页、宽表和解析日志（逐峰明细在页面上点样品看）。"""
    assert _load(*_parsed()).sheetnames == ["汇总"]


def test_summary_sheet_is_peaks_against_batches() -> None:
    """汇总表是横向表：表头只有一行批号，行名「RRT 值（名称）」按 RRT 排，格子里是 % 面积、报告里空着的是「/」；
    内容和解析结果算出来的汇总表逐格一致（页面上显示的和导出的是同一张表）。"""
    samples, failures = _parsed()
    ws = _load(samples, failures)["汇总"]
    assert (ws["B4"].value, ws["C4"].value, ws["D4"].value) == (CORNER, "SYN-001 合成样品", "SYN-002")
    assert (ws["C5"].value, ws["D5"].value) == (0.32, 0.36), "表头下面紧跟着就是数据"
    assert "B4:B5" not in [str(r) for r in ws.merged_cells.ranges], "表头只有一行，没有上下合并的格子"
    assert (ws.freeze_panes, ws.auto_filter.ref) == ("C5", None), "冻结行名列和表头"
    got = [[ws.cell(row=r, column=c).value for c in (2, 3, 4)] for r in range(5, 10)]
    assert got == [[label, *(BLANK if v is None else v for v in cells)] for label, _, cells in SYNTHETIC_TABLE]
    assert ws.cell(row=10, column=2).value is None, "表下面没有多余的行"
    assert shown(summary_rows(samples, 3)) == SYNTHETIC_TABLE


def test_summary_sheet_follows_the_requested_tolerance() -> None:
    """解析接口和导出接口用的是同一个容差：容差 0 时两个未命名峰各占一行（RRT 0.108 / 0.120），默认容差并成一行。"""
    samples, failures = _parsed()
    assert shown(summary_rows(samples, 3, 0)) == SYNTHETIC_TABLE_EXACT
    ws = _load(samples, failures, 0)["汇总"]
    assert [ws.cell(row=r, column=2).value for r in (5, 6)] == ["RRT 0.108", "RRT 0.120"]
    assert (ws["C5"].value, ws["D5"].value, ws["C6"].value, ws["D6"].value) == (0.32, BLANK, BLANK, 0.36)


def test_source_file_names_are_not_written() -> None:
    """表里不写样品的来源文件名：列名只有批号，表下面的样品警告也只点名批号——文件名常常只是把一批样品名连起来
    念一遍，每列重复一遍又长又多余。只有没解析出来的文件才写文件名，那是唯一能认出它的名字。"""
    gappy = [(1, "", "4.61", "100", "0.20"), (3, "万古霉素B", "10.0", "49805", "99.61")]  # 峰号 1、3 不连续
    samples = [batch("批1", BATCH1, "甲.pdf"), batch("批8", gappy, "乙.pdf")]
    ws = _load(samples, [("丙.pdf", "not a pdf")])["汇总"]
    texts = [str(c.value) for row in ws.iter_rows() for c in row if c.value is not None]
    assert [ws.cell(row=4, column=c).value for c in (3, 4)] == ["批1", "批8"]
    assert not any(name in text for name in ("甲.pdf", "乙.pdf") for text in texts), "样品的来源文件名不进表"
    assert "批8: 峰号不连续（1-3），可能有行没读到" in texts
    assert any(text.startswith("丙.pdf 解析失败，没有进表: ") for text in texts)


def test_cells_hold_pct_area_or_a_centred_slash() -> None:
    """格子是 % 面积（数字、两位小数、右对齐）；没有值的格子是居中、灰色的「/」；主峰行高亮。"""
    ws = _load(*_parsed())["汇总"]
    assert (ws["C5"].value, ws["C5"].alignment.horizontal, ws["C5"].number_format) == (0.32, "right", "0.00")
    slash = ws["D6"]  # 杂质B 只在第 1 个样品里，第 2 个样品这一格没有值
    assert (slash.value, slash.alignment.horizontal, slash.number_format) == (BLANK, "center", "General")
    assert slash.font.color.rgb[-6:] == NEUTRAL_600
    assert ws["B8"].fill.fgColor.rgb[-6:] == PRIMARY_LIGHT, "主峰行（RRT 1.000（万古霉素B））高亮"
    assert ws["B7"].fill.fgColor.rgb[-6:] != PRIMARY_LIGHT


def test_nothing_is_written_under_a_clean_table() -> None:
    """所有文件都解析成功、没有警告时，表下面就是空的（提示级的备注也不写，免得占地方）。"""
    samples, failures = _parsed()
    assert samples[0].notes, "合成报告里有一个提示级备注"
    assert _load(samples, failures)["汇总"].cell(row=11, column=2).value is None


def test_failed_file_is_listed_under_the_table() -> None:
    """坏文件不拖累好文件：其余照常出表，坏文件和原因用警告色写在汇总表下面；全表是纯数值，没有公式。"""
    wb = _load(*_parsed([("坏文件.pdf", b"not a pdf")]))
    ws = wb["汇总"]
    assert ws.cell(row=10, column=2).value is None, "表和说明之间空一行"
    note = ws.cell(row=11, column=2)
    assert str(note.value).startswith("坏文件.pdf 解析失败，没有进表: "), note.value
    assert "No /Root object" in str(note.value)
    assert note.font.color.rgb[-6:] == ACCENT_WARNING
    assert ws.cell(row=12, column=2).value is None
    for sheet in wb.worksheets:
        for row in sheet.iter_rows():
            assert all(c.data_type != "f" for c in row), f"「{sheet.title}」里不该有公式"


def test_sample_warnings_are_written_under_the_table() -> None:
    """有警告的样品按顺序写在表下面、点名是哪一批；提示级的备注不写。"""
    gappy = [(1, "", "4.61", "100", "0.20"), (3, "万古霉素B", "10.0", "49805", "99.61")]  # 峰号 1、3 不连续
    samples = [batch("批1", BATCH1), batch("批8", gappy, "批8.pdf")]
    samples[0].notes.append(("info", "只是提示，不写进表"))
    ws = _load(samples, [])["汇总"]
    note = ws.cell(row=9, column=2)
    assert note.value == "批8: 峰号不连续（1-3），可能有行没读到"
    assert note.font.color.rgb[-6:] == ACCENT_WARNING
    assert ws.cell(row=10, column=2).value is None


def test_joined_values_are_pointed_out_under_the_table() -> None:
    """有格子连着两个值时，表下面用警告色说明是怎么回事。"""
    twin = [(1, "", "4.61", "100", "0.20"), (2, "", "4.614", "25", "0.05"), (3, "万古霉素B", "10.0", "49875", "99.75")]
    ws = _load([batch("批1", BATCH1), batch("批6", twin)], [])["汇总"]
    assert (ws["C5"].value, ws["D5"].value) == (0.2, "0.20、0.05")
    note = ws.cell(row=9, column=2)
    assert "连着" in str(note.value)
    assert note.font.color.rgb[-6:] == ACCENT_WARNING
    assert ws.cell(row=10, column=2).value is None


def test_same_batch_name_twice_gets_a_numbered_column() -> None:
    """两份报告里的样品名相同：总表里是两列，第二列的批号带 (2)，不会并成一列。"""
    ws = _load([batch("批1", BATCH1, "甲.pdf"), batch("批1", BATCH2, "乙.pdf")], [])["汇总"]
    assert [ws["C4"].value, ws["D4"].value] == ["批1", "批1(2)"]
    assert [ws.cell(row=5, column=c).value for c in (3, 4)] == [0.2, 0.24], "两个批的值各归各列"


# 三批里未命名峰跨批漂（0.460 / 0.461 / 0.462），impurity L 有两种写法：批1 小写、批2 和批3 首字母大写
SPELLING_BATCHES = [
    ("批1", [(1, "", "4.61", "100", "0.20"), (2, "impurity L", "6.4", "90", "0.05"), (3, "万古霉素B", "10.0", "49700", "99.75")]),
    ("批2", [(1, "", "4.62", "110", "0.22"), (2, "Impurity L", "6.4", "90", "0.05"), (3, "万古霉素B", "10.0", "49700", "99.75")]),
    ("批3", [(1, "", "4.60", "105", "0.21"), (2, "Impurity L", "6.4", "90", "0.05"), (3, "万古霉素B", "10.0", "49700", "99.75")]),
]


def test_merged_rows_and_spellings_are_explained() -> None:
    """表头说明写明容差和「同一批里挨得再近也分行」；并了几档 RRT 的未命名峰行名带范围；
    峰名有几种写法的在表下面用灰色交代（它不是警告）。"""
    ws = _load([batch(label, peaks) for label, peaks in SPELLING_BATCHES], [])["汇总"]
    assert "相差不超过 0.03 的并到一行" in str(ws["B3"].value)
    assert "同一批里挨得再近的两个峰也分行" in str(ws["B3"].value)
    assert "不分大小写、空格和标点" in str(ws["B3"].value)
    assert grid_values(ws, 5, 7, 2, 5) == [
        ["RRT 0.461（0.460~0.462）", 0.20, 0.22, 0.21],
        ["RRT 0.640（Impurity L）", 0.05, 0.05, 0.05],
        ["RRT 1.000（万古霉素B）", 99.75, 99.75, 99.75],
    ]
    note = ws.cell(row=9, column=2)
    assert note.value == ("同一个峰在报告里写法不同、已并到一行的（比较时不分大小写、空格和标点）: "
                          "Impurity L（也写作 impurity L）")
    assert note.font.color.rgb[-6:] == NEUTRAL_600, "是提示，不是警告色"
    assert ws.cell(row=10, column=2).value is None


def test_zero_tolerance_writes_the_old_rule_and_plain_row_names() -> None:
    """容差填 0：说明回到「RRT 相同才落在同一行」，行名不带范围，0.460 / 0.461 / 0.462 各占一行。"""
    ws = _load([batch(label, peaks) for label, peaks in SPELLING_BATCHES], [], 0)["汇总"]
    assert "RRT 相同才落在同一行" in str(ws["B3"].value)
    assert "相差不超过" not in str(ws["B3"].value)
    assert [ws.cell(row=r, column=2).value for r in range(5, 11)] == [
        "RRT 0.460", "RRT 0.461", "RRT 0.462", "RRT 0.640（Impurity L）", "RRT 1.000（万古霉素B）", None,
    ]


def test_tolerance_survives_rounding_at_the_boundary() -> None:
    """正好相差一个容差的两档（0.18 和 0.20，容差 0.02）算在容差内：浮点数里 0.20 − 0.18 比 0.02 大一个极小量，
    不能因此被当成超出；容差调到 0.01 就分行。"""
    low = [(1, "", "1.8", "100", "0.20"), (2, "万古霉素B", "10.0", "49800", "99.80")]
    high = [(1, "", "2.0", "100", "0.20"), (2, "万古霉素B", "10.0", "49800", "99.80")]
    samples = [batch("批1", low), batch("批2", high)]
    assert 0.2 - 0.18 > 0.02, "前提：这个差在浮点数里确实比 0.02 大一点"
    assert [r.label for r in summary_table(samples, 2, 2, 0.02)] == ["RRT 0.19（0.18~0.20）", "RRT 1.00（万古霉素B）"]
    assert len(summary_table(samples, 2, 2, 0.01)) == 3, "容差 0.01 时是两行"


# ── 真实报告对账（默认跳过，见文件头说明）──
REAL_REPORT = os.environ.get("QUALITY_PEAK_RESULTS_SAMPLE_PDF")
REAL_MAIN_RT = 17.236
REAL_LABEL = "HA-302B-2026-222 发酵液"

# 报告文本层里各列非空单元格的原文（第 1 页 1-15 峰 + 第 2 页 16-52 峰），用来逐列对账
_PDF_COLUMNS: dict[str, list[str]] = {
    "峰号": [str(i) for i in range(1, 53)] + ["Sum"],
    "名称": ["杂质E", "杂质RS1", "杂质1", "杂质L", "杂质RS2", "杂质B", "杂质A", "杂质F", "杂质2",
            "杂质G", "杂质H", "杂质3", "杂质4", "万古霉素B", "杂质M", "杂质I", "杂质J", "杂质D",
            "杂质5", "杂质RS3", "杂质K", "杂质C"],
    "保留时间": ["1.867 2.084 2.256 2.472 2.706 2.811 3.080 3.853 4.403 5.357 5.663 6.080 6.724 8.002 8.184 "
             "8.708 10.006 10.676 11.331 11.546 13.109 13.740 14.150 14.509 14.856 15.325 16.092 16.397 "
             "16.600 17.236 17.804 19.220 19.644 21.005 21.361 22.133 22.460 22.844 23.737 24.619 "
             "27.458 27.891 28.705 28.997 29.194 31.860 32.340 34.755 35.236 36.340 36.625 37.206"],
    "面积": ["30474 33356 43968 18026 20237 16044 17474 10799 170898 12160 61294 15567 14360 23967 14390",
            "11107 31417 35568 17932 219506 31804 90081 18316 12966 33553 18220 118001 35777 7697478 95235",
            "55703 49121 13007 15424 30502 35237 20509 10005 52689 118473 18861 51758 17919 13630 93474",
            "10183 36817 19634 12866 24973 9670761"],
    "%面积": ["0.32 0.34 0.45 0.19 0.21 0.17 0.18 0.11 1.77 0.13 0.63 0.16 0.15 0.25 0.15",
             "0.11 0.32 0.37 0.19 2.27 0.33 0.93 0.19 0.13 0.35 0.19 1.22 0.37 79.60 0.98 0.58 0.51",
             "0.13 0.16 0.32 0.36 0.21 0.10 0.54 1.23 0.20 0.54 0.19 0.14 0.97 0.11 0.38 0.20 0.13 0.26"],
    "高度": ["12480 9899 17535 4450 5610 4223 3122 1419 43349 2270 8352 2015 2310 2550 1559",
            "928 3019 3543 2689 19219 2344 7903 1425 1202 2028 1590 12008 2633 575684 6340 4907 5001",
            "801 894 2572 3159 1796 623 6397 15093 1722 3482 1924 1290 15614 1087 5213 3564 1286 1635"],
    "理论塔板数": ["17642 12067 17936 11299 14038 12572 9307 5123 30393 24515 16913 20917 27645 14046",
               "11853 25011 28538 33540 13594 36537 22098 47824 65657 41852 76205 111605 91406 127688",
               "141038 50671 413461 437756 252410 720569 288446 842282 1085202 223305 124678"],
    "分离度": ["3.3 2.4 2.7 2.5 1.1 2.4 4.5 3.5 8.0 2.0 2.4 3.9 5.9",
             "4.5 2.7 4.5 1.7 1.2 2.9 5.1 1.4 3.5 2.6 9.4 2.6 2.4 11.8 2.3 7.6 1.3 1.6"],
    "s/n": ["186 147 261 66 84 63 46 21 645 34 124 30 34 38 23",
            "14 45 53 40 286 35 118 21 18 30 24 179 39 8572 94 73 74 12 13 38 47 27 9 95 225 26 52 29",
            "19 232 16 78 53 19 24"],
    "拖尾因子": ["1.2 0.8 1.1 2.5 1.2 1.0 1.2", "1.2 0.9 2.3 1.0 1.3 2.0"],
}
PDF_COLUMNS = {k: " ".join(v).split() for k, v in _PDF_COLUMNS.items()}
COLUMN_ORDER = ["峰号", "名称", "保留时间", "面积", "%面积", "高度", "理论塔板数", "分离度", "s/n", "拖尾因子"]


@pytest.fixture(scope="module")
def real_report() -> bytes:
    """真实报告的内容；没配环境变量或文件不存在时跳过。"""
    if not REAL_REPORT or not Path(REAL_REPORT).is_file():
        pytest.skip("未设置 QUALITY_PEAK_RESULTS_SAMPLE_PDF，跳过真实报告对账")
    return Path(REAL_REPORT).read_bytes()


def test_real_report_every_column_matches_the_pdf_text_layer(real_report: bytes) -> None:
    """真实报告 52 个峰逐列对账：每一列非空单元格的原文顺序都和 PDF 文本层一致，跨页不丢行、不串列。"""
    tables = extract_tables(real_report)
    assert len(tables) == 1
    assert tables[0].pages == [1, 2]
    cells = tables[0].rows
    assert len(cells) == 53, "应为 52 个峰 + 1 行 Sum"
    for idx, name in enumerate(COLUMN_ORDER):
        got = [row[idx] for row in cells if row[idx].strip()]
        assert got == PDF_COLUMNS[name], f"第 {idx} 列（{name}）与报告原文不一致"


def test_real_report_sample_rrt_and_blanks(real_report: bytes) -> None:
    """真实报告：已命名 / 未命名峰全部保留，RRT 按万古霉素B（17.236）计算，报告里为空的格子保持为空。"""
    samples, failures = summarize([("报告.pdf", real_report)], rrt_digits=3)
    assert failures == []
    (sample,) = samples
    assert sample.label == REAL_LABEL
    assert sample.collected_at == datetime(2026, 11, 18, 22, 43, 18)
    assert [p.no for p in sample.peaks] == list(range(1, 53))
    assert [p.name for p in sample.peaks if p.name] == PDF_COLUMNS["名称"]
    assert sum(not p.name for p in sample.peaks) == 30
    assert sample.main.name == "万古霉素B" and sample.main.rrt == 1.0
    assert all(p.rrt == round(p.rt / REAL_MAIN_RT, 3) for p in sample.peaks)
    assert sample.peaks[20].rrt == 0.761, "杂质A 13.109 / 17.236"
    assert sample.peaks[48].rrt == 2.044, "杂质C 35.236 / 17.236"
    by_name = {p.name: p for p in sample.peaks if p.name}
    for name in ("杂质4", "杂质M"):
        assert by_name[name].pct_area is None and by_name[name].area is None
    assert (by_name["万古霉素B"].pct_area, by_name["万古霉素B"].area) == (79.60, 7697478)


def test_real_report_integrity_checks_and_workbook(real_report: bytes) -> None:
    """真实报告是完整的：面积合计与 Sum 行只差取整、% 面积合计 100.02，不应有警告；
    导出的汇总表 52 行、逐格与解析结果一致，主峰行高亮，坏文件写在表下面。"""
    samples, failures = summarize([("报告.pdf", real_report), ("坏文件.pdf", b"not a pdf")], rrt_digits=3)
    (sample,) = samples
    assert (sample.report_total_area, sample.area_sum, sample.pct_sum, sample.status) == (9670761, 9670760, 100.02, "OK")
    assert sample.notes, "空白的 % 面积应有提示，方便核对"
    ws = load_workbook(BytesIO(build_workbook_bytes(samples, failures, DEFAULT_MAIN, 3)))["汇总"]
    assert (ws["B4"].value, ws["C4"].value, ws.freeze_panes) == (CORNER, REAL_LABEL, "C5")
    order = sorted(sample.peaks, key=lambda p: (cast("float", p.rrt), not p.name))
    got = [[ws.cell(row=r, column=c).value for c in (2, 3)] for r in range(5, 57)]
    assert [g[0] for g in got] == [peak_label(cast("float", p.rrt), p.name, 3) for p in order], "行名按解析结果生成"
    assert len([g for g in got if isinstance(g[0], str) and "（" in g[0]]) == 22, "已命名峰 22 个（含主峰）"
    assert [g[1] for g in got] == [p.pct_area if p.pct_area is not None else BLANK for p in order]
    assert ws.cell(row=57, column=3).value is None, "表下面没有多余的行"
    by_no = {p.no: p for p in sample.peaks}
    main, impurity4, impurity_c = (5 + order.index(by_no[no]) for no in (30, 29, 49))
    assert ws.cell(row=main, column=2).value == "RRT 1.000（万古霉素B）"
    assert ws.cell(row=main, column=2).fill.fgColor.rgb[-6:] == PRIMARY_LIGHT, "主峰行高亮"
    assert ws.cell(row=impurity4, column=3).value == BLANK, "杂质4 的 % 面积在报告里为空，显示居中的「/」"
    assert ws.cell(row=impurity4, column=3).alignment.horizontal == "center"
    assert ws.cell(row=impurity_c, column=3).value == 0.38
    note = ws.cell(row=58, column=2)
    assert str(note.value).startswith("坏文件.pdf 解析失败，没有进表: "), note.value
    assert note.font.color.rgb[-6:] == ACCENT_WARNING
    assert ws.cell(row=59, column=2).value is None, "这份报告没有别的警告"
