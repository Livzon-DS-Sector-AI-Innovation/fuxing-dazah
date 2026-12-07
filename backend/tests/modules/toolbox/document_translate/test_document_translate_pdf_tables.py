"""PDF 重排输出的表格结构：合并单元格、跨页拼接、单列表补回、页脚、表头泄漏、假列。

法规类 PDF（Word 导出）的表格有几类 PyMuPDF find_tables() 覆盖不到的形态：Conditions /
Documentation 清单是整行合并的单列行、清单跨页时被页边切断、带页码的页脚、文字底下的白色
底纹矩形。这里用合成 PDF 逐个还原真实文件里的版式（细填充矩形做线、表格首行文字顶比边框
线高 1.05 磅），断言抽取出的结构与生成的 Word。
"""

import re
from pathlib import Path
from typing import cast

import pymupdf
import pytest
from docx import Document
from docx.document import Document as DocxDocument
from docx.oxml.ns import qn

from app.modules.toolbox.tools.document_translate._engine.cli import run_pipeline
from app.modules.toolbox.tools.document_translate._engine.config import Settings
from app.modules.toolbox.tools.document_translate._engine.pdf.build import build_docx
from app.modules.toolbox.tools.document_translate._engine.pdf.extract import (
    Block,
    extract_pdf,
)
from app.modules.toolbox.tools.document_translate._engine.pdf.tables import (
    Cell,
    Row,
    rebuild_grid,
)

_LEFT, _RIGHT = 64.0, 553.0                      # 表格外框左右边界（A4 正文宽度，同真实 EDQM 文件）
_COLS = (_LEFT, 326.0, 398.0, 496.0, _RIGHT)     # 四列表的列边界：描述 / Conditions / 文件 / 类型
_PITCH = 12.7                                    # 11 磅正文的行距
_ASCENT = {False: 11.83, True: 11.77}            # Helvetica 11 磅：基线到文字包围盒顶的距离（常规 / 粗体）
_TEXT_RAISE = 1.05                               # Word 导出的表格首行文字顶比表格边框线高出的量

_HEADER = (["4.1 Change in the manufacturing process"], ["Conditions"], ["Specific", "documentation"], ["Type of", "change"])
_HEADER_2 = (["4.2 Change in batch size"], ["Conditions"], ["Specific", "documentation"], ["Type of", "change"])


# ── 合成 PDF：按 Word 导出的方式画线写字 ──────────────────────────────────────


def _rule(page, x0: float, y0: float, x1: float, y1: float, fill=(0, 0, 0)) -> None:
    """画一条线：Word 导出 PDF 里表格线是 0.5 磅高的黑色填充矩形。"""
    page.draw_rect(pymupdf.Rect(x0, y0, x1, y1), color=None, fill=fill, width=0)


def _write(page, x: float, top: float, lines, bold: bool = False, size: float = 11.0) -> None:
    """从文字包围盒顶 top 起逐行写字，行距同 11 磅正文。"""
    for i, line in enumerate(lines):
        page.insert_text((x, top + _ASCENT[bold] * size / 11 + i * _PITCH), line,
                         fontsize=size, fontname="hebo" if bold else "helv")


def _boxed_table(page, ys, cols=_COLS, merged=(), fill=(0, 0, 0)) -> None:
    """画有框表：ys 是各行边界，merged 里的行不画内部竖线（整行合并）。fill 是线的颜色。"""
    for y in ys:
        _rule(page, cols[0], y - 0.25, cols[-1], y + 0.25, fill=fill)
    for r in range(len(ys) - 1):
        _rule(page, cols[0] - 0.25, ys[r], cols[0] + 0.25, ys[r + 1], fill=fill)
        _rule(page, cols[-1] - 0.25, ys[r], cols[-1] + 0.25, ys[r + 1], fill=fill)
        if r not in merged:
            for x in cols[1:-1]:
                _rule(page, x - 0.25, ys[r], x + 0.25, ys[r + 1], fill=fill)


def _cell(page, r: int, c: int, lines, ys, bold: bool = False, cols=_COLS) -> None:
    """在单元格 (ys[r], ys[r+1]) × (cols[c], cols[c+1]) 里写字。"""
    _write(page, cols[c] + 5, ys[r] - _TEXT_RAISE, lines, bold)


def _footer(page, no: int, total: int) -> None:
    _write(page, 496, 809, [f"Page {no} of {total}"], size=8)


def _save(doc, tmp_path: Path, name: str) -> str:
    path = str(tmp_path / name)
    doc.save(path)
    doc.close()
    return path


def _table_blocks(blocks) -> list[Block]:
    return [b for b in blocks if b.kind == "table"]


def _cell_text(block: Block, r: int) -> list[str]:
    """抽取结果第 r 行的非空单元格文本（已合并的整行只有一格）。"""
    return [c for c in block.rows[r] if c]


def _docx_row_spans(table, r: int) -> list[int]:
    """Word 表格第 r 行每个实际单元格的跨列数（1 = 普通单元格）。"""
    spans = []
    for tc in table.rows[r]._tr.tc_lst:
        gs = tc.tcPr.find(qn("w:gridSpan"))
        spans.append(int(gs.get(qn("w:val"))) if gs is not None else 1)
    return spans


def _docx_col_widths(table) -> list[int]:
    """Word 表格各列宽度（twip）。"""
    return [int(g.get(qn("w:w"))) for g in table._tbl.tblGrid.findall(qn("w:gridCol"))]


def _usable_twips(doc: DocxDocument) -> float:
    """正文可用宽度（twip）。默认模板的页宽/页边距都有值，断言只为给类型检查收窄。"""
    section = doc.sections[0]
    width, left, right = section.page_width, section.left_margin, section.right_margin
    assert width is not None and left is not None and right is not None
    return (width - left - right) / 635   # 1 twip = 635 EMU


def _grid_table_pdf(tmp_path: Path) -> str:
    """一页：四列表 = 表头 + 一行数据 + 整行合并的 Conditions + 整行合并的清单行。"""
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    ys = (100, 132, 162, 187, 215)
    _boxed_table(page, ys, merged=(2, 3))
    for c, lines in enumerate(_HEADER):
        _cell(page, 0, c, lines, ys, bold=True)
    _cell(page, 1, 0, ["a) Minor changes in the manufacturing process"], ys)
    _cell(page, 1, 1, ["1, 2, 3, 4"], ys)
    _cell(page, 1, 2, ["1, 2, 3"], ys)
    _cell(page, 1, 3, ["AN"], ys)
    _cell(page, 2, 0, ["Conditions"], ys, bold=True)
    _cell(page, 3, 0, ["1. The specifications of the final substance or intermediate are unchanged."], ys)
    return _save(doc, tmp_path, "grid.pdf")


