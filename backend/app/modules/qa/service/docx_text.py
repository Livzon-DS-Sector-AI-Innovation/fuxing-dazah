"""docx → 行式文本（AI 导入各文件类型共用）。

不走 OCR：Word 是数字文档，python-docx 直接读出精确文字和表格结构，页眉里的
文件头也读得到（版面识别类 OCR 普遍把页眉当噪声丢掉）。输出格式：

- 段落一行一条；
- 表格每行一条「<前缀>表N 第M行: 单元格 | 单元格 | …」。跨行合并的单元格在
  每一行重复出现，所以每一行自带大类、共用方法编号这类信息；
- 页眉、页脚里的表格分别以「页眉表N」「页脚表N」开头，正文表格以「表N」开头。
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from io import BytesIO
from typing import Any

from docx import Document
from docx.oxml.ns import qn
from docx.table import Table

# 普通文字与公式（OMML）文字都取：≤/≥ 这类限度常以公式对象嵌在单元格里
_MATH_T = "{http://schemas.openxmlformats.org/officeDocument/2006/math}t"
_TEXT_TAGS = (qn("w:t"), _MATH_T)
_P = qn("w:p")
_TBL = qn("w:tbl")

ROW_LINE_RE = re.compile(r"^(页眉表|页脚表|表)(\d+) 第(\d+)行: (.*)$", re.M)


def _paragraph_text(paragraph: Any) -> str:
    return "".join(
        node.text or "" for node in paragraph.iter() if node.tag in _TEXT_TAGS
    ).strip()


def _paragraphs_text(container: Any) -> str:
    """单元格内的文字：各段用「 / 」连接，中英分段、多行名都看得出分隔。"""
    parts = (_paragraph_text(p) for p in container.iter(_P))
    return " / ".join(part for part in parts if part)


def _table_lines(table: Table, prefix: str) -> list[str]:
    lines: list[str] = []
    for row_index, row in enumerate(table.rows, start=1):
        # row.cells 对横向合并（同格跨多列）重复返回同一个 cell，按格去重；
        # 纵向合并的续行返回顶部那格，于是合并组的内容在每一行都会出现
        seen: list[Any] = []
        cells: list[str] = []
        for cell in row.cells:
            if any(cell._tc is tc for tc in seen):
                continue
            seen.append(cell._tc)
            cells.append(_paragraphs_text(cell._tc))
        lines.append(f"{prefix} 第{row_index}行: " + " | ".join(cells))
    return lines


def _emit_marginalia(
    container: Any, kind: str, lines: list[str], seen: set[tuple[str, ...]]
) -> None:
    """输出页眉/页脚内容；多节共用同一份页眉时，同内容只出一遍。"""
    paragraphs = tuple(
        text for para in container.paragraphs if (text := _paragraph_text(para._p))
    )
    tables = list(container.tables)
    if not paragraphs and not tables:
        return
    # 各节的 table proxy 不是同一对象，按 XML 文本比较（XmlString 不可哈希，先转 str）
    signature = (kind, *paragraphs, *(str(table._tbl.xml) for table in tables))
    if signature in seen:
        return
    seen.add(signature)
    lines.extend(paragraphs)
    for number, table in enumerate(tables, start=1):
        lines.extend(_table_lines(table, f"{kind}{number}"))


def render_docx_text(data: bytes) -> str:
    """整份 docx 渲染成行式文本：页眉 → 正文 → 页脚。"""
    doc = Document(BytesIO(data))
    even_and_odd = bool(doc.settings.odd_and_even_pages_header_footer)
    lines: list[str] = []
    seen: set[tuple[str, ...]] = set()

    def emit_all(getter: str, kind: str) -> None:
        for section in doc.sections:
            _emit_marginalia(getattr(section, getter), kind, lines, seen)
            if section.different_first_page_header_footer:
                _emit_marginalia(
                    getattr(section, f"first_page_{getter}"), kind, lines, seen
                )
            if even_and_odd:
                _emit_marginalia(
                    getattr(section, f"even_page_{getter}"), kind, lines, seen
                )

    emit_all("header", "页眉表")
    body_table_no = 0
    for child in doc.element.body.iterchildren():
        if child.tag == _P:
            text = _paragraph_text(child)
            if text:
                lines.append(text)
        elif child.tag == _TBL:
            body_table_no += 1
            lines.extend(_table_lines(Table(child, doc), f"表{body_table_no}"))
    emit_all("footer", "页脚表")
    return "\n".join(lines)


def iter_table_rows(text: str) -> Iterator[tuple[str, int, int, list[str]]]:
    """解析 render_docx_text 的表格行：yield (前缀, 表号, 行号, 单元格列表)。"""
    for match in ROW_LINE_RE.finditer(text):
        yield (
            match.group(1),
            int(match.group(2)),
            int(match.group(3)),
            match.group(4).split(" | "),
        )


__all__ = ["ROW_LINE_RE", "iter_table_rows", "render_docx_text"]
