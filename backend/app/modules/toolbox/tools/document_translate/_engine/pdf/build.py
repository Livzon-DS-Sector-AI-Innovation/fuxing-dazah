"""重排式 DOCX 生成：把抽取的结构块（标题/段落/表格/图片）+ 译文写成新 Word 文档。

PDF 无法原位回写（打印坐标流），输出为干净重排：
  - 标题 → Word 内置 Heading 样式（层级保留，导航窗格可用）
  - 段落 → 正文段落；对照模式下译文段紧随原文段（段后对照）
  - 表格 → Table Grid 样式重建；列宽按源表各列的实测宽度比例，整行/跨列合并的单元格照样合并；
    对照模式下单元格内"原文段+译文段"
  - 图片 → 不翻译，按原页面位置居中嵌入，宽度按原始显示宽度等比换算
  - 标题对照沿用 docx 流水线惯例：同段追加为 "原文 / 译文"
行内字符格式（粗斜体混排）不保留——重排输出以内容与结构为准。
"""

from __future__ import annotations

import re
from io import BytesIO
from typing import cast

import pymupdf
from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_BREAK
from docx.oxml.ns import qn
from docx.shared import Emu, Inches, Pt
from docx.styles.style import ParagraphStyle

from . import XML_BAD_RE

# 中文正文字体（Word 全平台自带，避免目标机器缺字体）
_EAST_ASIA = "宋体"
_BODY_SIZE_PT = 11
# 嵌入图片的最大宽度（英寸）：默认模板 Letter/A4 页宽减页边距后的可用宽度
_MAX_IMAGE_WIDTH_IN = 6.3
# 取不到节属性（页宽/页边距）时，表格总宽的上限
_MAX_TABLE_WIDTH_IN = 6.3
_EMU_PER_PT = 12700
# 默认模板里单元格左右边距各 5.4 磅：算一列至少要多宽时要加上
_CELL_PADDING_PT = 10.8


def _set_cjk_font(style, latin: str):
    """样式同时设置西文与中文字体（python-docx 只设 latin，eastAsia 需手写 XML）。"""
    style.font.name = latin
    rpr = style.element.get_or_add_rPr()
    rfonts = rpr.find(qn("w:rFonts"))
    if rfonts is None:
        rfonts = rpr.makeelement(qn("w:rFonts"), {})
        rpr.append(rfonts)
    rfonts.set(qn("w:eastAsia"), _EAST_ASIA)


def _fill_para(p, text: str):
    """往已有段落填文本。换行转为软换行（保留表格单元格内的多行内容）。

    终局守卫：抽取层已清洗控制字符，这里防未来路径漏网——lxml 遇到控制字符
    会以 "All strings must be XML compatible" 直接拒绝。"""
    chunks = text.split("\n")
    for i, chunk in enumerate(chunks):
        if i:
            p.add_run().add_break(WD_BREAK.LINE)
        if chunk:
            p.add_run(XML_BAD_RE.sub("\ufffd", chunk))
    return p


def _add_text_para(container, text: str, style=None):
    return _fill_para(container.add_paragraph(style=style), text)


def build_docx(blocks, mode: str, title: str = ""):
    """结构块 + 译文 → (Document, 段落总数)。

    mode: bilingual=段后对照；replace=仅译文（无译文的块保留原文）。
    mock 模式下译文=原文，对照行自动省略，避免重复。
    """
    doc = Document()
    normal = cast(ParagraphStyle, doc.styles["Normal"])
    _set_cjk_font(normal, "Times New Roman")
    normal.font.size = Pt(_BODY_SIZE_PT)
    for i in range(1, 5):
        try:
            _set_cjk_font(doc.styles[f"Heading {i}"], "Times New Roman")
        except KeyError:
            break

    if title:
        _add_text_para(doc, title)

    for b in blocks:
        if b.kind == "table":
            _build_table(doc, b, mode)
            continue
        if b.kind == "image":
            _build_image(doc, b)
            continue
        trans = b.unit.translation if b.unit else ""
        if b.kind == "heading":
            style = f"Heading {min(max(b.level, 1), 4)}"
            if mode == "bilingual" and trans and trans != b.text:
                _add_text_para(doc, f"{b.text} / {trans}", style=style)
            else:
                _add_text_para(doc, trans or b.text, style=style)
        elif mode == "bilingual":
            _add_text_para(doc, b.text)
            if trans and trans != b.text:
                _add_text_para(doc, trans)
        else:
            _add_text_para(doc, trans or b.text)

    expected = len(list(doc.element.body.iter(qn("w:p"))))
    return doc, expected


def _build_image(doc, b):
    """图片块：居中嵌入，宽度 = 原始显示宽度（pt→英寸），超页宽等比缩到可用宽度。

    始终显式定宽（不依赖 PNG 分辨率元数据），高度按比例自适应。
    """
    if not b.image_bytes:
        return
    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    width_in = max(min(b.image_w_pt / 72.0, _MAX_IMAGE_WIDTH_IN), 0.3)
    try:
        p.add_run().add_picture(BytesIO(b.image_bytes), width=Inches(width_in))
    except Exception as e:  # noqa: BLE001 —— 显式报错，指明哪一页的图嵌入失败
        raise ValueError(f"第 {b.page} 页图片嵌入失败：{e}") from e