def _cross_page_pdf(tmp_path: Path) -> str:
    """三页：第 1 页页底的表被页边切断，第 2 页顶部是单列续表，每页带页码页脚。"""
    doc = pymupdf.open()
    p1 = doc.new_page(width=595, height=842)
    _write(p1, _LEFT, 60, ["This is the introduction paragraph on the first page."])
    ys = (600, 632, 657, 690, 723, 799.5)
    _boxed_table(p1, ys, merged=(1, 2, 3, 4))
    for c, lines in enumerate(_HEADER):
        _cell(p1, 0, c, lines, ys, bold=True)
    _cell(p1, 1, 0, ["Conditions"], ys, bold=True)
    _cell(p1, 2, 0, ["1. The specifications of the final substance or intermediate are",
                     "unchanged or there is no adverse change in the impurity profile."], ys)
    _cell(p1, 3, 0, ["2. For non-biological intermediates the synthetic route remains the same."], ys)
    _cell(p1, 4, 0, ["4. The manufacturing process is not 'substantially different' from the",
                     "approved one, or the specifications of the final substance are unchanged",
                     "and/or no different elemental"], ys)
    _footer(p1, 1, 3)

    p2 = doc.new_page(width=595, height=842)
    ys2 = (54, 92, 117, 142, 162)
    _boxed_table(p2, ys2, cols=(_LEFT, _RIGHT))
    _cell(p2, 0, 0, ["impurities classified in ICH Q3D are now potentially present and that would",
                     "require changes to the statement included on the CEP."], ys2, cols=(_LEFT, _RIGHT))
    _cell(p2, 1, 0, ["5. The deletion should not be due to critical deficiencies concerning manufacturing."], ys2,
          cols=(_LEFT, _RIGHT))
    _cell(p2, 2, 0, ["Documentation"], ys2, bold=True, cols=(_LEFT, _RIGHT))
    _cell(p2, 3, 0, ["1. A declaration from the Certificate holder."], ys2, cols=(_LEFT, _RIGHT))
    _write(p2, _LEFT, 200, ["This paragraph follows the table on the second page."])
    _footer(p2, 2, 3)

    p3 = doc.new_page(width=595, height=842)
    _write(p3, _LEFT, 60, ["The third page only carries a closing paragraph."])
    _footer(p3, 3, 3)
    return _save(doc, tmp_path, "cross.pdf")


# ── 合并单元格 ────────────────────────────────────────────────────────────────


def test_full_width_merged_row_spans_all_columns_in_docx(tmp_path: Path) -> None:
    """整行合并的单元格在 Word 里真正合并成一格，译文段也落在这一格里。

    真实文件里 Conditions / Documentation 清单是整行合并的行。旧实现按最大列数建等宽表、
    不合并，这些行的文字全挤在第一列，后面的列空着。
    """
    blocks, units, _ = extract_pdf(_grid_table_pdf(tmp_path))
    table = _table_blocks(blocks)[0]

    assert table.rows[2] == ["Conditions", None, None, None], "整行合并的行只有第 0 列有文字"
    assert table.spans[2] == [4, 0, 0, 0], "整行合并的行应记为从第 0 列起跨 4 列"

    # 表头里也有一个 "Conditions"，译文要设在整行合并的那一格上
    next(u for r, _c, u in table.cell_units if r == 2).translation = "条件"
    doc, _ = build_docx(blocks, "bilingual")
    out = tmp_path / "grid.docx"
    doc.save(str(out))
    word_table = Document(str(out)).tables[0]

    assert len(word_table.columns) == 4
    assert [_docx_row_spans(word_table, r) for r in range(4)] == [[1, 1, 1, 1], [1, 1, 1, 1], [4], [4]]
    assert [p.text for p in word_table.cell(2, 0).paragraphs] == ["Conditions", "条件"]


def test_table_column_widths_follow_source_geometry(tmp_path: Path) -> None:
    """Word 表格的列宽按源表格各列的实测宽度比例，而不是等分。

    源表描述列宽 262 磅、类型列 57 磅；等分会把描述列压到 1/4，文字折行数翻几倍。
    """
    blocks, _, _ = extract_pdf(_grid_table_pdf(tmp_path))
    table = _table_blocks(blocks)[0]

    assert table.col_x == pytest.approx(list(_COLS), abs=2.5), "列边界应取自单元格实测坐标"

    doc, _ = build_docx(blocks, "replace")
    out = tmp_path / "widths.docx"
    doc.save(str(out))
    widths = _docx_col_widths(Document(str(out)).tables[0])
    source = [b - a for a, b in zip(_COLS, _COLS[1:])]

    assert len(widths) == 4
    for got, want in zip(widths, source):
        assert got / sum(widths) == pytest.approx(want / sum(source), abs=0.01)


def test_legacy_table_block_without_geometry_still_builds(tmp_path: Path) -> None:
    """手工构造的表格块（没有跨列/列宽数据）仍按原来的方式逐格输出，不报错。"""
    blocks = [Block(kind="table", page=1, rows=[["a", None], ["b", "c"]], _y=100.0)]
    doc, _ = build_docx(blocks, "replace")
    out = tmp_path / "legacy.docx"
    doc.save(str(out))
    word_table = Document(str(out)).tables[0]

    assert [[c.text for c in row.cells] for row in word_table.rows] == [["a", ""], ["b", "c"]]


# ── 表头行泄漏 ────────────────────────────────────────────────────────────────


def test_table_header_row_is_not_emitted_as_heading(tmp_path: Path) -> None:
    """表格首行文字留在表里，不再额外生成一个"标题"块。

    Word 导出的表头文字顶比表格边框线高 1.05 磅，旧实现判定"是否在表格内"的采样点只留了
    1 磅余量，粗体表头整行漏到表外被当成了标题（真实文件 58 个标题里 36 个是这样来的）。
    """
    blocks, _, stats = extract_pdf(_grid_table_pdf(tmp_path))
    outside = [b.text for b in blocks if b.kind != "table"]

    assert not any(t.startswith("4.1 Change in the manufacturing process") for t in outside)
    assert stats.headings == 0, "这份文件没有标题，识别出的标题都是泄漏的表头"
    assert _cell_text(_table_blocks(blocks)[0], 0)[0] == "4.1 Change in the manufacturing process"


