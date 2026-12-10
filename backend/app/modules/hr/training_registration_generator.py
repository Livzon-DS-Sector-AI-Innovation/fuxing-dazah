"""个人培训登记表 Word 文档生成器

模板为 docxtemplater 风格的单页表格（{#台账}...{/台账} 包裹），
每名员工生成一页登记表，整个部门合并输出为一个 .docx 文件。
"""

import re
from copy import deepcopy
from io import BytesIO
from typing import Any

from docx import Document
from docx.document import Document as DocumentObject
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.oxml.xmlchemy import BaseOxmlElement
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


def _page_break_paragraph() -> BaseOxmlElement:
    """构造仅含分页符的 w:p 元素。"""
    p = OxmlElement("w:p")
    r = OxmlElement("w:r")
    br = OxmlElement("w:br")
    br.set(qn("w:type"), "page")
    r.append(br)
    p.append(r)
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
        brk = _page_break_paragraph()
        last_el.addnext(brk)
        new_tbl = deepcopy(pristine)
        brk.addnext(new_tbl)
        last_el = new_tbl
        _fill_table(doc.tables[-1], record)

    return _save(doc)


def _save(doc: DocumentObject) -> BytesIO:
    buf = BytesIO()
    doc.save(buf)
    buf.seek(0)
    return buf
