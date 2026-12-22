"""Generate pre-job training plan documents from templates."""

from copy import deepcopy
from datetime import date
from io import BytesIO
from typing import Any

from docx import Document
from docx.document import Document as DocumentObject
from docx.oxml.ns import qn
from docx.table import _Cell, _Row
from docx.text.paragraph import Paragraph

from app.modules.hr.docx_dates import format_doc_date
from app.modules.hr.template_utils import find_hr_template_bytes


def _replace_in_paragraph(paragraph: Paragraph, mapping: dict[str, str]) -> None:
    """Replace placeholders in a paragraph, handling markers split across runs."""
    full_text = paragraph.text
    for ph, val in mapping.items():
        if ph in full_text:
            full_text = full_text.replace(ph, val)
    if full_text != paragraph.text:
        for run in paragraph.runs:
            run.text = ""
        if paragraph.runs:
            paragraph.runs[0].text = full_text


def _replace_in_cell(cell: _Cell, mapping: dict[str, str]) -> None:
    """Replace placeholders in all paragraphs of a cell."""
    for paragraph in cell.paragraphs:
        _replace_in_paragraph(paragraph, mapping)


def _cleanup_markers(doc: DocumentObject) -> None:
    """Remove template loop markers from all paragraphs."""
    markers = [
        "{#岗位异动培训}", "{/岗位异动培训}",
        "{#培训内容}", "{/培训内容}",
        "{$index+1}",
        "{培训类别}", "{培训师}", "{培训方式}",
    ]
    for table in doc.tables:
        for row in table.rows:
            for cell in row.cells:
                for paragraph in cell.paragraphs:
                    text = paragraph.text
                    for marker in markers:
                        text = text.replace(marker, "")
                    if text != paragraph.text:
                        for run in paragraph.runs:
                            run.text = ""
                        if paragraph.runs:
                            paragraph.runs[0].text = text


def generate_prejob_training_plan(
    person: Any,
    training_items: list[dict[str, str]] | None = None,
    training_position: str | None = None,
    template_bytes: bytes | None = None,
    department: str | None = None,
    transfer_type: str | None = None,
) -> BytesIO:
    """根据人员数据和培训内容生成岗前培训计划 Word 文档。

    Args:
        person: 人员对象，需有 name, department, position, hire_date,
                education, school, graduation_date, qualification_text, transfer_history
        training_items: 培训内容列表，每项包含 training_category, trainer, training_method
        training_position: 培训岗位。员工的实际岗位名常与培训岗位不同（如「万古纯化」对「工艺员」），
                传入时「体现岗位」写培训岗位，否则写员工实际岗位
        department: 体现部门覆盖值。转岗/晋升员工传最近一次异动的目标部门（异动记录
                不回写档案，档案/入职台账同步跟进前按异动口径出文档），不传写 person 的部门
        transfer_type: 异动类别覆盖值（晋升/转岗/产假复岗）。传入时「异动类别」写它；
                不传沿用原口径：transfer_history 文本有值写「岗位变动」，否则「新员工」
    """
    raw = template_bytes or find_hr_template_bytes("prejob_plan")
    doc = Document(BytesIO(raw))

    def s(val: Any) -> str:
        """文档里的文本值；日期写 2026.12.01，其余原样。"""
        if isinstance(val, date):
            return format_doc_date(val)
        if val is None:
            return ""
        return str(val)

    employee_map = {
        "{姓名}": s(getattr(person, "name", None)),
        "{学历}": s(getattr(person, "education", None)),
        "{毕业院校}": s(getattr(person, "school", None)),
        "{毕业时间}": s(getattr(person, "graduation_date", None)),
        "{体现部门}": s(department or getattr(person, "department", None)),
        "{体现岗位}": s(training_position or getattr(person, "position", None)),
        "{入职日期}": s(getattr(person, "hire_date", None)),
        # 模板这一栏的标题是「职称 / Title」：取名单「资格」列（职称／职业资格），
        # 与个人培训登记表、员工花名册同口径（2026-12-21 修复：此前误填学习形式）
        "{证书}": s(getattr(person, "qualification_text", None)),
        "{异动类别}": (
            transfer_type
            or ("岗位变动" if getattr(person, "transfer_history", None) else "新员工")
        ),
    }

    # Fill employee placeholders
    for table in doc.tables:
        for row in table.rows:
            for cell in row.cells:
                _replace_in_cell(cell, employee_map)

    # Fill training content loop
    if training_items and len(doc.tables) >= 2:
        _fill_training_table(doc, training_items)

    _cleanup_markers(doc)

    buffer = BytesIO()
    doc.save(buffer)
    buffer.seek(0)
    return buffer


def _fill_training_table(doc: DocumentObject, items: list[dict[str, str]]) -> None:
    """Populate Table 1 with training content rows."""
    table = doc.tables[1]

    template_row: _Row | None = None
    for row in table.rows:
        row_text = "".join(c.text for c in row.cells)
        if "{#培训内容}" in row_text or "{培训类别}" in row_text:
            template_row = row
            break
    if template_row is None:
        return

    from docx.oxml import OxmlElement

    # 扫描模板行，按原始文本内容定位每个字段的 XML cell 索引
    xml_cells = template_row._tr.findall(qn('w:tc'))
    idx_cell: int | None = None          # {$index+1}
    category_cell: int | None = None     # {培训类别}（合并单元格首格）
    date_cell: int | None = None         # 空单元格（计划完成期限）
    trainer_cell: int | None = None      # {培训师}（合并单元格首格）
    method_cell: int | None = None       # {培训方式}

    for ci, tc in enumerate(xml_cells):
        p_text = "".join(t.text or "" for t in tc.iter(qn('w:t')))

        if "{$index+1}" in p_text:
            idx_cell = ci
        elif "{培训类别}" in p_text and category_cell is None:
            category_cell = ci
        elif "{培训师}" in p_text and trainer_cell is None:
            trainer_cell = ci
        elif "{培训方式}" in p_text:
            method_cell = ci

    # 计划完成期限：培训类别和培训师之间的空单元格（取第一个）
    if category_cell is not None and trainer_cell is not None:
        for ci in range(category_cell + 1, trainer_cell):
            p_text = "".join(t.text or "" for t in xml_cells[ci].iter(qn('w:t')))
            if not p_text.strip():
                date_cell = ci
                break

    def _set_cell_text(xml_cell: Any, value: str) -> None:
        for p_elem in xml_cell.findall(qn('w:p')):
            xml_cell.remove(p_elem)
        new_p = OxmlElement('w:p')
        new_r = OxmlElement('w:r')
        new_t = OxmlElement('w:t')
        new_t.text = value
        new_t.set(qn('xml:space'), 'preserve')
        new_r.append(new_t)
        new_p.append(new_r)
        xml_cell.append(new_p)

    for idx, item in enumerate(items):
        new_tr = deepcopy(template_row._tr)
        template_row._tr.addprevious(new_tr)
        new_cells = new_tr.findall(qn('w:tc'))

        if idx_cell is not None:
            _set_cell_text(new_cells[idx_cell], str(idx + 1))
        if category_cell is not None:
            _set_cell_text(new_cells[category_cell], item.get("training_category", ""))
        if date_cell is not None:
            _set_cell_text(new_cells[date_cell], format_doc_date(item.get("plan_date")))
        if trainer_cell is not None:
            _set_cell_text(new_cells[trainer_cell], item.get("trainer", "") or "")
        if method_cell is not None:
            _set_cell_text(new_cells[method_cell], item.get("training_method", "") or "")

    table._tbl.remove(template_row._tr)