# ── 跨页表格 ──────────────────────────────────────────────────────────────────


def test_cross_page_table_is_stitched_and_cut_row_rejoined(tmp_path: Path) -> None:
    """跨页的表接成一张，被页边切断的那一行前后两半接回一行。

    第 1 页页底的表最后一行被切断（"…no different elemental"），第 2 页顶部是它的后半句和
    后续清单行。旧实现逐页识别：后半句掉出表格变成正文，"elemental impurities" 被拆成
    两半分别翻译。
    """
    blocks, _, stats = extract_pdf(_cross_page_pdf(tmp_path))
    tables = _table_blocks(blocks)

    assert len(tables) == 1, "跨页的表应拼接为一个表格块"
    assert tables[0].page == 1
    rows = [_cell_text(tables[0], r)[0] for r in range(len(tables[0].rows))]
    assert rows[4] == ("4. The manufacturing process is not 'substantially different' from the approved one, "
                       "or the specifications of the final substance are unchanged and/or no different elemental "
                       "impurities classified in ICH Q3D are now potentially present and that would require "
                       "changes to the statement included on the CEP.")
    assert rows[5].startswith("5. The deletion"), "以编号开头的是新的一行，不能并进上一行"
    assert rows[6:] == ["Documentation", "1. A declaration from the Certificate holder."]
    assert not any("impurities classified" in b.text for b in blocks if b.kind != "table")
    assert (stats.cross_page_tables, stats.split_rows_joined, stats.boxes_recovered) == (1, 1, 1)


def test_footer_with_page_numbers_is_not_treated_as_body_text(tmp_path: Path) -> None:
    """带页码的页脚（"Page 2 of 3"）被剥离，不再出现在正文里、不再被送去翻译。

    页脚按重复词投票识别，旧实现要求行里每个词都是重复词，页码数字不在词表里，整行漏过。
    """
    blocks, units, _ = extract_pdf(_cross_page_pdf(tmp_path))
    texts = [b.text for b in blocks] + [u.text for u in units]

    assert not any(re.fullmatch(r"Page \d+ of 3", t) for t in texts)
    assert any(b.text.startswith("This paragraph follows the table") for b in blocks), "正文段落不能被误删"


def test_single_row_box_at_page_top_joins_previous_page_table(tmp_path: Path) -> None:
    """上一页表格的最后一行单独落到下一页顶部时，接回表格；其后另起的表保持独立。"""
    doc = pymupdf.open()
    p1 = doc.new_page(width=595, height=842)
    ys = (600, 632, 657, 690, 799.5)
    _boxed_table(p1, ys, merged=(1, 2, 3))
    for c, lines in enumerate(_HEADER):
        _cell(p1, 0, c, lines, ys, bold=True)
    _cell(p1, 1, 0, ["Conditions"], ys, bold=True)
    _cell(p1, 2, 0, ["1. The specifications of the final substance or intermediate are unchanged."], ys)
    _cell(p1, 3, 0, ["6. Batch analysis data for at least three batches of the final substance."], ys)

    p2 = doc.new_page(width=595, height=842)
    _boxed_table(p2, (54, 79), cols=(_LEFT, _RIGHT))
    _cell(p2, 0, 0, ["7. Declarations that sterilisation is performed in accordance with the dossier."],
          (54, 79), cols=(_LEFT, _RIGHT))
    ys2 = (110, 142, 167, 192)
    _boxed_table(p2, ys2, merged=(1, 2))
    for c, lines in enumerate(_HEADER_2):
        _cell(p2, 0, c, lines, ys2, bold=True)
    _cell(p2, 1, 0, ["Conditions"], ys2, bold=True)
    _cell(p2, 2, 0, ["1. Any changes to the manufacturing methods are necessitated by scale-up."], ys2)

    blocks, _, stats = extract_pdf(_save(doc, tmp_path, "single_row.pdf"))
    tables = _table_blocks(blocks)

    assert len(tables) == 2
    assert _cell_text(tables[0], len(tables[0].rows) - 1) == [
        "7. Declarations that sterilisation is performed in accordance with the dossier."]
    assert tables[0].rows[0][0] == "4.1 Change in the manufacturing process"
    assert tables[1].rows[0][0] == "4.2 Change in batch size", "下一页另起的表不能被接上去"
    assert (stats.cross_page_tables, stats.boxes_recovered) == (1, 1)


def test_new_table_with_header_at_next_page_top_is_not_stitched(tmp_path: Path) -> None:
    """上一页页底是表 A、下一页页首是另一张表 B（首行是自己的表头）时，不能接成一张。"""
    doc = pymupdf.open()
    p1 = doc.new_page(width=595, height=842)
    ys = (700, 732, 760, 799.5)
    _boxed_table(p1, ys, merged=(1, 2))
    for c, lines in enumerate(_HEADER):
        _cell(p1, 0, c, lines, ys, bold=True)
    _cell(p1, 1, 0, ["Conditions"], ys, bold=True)
    _cell(p1, 2, 0, ["1. The specifications of the final substance or intermediate are unchanged."], ys)

    p2 = doc.new_page(width=595, height=842)
    ys2 = (54, 86, 111, 140)
    _boxed_table(p2, ys2, merged=(1, 2))
    for c, lines in enumerate(_HEADER_2):
        _cell(p2, 0, c, lines, ys2, bold=True)
    _cell(p2, 1, 0, ["Conditions"], ys2, bold=True)
    _cell(p2, 2, 0, ["1. Any changes to the manufacturing methods are necessitated by scale-up."], ys2)

    blocks, _, stats = extract_pdf(_save(doc, tmp_path, "two_tables.pdf"))
    tables = _table_blocks(blocks)

    assert len(tables) == 2
    assert (tables[0].page, tables[0].rows[0][0]) == (1, "4.1 Change in the manufacturing process")
    assert (tables[1].page, tables[1].rows[0][0]) == (2, "4.2 Change in batch size")
    assert stats.cross_page_tables == 0


