"""个人培训登记表 Word 文档生成器

模板为 docxtemplater 风格的单页表格（{#台账}...{/台账} 包裹），
每名员工生成一页登记表，整个部门合并输出为一个 .docx 文件。
"""

import re
from copy import deepcopy
from io import BytesIO
from typing import Any, cast

from docx import Document
from docx.document import Document as DocumentObject
from docx.enum.text import WD_BREAK
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.oxml.text.paragraph import CT_P
from docx.shared import Pt
from docx.table import Table
from docx.text.paragraph import Paragraph

from app.modules.hr.docx_dates import format_doc_date
from app.modules.hr.template_utils import find_hr_template_bytes

# 简单文本占位符 -> 记录字段
_PLACEHOLDERS = ["姓名", "性别", "体现部门", "体现岗位", "学历", "毕业院校", "专业", "证书"]
# 日期占位符：默认模板写作带 customDate 过滤器的 {入职日期| customDate:'…'}，不带过滤器也认；
# 两种写法都统一输出 2026.12.01
_DATE_PLACEHOLDERS = ["毕业时间", "入职日期"]


def _fill_paragraph(paragraph: Paragraph, record: dict[str, Any]) -> None:
    """合并 run 后整体替换占位符（占位符可能被 Word 拆分到多个 run）。"""
    if not paragraph.runs:
        return
    full = "".join(r.text for r in paragraph.runs)
    if "{" not in full:
        return
    for key in _PLACEHOLDERS:
        full = full.replace("{" + key + "}", record.get(key, ""))
    for key in _DATE_PLACEHOLDERS:

        def _replace_date(match: re.Match[str], key: str = key) -> str:
            # key=key：沿用原 lambda 的默认参捕获写法，语义不变（仅为让 mypy 推断）
            return format_doc_date(record.get(key, ""))

        full = re.sub(
            r"\{" + key + r"(?:\|[^}]*)?\}",
            _replace_date,
            full,
        )
    paragraph.runs[0].text = full
    for r in paragraph.runs[1:]:
        r.text = ""


def _fill_table(table: Table, record: dict[str, Any]) -> None:
    for row in table.rows:
        for cell in row.cells:
            for p in cell.paragraphs:
                _fill_paragraph(p, record)


def _shrink_to_one_point(paragraph: Paragraph) -> None:
    """段落高度固定 1 磅、不对齐文档网格（否则 1 磅的行会被撑回一整格）。

    登记表的表格排到页底只剩十几磅，默认字号的空段落要占一整格（约 15.6 磅）放不下，
    会被挤到下一页。
    """
    fmt = paragraph.paragraph_format
    fmt.space_before = Pt(0)
    fmt.space_after = Pt(0)
    fmt.line_spacing = Pt(1)
    snap = OxmlElement("w:snapToGrid")
    snap.set(qn("w:val"), "0")
    paragraph._p.get_or_add_pPr().insert_element_before(
        snap, "w:spacing", "w:ind", "w:contextualSpacing", "w:mirrorIndents",
        "w:suppressOverlap", "w:jc", "w:textDirection", "w:textAlignment",
        "w:textboxTightWrap", "w:outlineLvl", "w:divId", "w:cnfStyle", "w:rPr",
        "w:sectPr", "w:pPrChange",
    )


def _page_break_paragraph(doc: DocumentObject) -> CT_P:
    """构造仅含分页符的 w:p 元素，行高压到 1 磅。

    分页符段落放不下时会被挤到下一页，分页符再把下一张表推到再下一页——每两份登记表
    之间夹一页只有页眉的空白页。
    """
    p = cast(CT_P, OxmlElement("w:p"))
    paragraph = Paragraph(p, doc)
    paragraph.add_run().add_break(WD_BREAK.PAGE)
    _shrink_to_one_point(paragraph)
    return p


def _trailing_empty_paragraph(doc: DocumentObject) -> CT_P:
    """表格后面的收尾空段落（1 磅）。

    正文以表格收尾时 Word / WPS 打开会自己补一个默认字号的空段落，登记表排到页底放不下，
    文档末尾会多一页空白；先放一个 1 磅的占住位。
    """
    p = cast(CT_P, OxmlElement("w:p"))
    _shrink_to_one_point(Paragraph(p, doc))
    return p


def generate_training_registration_sync(
    records: list[dict[str, Any]],
    template_bytes: bytes | None = None,
) -> BytesIO:
    """生成个人培训登记表。records: 每名员工一个占位符字段 dict。"""
    raw = template_bytes or find_hr_template_bytes("training_registration")
    doc = Document(BytesIO(raw))

    # 移除 {#台账} / {/台账} 循环标记段落（空名单也要清，避免导出字面量）
    for paragraph in list(doc.paragraphs):
        text = paragraph.text.strip()
        if text in ("{#台账}", "{/台账}"):
            paragraph._element.getparent().remove(paragraph._element)

    if not doc.tables or not records:
        return _save(doc)

    # 先保留一份未填充的表格副本，再逐人克隆填充
    source_tbl = doc.tables[0]._tbl
    pristine = deepcopy(source_tbl)

    _fill_table(doc.tables[0], records[0])

    last_el = source_tbl
    for record in records[1:]:
        brk = _page_break_paragraph(doc)
        last_el.addnext(brk)
        new_tbl = deepcopy(pristine)
        brk.addnext(new_tbl)
        last_el = new_tbl
        _fill_table(doc.tables[-1], record)

    last_el.addnext(_trailing_empty_paragraph(doc))
    return _save(doc)


def _save(doc: DocumentObject) -> BytesIO:
    buf = BytesIO()
    doc.save(buf)
    buf.seek(0)
    return buf