def _build_table(doc, b, mode: str):
    rows = b.rows
    if not rows:
        return
    n_cols = max(len(r) for r in rows)
    table = doc.add_table(rows=len(rows), cols=n_cols)
    table.style = "Table Grid"
    _apply_geometry(doc, table, b, n_cols)
    cell_map = {(r, c): u for r, c, u in b.cell_units}
    for r, row in enumerate(rows):
        for c in range(n_cols):
            text = row[c] if c < len(row) and row[c] else ""
            if not text:
                continue  # 空单元格保持默认空段
            u = cell_map.get((r, c))
            trans = u.translation if u else ""
            cell = table.cell(r, c)
            if mode == "bilingual":
                _fill_para(cell.paragraphs[0], text)
                if trans and trans != text:
                    _add_text_para(cell, trans)
            else:
                _fill_para(cell.paragraphs[0], trans or text)


def _apply_geometry(doc, table, b, n_cols: int) -> None:
    """列宽按源表实测比例，跨列的单元格合并。

    必须在填字之前做：python-docx 的 merge 会把被并入格子的段落一起带过来。
    """
    widths = _column_widths(doc, b.col_x, n_cols, b.rows, b.spans)
    if widths:
        table.autofit = False  # 固定布局，Word 才按设定的列宽排
        for i, width in enumerate(widths):
            table.columns[i].width = width
            for cell in table.columns[i].cells:
                cell.width = width
    for r, spans in enumerate(b.spans[:len(table.rows)]):
        # spans 由 rebuild_grid 生成：同一行的列区间互不重叠、不越过列数
        for c, span in enumerate(spans):
            if span > 1:
                table.cell(r, c).merge(table.cell(r, c + span - 1))


def _column_widths(doc, col_x: list, n_cols: int, rows: list, spans: list) -> list | None:
    """各列宽度（EMU）：源表各列的实测宽度等比缩放到正文可用宽度以内；没有实测数据返回 None。

    每一列至少宽到放得下自己最长的一个词（加上单元格边距）：列宽固定之后，放不下的词会被
    Word 从中间掰断。缺的宽度从有余量的列里按余量比例让出来；所有列都不够宽时按最窄需求
    等比放大（不超过正文可用宽度），不从并不存在的余量里扣。
    """
    if len(col_x) != n_cols + 1:
        return None
    col_pt = [max(x1 - x0, 1.0) for x0, x1 in zip(col_x, col_x[1:])]
    try:
        section = doc.sections[0]
        usable = section.page_width - section.left_margin - section.right_margin
    except (AttributeError, IndexError, TypeError):
        usable = Inches(_MAX_TABLE_WIDTH_IN)
    usable_pt = usable / _EMU_PER_PT
    widths = [span * min(1.0, usable_pt / sum(col_pt)) for span in col_pt]

    floors = [_CELL_PADDING_PT] * n_cols
    for row, sp in zip(rows, spans):
        for c, span in enumerate(sp):
            if span and c < n_cols and row[c]:
                need = _longest_piece_pt(row[c]) + _CELL_PADDING_PT
                last = min(c + span, n_cols) - 1
                if span == 1:
                    floors[last] = max(floors[last], need)
                else:   # 跨列的格子：整组都放不下时，给这组的最后一列补
                    floors[last] = max(floors[last], widths[last] + need - sum(widths[c:last + 1]))
    short = [max(0.0, f - w) for w, f in zip(widths, floors)]
    total = sum(floors)
    if total > sum(widths):
        # 源表比正文窄、词却按输出 11 磅量，各列的最窄需求加起来可能超过表宽：
        # 按需求放大到放得下（上限是正文宽度），别去扣别的列——它们本来就没有余量
        widths = [f * min(usable_pt, total) / total for f in floors]
    elif any(short):
        slack = [max(0.0, w - f) for w, f in zip(widths, floors)]   # 这里短缺总量必不超过余量总量
        widths = [w + s - sl * sum(short) / sum(slack) for w, s, sl in zip(widths, short, slack)]
    return [Emu(round(w * _EMU_PER_PT)) for w in widths]


# 西文、汉字、希腊字母之外的那些文字区（CJK 部首～汉字、谚文、全角符号）：这些字符之间可以断行
_NO_BREAK_UNITS = r"\u2e80-\u9fff\uf900-\ufaff\uac00-\ud7af\uff00-\uffef"
_UNBREAKABLE = re.compile(rf"[{_NO_BREAK_UNITS}]|[^\s{_NO_BREAK_UNITS}]+")


def _longest_piece_pt(text: str) -> float:
    """这一格文字最窄能排到多宽：最长的一段不可断开的内容（西文按词、汉字按字）的宽度。"""
    return max((_text_width_pt(piece) for piece in _UNBREAKABLE.findall(text)), default=0.0)


def _text_width_pt(text: str) -> float:
    """文字按输出文档的正文字体排出来的宽度（磅）。

    用 PDF 基础 14 号字体里的 Times 粗体量：它与 Times New Roman 等宽，取粗体是留一点余量。
    Times 里没有的字符（汉字、希腊字母、弯引号）这个量法不准，按一个字宽算。
    """
    if text.isascii():
        return pymupdf.get_text_length(text, fontname="tibo", fontsize=_BODY_SIZE_PT)
    return sum(pymupdf.get_text_length(ch, fontname="tibo", fontsize=_BODY_SIZE_PT)
               if ord(ch) < 0x100 else _BODY_SIZE_PT for ch in text)