def test_repeated_header_row_is_dropped_when_stitching(tmp_path: Path) -> None:
    """跨页续表重复了表头行（Word"重复标题行"）时接成一张，表头只保留一次。"""
    doc = pymupdf.open()
    p1 = doc.new_page(width=595, height=842)
    ys = (700, 732, 760, 799.5)
    _boxed_table(p1, ys, merged=(1, 2))
    for c, lines in enumerate(_HEADER):
        _cell(p1, 0, c, lines, ys, bold=True)
    _cell(p1, 1, 0, ["Conditions"], ys, bold=True)
    _cell(p1, 2, 0, ["1. The specifications of the final substance or intermediate are unchanged."], ys)

    p2 = doc.new_page(width=595, height=842)
    ys2 = (54, 86, 111, 140)
    _boxed_table(p2, ys2, merged=(1, 2))
    for c, lines in enumerate(_HEADER):
        _cell(p2, 0, c, lines, ys2, bold=True)
    _cell(p2, 1, 0, ["Documentation"], ys2, bold=True)
    _cell(p2, 2, 0, ["1. A declaration from the Certificate holder."], ys2)

    blocks, _, stats = extract_pdf(_save(doc, tmp_path, "repeat_header.pdf"))
    tables = _table_blocks(blocks)

    assert len(tables) == 1
    assert [_cell_text(tables[0], r)[0] for r in range(len(tables[0].rows))] == [
        "4.1 Change in the manufacturing process",
        "Conditions",
        "1. The specifications of the final substance or intermediate are unchanged.",
        "Documentation",
        "1. A declaration from the Certificate holder.",
    ]
    assert stats.cross_page_tables == 1


# ── 单列有框表 ────────────────────────────────────────────────────────────────


def test_single_column_boxed_list_is_recovered_as_table(tmp_path: Path) -> None:
    """整页的单列有框清单（条件 / 文件清单）被识别成表格，而不是散成正文段落。

    PyMuPDF 只保留 2 列以上的表格，这类清单在旧实现里整页退化成普通段落（真实文件第
    11、34、35、36 页）。
    """
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    lines = [
        "Conditions",
        "1. The specifications of the final substance or intermediate are unchanged.",
        "2. For non-biological intermediates the synthetic route remains the same.",
        "Documentation",
        "1. Batch analysis data of at least two batches of the final substance.",
        "2. A direct comparison of the approved and the proposed process.",
    ]
    ys = (54, 79, 104, 129, 154, 179, 204)
    _boxed_table(page, ys, cols=(_LEFT, _RIGHT))
    for r, line in enumerate(lines):
        _cell(page, r, 0, [line], ys, bold=r in (0, 3), cols=(_LEFT, _RIGHT))

    blocks, _, stats = extract_pdf(_save(doc, tmp_path, "single_col.pdf"))
    tables = _table_blocks(blocks)

    assert len(tables) == 1, "单列有框清单应识别为一个表格块"
    assert len(tables[0].col_x) == 2, "只有一个列边界对，说明是单列表"
    assert [_cell_text(tables[0], r)[0] for r in range(6)] == lines
    assert not [b for b in blocks if b.kind != "table"], "清单文字不应再出现在表格块之外"
    assert stats.boxes_recovered == 1


def test_boxed_heading_bar_at_page_top_stays_heading(tmp_path: Path) -> None:
    """带边框的章节标题条（单行、全粗体）不会被当成上一页表格的续行接走。"""
    doc = pymupdf.open()
    p1 = doc.new_page(width=595, height=842)
    ys = (700, 732, 760, 799.5)
    _boxed_table(p1, ys, merged=(1, 2))
    for c, lines in enumerate(_HEADER):
        _cell(p1, 0, c, lines, ys, bold=True)
    _cell(p1, 1, 0, ["Conditions"], ys, bold=True)
    _cell(p1, 2, 0, ["1. The specifications of the final substance or intermediate are unchanged."], ys)

    p2 = doc.new_page(width=595, height=842)
    _boxed_table(p2, (54, 72), cols=(_LEFT, _RIGHT))
    _cell(p2, 0, 0, ["4.II. QUALITY CHANGES"], (54, 72), bold=True, cols=(_LEFT, _RIGHT))
    _write(p2, _LEFT, 100, ["This type of changes applies to the quality of the substance."])

    blocks, _, _ = extract_pdf(_save(doc, tmp_path, "heading_bar.pdf"))
    tables = _table_blocks(blocks)

    assert len(tables) == 1
    assert len(tables[0].rows) == 3, "标题条不能被接到表格末尾"
    assert any(b.kind == "heading" and b.text == "4.II. QUALITY CHANGES" for b in blocks)


# ── 假列 ──────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("artifact", ["stray_line", "highlight_rects"])
def test_stray_vector_marks_do_not_create_fake_columns(tmp_path: Path, artifact: str) -> None:
    """合并行里的杂散竖线、文字底下的白色底纹矩形不会被当成表格线拆出假列。

    真实文件里这两种情况分别把一张四列表变成了 5 列和 15 列，输出的 Word 等分成一堆窄列，
    文字还被切碎到不同的格里。
    """
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    ys = (100, 132, 162, 187, 215)
    _boxed_table(page, ys, merged=(2, 3))
    for c, lines in enumerate(_HEADER):
        _cell(page, 0, c, lines, ys, bold=True)
    _cell(page, 1, 0, ["a) Minor changes in the manufacturing process"], ys)
    _cell(page, 1, 1, ["1, 2, 3, 4"], ys)
    _cell(page, 1, 2, ["1, 2, 3"], ys)
    _cell(page, 1, 3, ["AN"], ys)
    _cell(page, 2, 0, ["Conditions"], ys, bold=True)
    _cell(page, 3, 0, ["1. The specifications of the final substance or intermediate are unchanged."], ys)
    if artifact == "stray_line":
        _rule(page, 533.75, ys[2], 534.25, ys[3])  # Conditions 行里一根多余的竖线
    else:
        words = cast(list[tuple[float, float, float, float, str, int, int, int]], page.get_text("words"))
        row_words = [w for w in words if ys[1] < (w[1] + w[3]) / 2 < ys[2]]
        cut = (row_words[0][2] + row_words[1][0]) / 2  # "a)" 与 "Minor" 之间的空隙
        for x0, x1 in ((_LEFT + 0.1, cut), (cut, 320.0)):  # 文字行背后两块相邻的白色矩形
            _rule(page, x0, ys[1] + 1.3, x1, ys[2] - 1.3, fill=(1, 1, 1))

    blocks, _, _ = extract_pdf(_save(doc, tmp_path, f"fake_{artifact}.pdf"))
    table = _table_blocks(blocks)[0]

    assert len(table.col_x) == 5, f"应保持 4 列（{len(table.col_x) - 1} 列边界），实际 {[round(x) for x in table.col_x]}"
    assert _cell_text(table, 1) == ["a) Minor changes in the manufacturing process", "1, 2, 3, 4", "1, 2, 3", "AN"]
    assert table.spans[2] == [4, 0, 0, 0]


# ── 全流程 ────────────────────────────────────────────────────────────────────


def test_pdf_pipeline_mock_keeps_cross_page_table_as_one(tmp_path: Path) -> None:
    """走完整入口：跨页的表在输出的 Word 里是一张表，校验报告里能看到拼接统计。"""
    src = _cross_page_pdf(tmp_path)
    s = Settings(
        input=src, output=str(tmp_path / "out.docx"), report=str(tmp_path / "out.report.md"),
        mode="bilingual", direction="auto", glossary="", mock=True, profile_pages=0, pages="",
    )
    rc = run_pipeline(s, None)

    assert rc == 0
    reopened = Document(str(tmp_path / "out.docx"))
    assert len(reopened.tables) == 1
    assert len(reopened.tables[0].rows) == 8
    assert _docx_row_spans(reopened.tables[0], 4) == [4], "接回的被切断行仍是整行合并的一格"
    assert "跨页表格拼接" in (tmp_path / "out.report.md").read_text(encoding="utf-8")


def test_table_spanning_three_pages_is_stitched_into_one(tmp_path: Path) -> None:
    """跨三页的表接成一张：第二页整页是它的续表，第三页顶部还有余下几行。

    接完第二页后要接着往下接第三页——真实文件里清单经常连排三四页。
    """
    doc = pymupdf.open()
    p1 = doc.new_page(width=595, height=842)
    ys = (700, 732, 760, 799.5)
    _boxed_table(p1, ys, merged=(1, 2))
    for c, lines in enumerate(_HEADER):
        _cell(p1, 0, c, lines, ys, bold=True)
    _cell(p1, 1, 0, ["Conditions"], ys, bold=True)
    _cell(p1, 2, 0, ["1. The specifications of the final substance or intermediate are unchanged."], ys)

    p2 = doc.new_page(width=595, height=842)
    ys2 = [54 + 25 * i for i in range(30)] + [799.5]
    _boxed_table(p2, ys2, cols=(_LEFT, _RIGHT))
    for r in range(30):
        _cell(p2, r, 0, [f"{r + 2}. Condition number {r + 2} of the change."], ys2, cols=(_LEFT, _RIGHT))

    p3 = doc.new_page(width=595, height=842)
    ys3 = (54, 79, 104)
    _boxed_table(p3, ys3, cols=(_LEFT, _RIGHT))
    _cell(p3, 0, 0, ["Documentation"], ys3, bold=True, cols=(_LEFT, _RIGHT))
    _cell(p3, 1, 0, ["1. A declaration from the Certificate holder."], ys3, cols=(_LEFT, _RIGHT))
    _write(p3, _LEFT, 140, ["This paragraph follows the table on the third page."])

    blocks, _, stats = extract_pdf(_save(doc, tmp_path, "three_pages.pdf"))
    tables = _table_blocks(blocks)

    assert len(tables) == 1, "跨三页的表应接成一个表格块"
    rows = [_cell_text(tables[0], r)[0] for r in range(len(tables[0].rows))]
    assert rows[:2] == ["4.1 Change in the manufacturing process", "Conditions"]
    assert rows[3:5] == ["2. Condition number 2 of the change.", "3. Condition number 3 of the change."]
    assert rows[-2:] == ["Documentation", "1. A declaration from the Certificate holder."]
    assert len(rows) == 3 + 30 + 2
    assert stats.cross_page_tables == 2


# ── 文字底下的白色底纹矩形（真实文件第 26 页 4.II.5.8 表的几何，整体上移 200pt）─────────
# Word 逐行垫的白色矩形看不见，PyMuPDF 却把它们的边当成表格线：17 列、表头被横切成 3 行、
# 同一行里出现嵌套的重复格、一个单词被切碎到几个窄条里。
_P26_LINES = (85.35, 132.85, 152.85, 172.85, 202.0, 234.6, 267.55)
_P26_COLS = (63.85, 326.05, 389.85, 474.95, 552.85)
_P26_HIGHLIGHTS = (
    (69.4, 86.6, 322.1, 101.1), (69.4, 101.1, 322.1, 115.7), (69.4, 115.7, 322.1, 130.2),
    (326.3, 86.6, 389.6, 101.1), (390.1, 86.6, 474.6, 101.1), (390.1, 101.1, 474.6, 115.7),
    (475.2, 86.6, 552.6, 101.1), (475.2, 101.1, 552.6, 115.7),
    (67.8, 134.1, 71.8, 146.8), (79.6, 134.1, 92.9, 146.8), (100.9, 134.1, 322.2, 146.8),
    (330.0, 134.1, 385.9, 146.8), (393.8, 134.1, 471.0, 146.8), (478.9, 134.1, 549.0, 146.8),
    (64.1, 153.3, 75.6, 173.0), (75.6, 153.3, 97.0, 173.0), (81.0, 153.3, 91.6, 173.0),
    (97.0, 153.3, 325.8, 173.0), (102.4, 153.3, 320.6, 173.0), (326.3, 153.3, 389.6, 173.0),
    (331.4, 153.3, 384.5, 173.0), (390.1, 153.3, 474.6, 173.0), (395.3, 153.3, 469.6, 173.0),
    (475.2, 153.3, 552.6, 173.0), (480.4, 153.3, 547.4, 173.0),
)
_P26_TEXT = (   # (x, 基线 y, 粗体, 文字, 字号)
    (72.4, 97.0, True, "4.II.5.8 Changes to an approved product", 11),
    (70.8, 111.4, True, "lifecycle management document (PLCM)", 11),
    (70.8, 126.0, True, "related to the final substance", 11),
    (329.2, 97.0, True, "Conditions", 11),
    (411.2, 97.0, True, "Specific", 11),
    (392.9, 111.4, True, "documentation", 11),
    (494.3, 97.0, True, "Type of", 11),
    (494.6, 111.4, True, "change", 11),
    (69.2, 144.5, False, "a) Major changes to an approved PLCM", 11),
    (502.3, 144.5, True, "MAJ", 11),
    (69.2, 164.7, False, "b) Minor changes to an approved PLCM", 11),
    (395.3, 164.7, True, "1, 2", 11),
    (503.9, 164.7, True, "MIN", 11),
    (81.0, 188.6, True, "Documentation", 11),
    (69.2, 220.0, False, "1.", 11),   # 清单编号是独立文字块，位置在两行之间
    (102.4, 213.6, False, "A summary and justification of the proposed change(s), clearly describing the present and", 9.6),
    (102.4, 226.2, False, "proposed situation and supporting documentation.", 9.6),
    (69.2, 252.8, False, "2.", 11),
    (102.4, 246.4, False, "An updated product lifecycle management document (PLCM) with relevant sections", 9.6),
    (102.4, 259.0, False, "modified.", 9.6),
)


def _highlighted_table_pdf(tmp_path: Path) -> str:
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    # 行序：表头 / a) / b) / Documentation / 清单 1 / 清单 2，后三行整行合并（同真实文件）
    _boxed_table(page, _P26_LINES, cols=_P26_COLS, merged=(3, 4, 5))
    for x0, y0, x1, y1 in _P26_HIGHLIGHTS:
        _rule(page, x0, y0, x1, y1, fill=(1, 1, 1))
    for x, baseline, bold, text, size in _P26_TEXT:
        page.insert_text((x, baseline), text, fontsize=size, fontname="hebo" if bold else "helv")
    return _save(doc, tmp_path, "highlighted.pdf")


def test_table_with_highlight_rectangles_keeps_real_structure(tmp_path: Path) -> None:
    """文字底下垫了白色底纹矩形的表，输出的仍是它真实的结构：4 列、表头一行、文字不重不裂。

    PyMuPDF 把白矩形的边当成表格线，给出 17 列、表头横切成 3 行、数据行里套着一个重复
    的子格。修复前这张表在 Word 里是一堆窄列，表头文字重复，清单编号混在句子中间。
    """
    blocks, _, _ = extract_pdf(_highlighted_table_pdf(tmp_path))
    tables = _table_blocks(blocks)

    assert len(tables) == 1
    table = tables[0]
    assert len(table.col_x) == 5, f"应为 4 列，实际 {[round(x) for x in table.col_x]}"
    assert table.rows == [
        ["4.II.5.8 Changes to an approved product lifecycle management document (PLCM) "
         "related to the final substance", "Conditions", "Specific documentation", "Type of change"],
        ["a) Major changes to an approved PLCM", None, None, "MAJ"],
        ["b) Minor changes to an approved PLCM", None, "1, 2", "MIN"],
        ["Documentation", None, None, None],
        ["1. A summary and justification of the proposed change(s), clearly describing the present "
         "and proposed situation and supporting documentation.", None, None, None],
        ["2. An updated product lifecycle management document (PLCM) with relevant sections modified.",
         None, None, None],
    ]
    assert [sp for sp in table.spans if sp[0] == 4] == [[4, 0, 0, 0]] * 3


def test_cut_row_with_several_cells_is_rejoined_in_place(tmp_path: Path) -> None:
    """多格的数据行被页边切断时，下一页顶部只剩的那一格接回它原来的列，而不是单独成一行。"""
    doc = pymupdf.open()
    p1 = doc.new_page(width=595, height=842)
    ys = (740, 799.5)
    _boxed_table(p1, ys)
    _cell(p1, 0, 0, ["7.I.4 Change to an approved stability protocol when", "there is a retest"], ys, bold=True)
    _cell(p1, 0, 1, ["12"], ys, bold=True)
    _cell(p1, 0, 2, ["4"], ys, bold=True)
    _cell(p1, 0, 3, ["AN"], ys, bold=True)

    p2 = doc.new_page(width=595, height=842)
    ys2 = (54, 79)
    _boxed_table(p2, ys2)
    _cell(p2, 0, 0, ["certificate"], ys2)
    _write(p2, _LEFT, 120, ["This paragraph follows the table on the second page."])

    blocks, _, stats = extract_pdf(_save(doc, tmp_path, "cut_cells.pdf"))
    tables = _table_blocks(blocks)

    assert len(tables) == 1
    assert tables[0].rows == [["7.I.4 Change to an approved stability protocol when there is a retest certificate",
                               "12", "4", "AN"]]
    assert stats.split_rows_joined == 1


def test_lettered_item_at_page_top_is_not_glued_to_previous_row(tmp_path: Path) -> None:
    """下一页第一行以字母编号开头（"c) …"，首字母是小写）时是新的一行，不能当成上一行的续句。"""
    doc = pymupdf.open()
    p1 = doc.new_page(width=595, height=842)
    ys = (700, 725, 799.5)
    _boxed_table(p1, ys, cols=(_LEFT, _RIGHT))
    _cell(p1, 0, 0, ["a) An increase compared to the original approved batch size"], ys, cols=(_LEFT, _RIGHT))
    _cell(p1, 1, 0, ["b) Downscaling of the approved batch size"], ys, cols=(_LEFT, _RIGHT))

    p2 = doc.new_page(width=595, height=842)
    ys2 = (54, 104)
    _boxed_table(p2, ys2, cols=(_LEFT, _RIGHT))
    _cell(p2, 0, 0, ["c) The scale for a biological final substance is increased or decreased"], ys2,
          cols=(_LEFT, _RIGHT))

    blocks, _, stats = extract_pdf(_save(doc, tmp_path, "lettered.pdf"))
    tables = _table_blocks(blocks)

    assert len(tables) == 1
    assert [_cell_text(tables[0], r)[0] for r in range(3)] == [
        "a) An increase compared to the original approved batch size",
        "b) Downscaling of the approved batch size",
        "c) The scale for a biological final substance is increased or decreased",
    ]
    assert stats.split_rows_joined == 0


def _draw_box_rows(page, ys, style: str) -> None:
    """单列有框表的几种画法：细填充矩形（Word 导出的常态）、描边矩形、断续的虚线、共线贝塞尔曲线。"""
    x0, x1 = _LEFT, _RIGHT
    if style == "stroked":
        for a, b in zip(ys, ys[1:]):
            page.draw_rect(pymupdf.Rect(x0, a, x1, b), color=(0, 0, 0), fill=None, width=0.5)
    elif style == "dashed":
        def dash(ax, ay, bx, by):
            horizontal = ay == by
            length = bx - ax if horizontal else by - ay
            pos = 0.0
            while pos < length:   # 6 磅线段 + 3 磅空档
                end = min(pos + 6, length)
                if horizontal:
                    _rule(page, ax + pos, ay - 0.25, ax + end, ay + 0.25)
                else:
                    _rule(page, ax - 0.25, ay + pos, ax + 0.25, ay + end)
                pos = end + 3
        for y in ys:
            dash(x0, y, x1, y)
        for a, b in zip(ys, ys[1:]):
            dash(x0, a, x0, b)
            dash(x1, a, x1, b)
    elif style == "bezier":
        def curve(p, q):   # 直线段以共线的贝塞尔曲线存储（部分排版软件导出时会这样优化路径）
            third = ((q.x - p.x) / 3, (q.y - p.y) / 3)
            page.draw_bezier(p, pymupdf.Point(p.x + third[0], p.y + third[1]),
                             pymupdf.Point(q.x - third[0], q.y - third[1]), q, color=(0, 0, 0), width=0.5)
        for y in ys:
            curve(pymupdf.Point(x0, y), pymupdf.Point(x1, y))
        for a, b in zip(ys, ys[1:]):
            curve(pymupdf.Point(x0, a), pymupdf.Point(x0, b))
            curve(pymupdf.Point(x1, a), pymupdf.Point(x1, b))
    else:
        _boxed_table(page, ys, cols=(x0, x1))


@pytest.mark.parametrize("style", ["filled", "stroked", "dashed", "bezier"])
def test_single_column_box_drawn_in_other_line_styles_is_recovered(tmp_path: Path, style: str) -> None:
    """单列有框表不管是细填充矩形、描边矩形、虚线还是共线贝塞尔曲线画的，都能补回来（只看得到见的线）。"""
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    ys = (100, 125, 150)
    _draw_box_rows(page, ys, style)
    _cell(page, 0, 0, ["Conditions"], ys, bold=True, cols=(_LEFT, _RIGHT))
    _cell(page, 1, 0, ["1. The specifications of the final substance are unchanged."], ys, cols=(_LEFT, _RIGHT))

    blocks, _, _ = extract_pdf(_save(doc, tmp_path, f"box_{style}.pdf"))
    tables = _table_blocks(blocks)

    assert len(tables) == 1
    assert [_cell_text(tables[0], r)[0] for r in range(2)] == [
        "Conditions", "1. The specifications of the final substance are unchanged."]


def test_paragraph_with_line_highlights_stays_paragraph(tmp_path: Path) -> None:
    """逐行加底纹的普通段落（每行一个白色矩形）不会被当成单列有框表。"""
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    lines = ["The operator shall verify the cleanliness of the machine before starting",
             "production and record the result in the batch record. Any deviation must",
             "be reported to the supervisor before the batch is released."]
    _write(page, _LEFT, 100, lines)
    for i in range(len(lines)):
        _rule(page, _LEFT - 1, 99 + i * _PITCH, 470, 113 + i * _PITCH, fill=(1, 1, 1))

    blocks, _, _ = extract_pdf(_save(doc, tmp_path, "highlighted_para.pdf"))

    assert not _table_blocks(blocks)
    assert any(b.kind == "para" and b.text.startswith("The operator shall verify") for b in blocks)


# ── 边界与线的对位 ────────────────────────────────────────────────────────────


def test_column_boundary_is_matched_to_the_line_between_its_neighbours() -> None:
    """列边界按"相邻两条边界之间有没有可见竖线"判定，不按固定容差与某条线对位。

    真实文件第 29 页的表里，PyMuPDF 报的格子边界比竖线的真实位置偏右 1.6 磅。按 1.5 磅容差
    对不上线，整列被当成假列并掉，Conditions 列的 "1" 混进了描述列。
    """
    rows = [
        Row(341.0, 372.8, [Cell(63.8, 320.6, "4.IV.2 Submission of a TSE CEP for a material"),
                           Cell(320.6, 391.1, "Conditions"),
                           Cell(391.1, 490.3, "Specific documentation"),
                           Cell(490.3, 552.9, "Type of change")]),
        Row(372.8, 417.2, [Cell(63.8, 320.6, "a) A newly introduced CEP used to describe a source material"),
                           Cell(320.6, 391.1, "1"), Cell(391.1, 490.3, "1"), Cell(490.3, 552.9, "IN")]),
        Row(417.2, 474.4, [Cell(63.8, 552.9, "Conditions")]),
    ]
    v_lines = {0: [(63.8, 341.3, 474.1), (318.96, 341.3, 474.1), (389.9, 341.3, 474.1),
                   (489.1, 341.3, 474.1), (552.8, 341.3, 474.1)]}

    col_x, grid, spans = rebuild_grid(rows, v_lines, {})

    assert len(col_x) == 5, f"应为 4 列，实际 {[round(x, 1) for x in col_x]}"
    assert grid == [["4.IV.2 Submission of a TSE CEP for a material", "Conditions",
                     "Specific documentation", "Type of change"],
                    ["a) A newly introduced CEP used to describe a source material", "1", "1", "IN"],
                    ["Conditions", "", "", ""]]
    assert spans == [[1, 1, 1, 1], [1, 1, 1, 1], [4, 0, 0, 0]]


def test_cell_starting_at_right_border_is_clamped_to_last_column() -> None:
    """贴右边界的一根杂线切出假末列（< 2.5pt）时，重建列网格不越界，文字留在最后一列。

    最后一个列边界会吸收它右侧 2.5pt 内的坐标；旧实现让这种格子的起点等于列数，
    `row[start]` 抛 IndexError，整页抽取作废。
    """
    rows = [
        Row(100.0, 132.0, [Cell(63.8, 320.6, "a) minor change"), Cell(320.6, 391.1, "1"),
                           Cell(391.1, 490.3, "1"), Cell(490.3, 551.4, "IN"), Cell(551.4, 552.9, "")]),
        Row(132.0, 162.0, [Cell(63.8, 552.9, "Conditions")]),
    ]
    v_lines = {0: [(x, 99.0, 163.0) for x in (63.8, 320.6, 391.1, 490.3, 551.4, 552.9)]}
    words = {0: [(542.0, 105.0, 548.0, 115.0, "IN", 0, 0, 0)]}   # 最后一列的文字（重建时要重新取）

    col_x, grid, spans = rebuild_grid(rows, v_lines, words)

    assert len(col_x) == 5, f"假末列应并进最后一列（仍为 4 列），实际 {[round(x, 1) for x in col_x]}"
    assert grid[0] == ["a) minor change", "1", "1", "IN"]
    assert spans == [[1, 1, 1, 1], [4, 0, 0, 0]]


# ── 列宽 ─────────────────────────────────────────────────────────────────────


def test_narrow_column_is_widened_to_fit_its_longest_word(tmp_path: Path) -> None:
    """窄列按源表比例排会连最长的词都放不下时，加宽到放得下，宽度从有余量的列里让出来。

    列宽固定之后，放不下的词会被 Word 从中间掰断（"Condition/s"），而源文件里这一列是放得下的
    （源表的单元格边距更小）。Times New Roman 常规 11 磅的 "documentation" 宽 65.4 磅，加上
    两侧单元格边距 10.8 磅，这一列至少要 76 磅；按比例只有 53 磅。
    """
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    ys = (54, 86, 140)
    cols = (_LEFT, 300.0, 380.0, 440.0, _RIGHT)
    _boxed_table(page, ys, cols=cols)
    _cell(page, 0, 0, ["4.1 Change in the manufacturing process"], ys, bold=True, cols=cols)
    _cell(page, 0, 1, ["Conditions"], ys, bold=True, cols=cols)
    _cell(page, 0, 2, ["documentation"], ys, bold=True, cols=cols)
    _cell(page, 0, 3, ["Type of change"], ys, bold=True, cols=cols)
    _cell(page, 1, 0, ["1. The specifications of the final substance or intermediate are unchanged."], ys, cols=cols)
    _cell(page, 1, 1, ["1, 2"], ys, cols=cols)

    blocks, _, _ = extract_pdf(_save(doc, tmp_path, "narrow_col.pdf"))
    out, _ = build_docx(blocks, "bilingual")
    widths = _docx_col_widths(out.tables[0])          # twip（1 磅 = 20 twip）

    assert widths[2] >= int((65.4 + 10.8) * 20), f"放最长词的列太窄：{widths}"
    assert sum(widths) <= _usable_twips(out), "表总宽不能超出正文可用宽度"
    assert widths[0] < 195 * 20, "加宽的宽度应当从描述列里让出来"
    assert widths[2] < widths[1] * 2, "其余列的比例不应被破坏"


@pytest.mark.parametrize(
    ("rows", "col_x"),
    [
        ([["documentation", "specification", "identification"]], [64.0, 130.7, 197.4, 264.0]),
        ([["QC-2024-031-REVISION-12-QUALITY-CONTROL-SURVEY-1234567890"]], [64.0, 264.0]),
    ],
)
def test_narrow_table_grows_instead_of_failing(rows: list[list[str]], col_x: list[float]) -> None:
    """源表比正文窄、各列都放不下自己最长的词时，表格按最窄需求放大，不出现除零或负列宽。

    旧实现从"有余量的列"里扣宽度：一列都没有余量时除零（整次任务失败），余量不够时扣出
    负列宽（python-docx 抛 ValueError）。200pt 宽的三列表放三个普通 11 磅长词就会触发。
    """
    n_cols = len(rows[0])
    block = Block(kind="table", page=1, rows=rows, spans=[[1] * n_cols], col_x=col_x)
    doc, _ = build_docx([block], "replace")
    widths = _docx_col_widths(doc.tables[0])          # twip

    assert all(w > 0 for w in widths), "列宽不能是零或负数"
    assert sum(widths) > (col_x[-1] - col_x[0]) * 20, "放不下时应放大到能放下，而不是保持原宽"
    assert sum(widths) <= _usable_twips(doc), "放大后也不能超出正文可用宽度"


def test_cell_split_by_invisible_rect_keeps_reading_order(tmp_path: Path) -> None:
    """格子被看不见的白矩形竖边切成左右几块时并回一格，文字按阅读顺序排回去。

    左半块是"第一行左半 + 第二行左半"，右半块同理。把几块直接拼起来会把两行错开
    （"…of the proposed change(s), justification…"）；真实文件第 26 页的数据行就是这样被切的。
    这张表只有一行，白矩形的竖边没有被任何格子跨过，不能因为"贯穿全表"就当成真的列边界。
    """
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    ys = (100.0, 150.0)
    cols = (_LEFT, 300.0, _RIGHT)
    _boxed_table(page, ys, cols=cols)
    _cell(page, 0, 0, ["1. A summary and justification of the", "proposed change(s), describing the"], ys, cols=cols)
    _cell(page, 0, 1, ["1, 2"], ys, cols=cols)
    _rule(page, 150.0, 100.0, 290.0, 150.0, fill=(1, 1, 1))   # 盖住两行文字右半部分的白底纹

    blocks, _, _ = extract_pdf(_save(doc, tmp_path, "split_cell.pdf"))
    tables = _table_blocks(blocks)

    assert len(tables) == 1
    assert len(tables[0].col_x) == 3, f"应为 2 列，实际 {[round(x) for x in tables[0].col_x]}"
    assert tables[0].rows == [["1. A summary and justification of the proposed change(s), describing the", "1, 2"]]


def test_text_framed_by_white_borders_stays_paragraph(tmp_path: Path) -> None:
    """用白色细线画的框看不见，里面的文字仍是正文段落，不会被当成单列有框表。

    Word 里把边框颜色设成白色的"无边框"表导出后就是这样的白色细线。
    """
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    lines = [
        "The operator shall verify the cleanliness of the machine before starting",
        "production and record the result in the batch record.",
    ]
    ys = (100.0, 128.0, 156.0)
    _boxed_table(page, ys, cols=(_LEFT, _RIGHT), fill=(1, 1, 1))
    for r, line in enumerate(lines):
        _cell(page, r, 0, [line], ys, cols=(_LEFT, _RIGHT))

    blocks, _, _ = extract_pdf(_save(doc, tmp_path, "white_borders.pdf"))

    assert not _table_blocks(blocks)
    assert [b.text for b in blocks if b.kind == "para"] == lines
