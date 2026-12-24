"""Generate training sign-in sheet (签到表) from marker-based Word template.

Uses the user-maintainable template (markers documented in
training_template_registry, key ``training_signin_sheet``).  Every employee
gets a clone of the ``{姓名}`` template row inside the template's one table;
the rows above it are marked as repeating header rows, so when the table
outruns a page Word/WPS carry it over themselves and every page opens with
the training info.  Header markers ``{页码}`` / ``{总页数}`` are blanked
out: the 「第__页/共__页」栏 stays in the header for employees to hand-write
the page numbers (no auto page numbers).

No page breaks are written.  A full sheet reaches to the last centimetre of
the page (页眉约 5cm + 表头 5 行 + 15 人), so the empty paragraphs a manual
break needs at the bottom of the page are the first thing to spill over — and
the break then pushes the next page's table one page further, leaving a
blank page in between.
"""

import copy
from datetime import date, datetime
from io import BytesIO

from docx import Document
from docx.document import Document as DocumentObject
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Pt
from docx.table import Table
from docx.text.paragraph import Paragraph

from app.modules.hr.docx_dates import format_doc_date
from app.modules.hr.docx_markers import (
    clear_unused_markers,
    find_row_index_by_marker,
    remove_row,
    replace_markers,
    replace_markers_in_row,
)
from app.modules.hr.schemas import TrainingSignInSheetInput
from app.modules.hr.template_utils import find_hr_template_bytes

# 页眉页码标记：导出时清成空白——栏目留着、页码员工手写；缺失时保持模板原样
PAGE_MARKER = "{页码}"
TOTAL_MARKER = "{总页数}"
PAGE_BLANK = "   "  # 与模板原先的手填空栏一致（3 个空格）

# 员工签到模板行定位标记与行内标记
NAME_MARKER = "{姓名}"
DEPT_MARKER = "{体现部门}"


def _compute_duration_hours(start: str | None, end: str | None) -> str:
    if not start or not end:
        return ""
    try:
        s = datetime.strptime(start, "%H:%M")
        e = datetime.strptime(end, "%H:%M")
        diff_hours = (e - s).total_seconds() / 3600
        if diff_hours <= 0:
            return ""
        rounded = round(diff_hours * 2) / 2
        if rounded == int(rounded):
            return f"{int(rounded)}小时"
        return f"{rounded}小时"
    except ValueError:
        return ""


def _dash(text: str | None) -> str:
    """没填的项写横杠，导出的签到表不留空白格（与培训通知同口径）."""
    return text if text and text.strip() else "—"


def _fmt_date(
    d: date | None, t_start: str | None, t_end: str | None, label: str,
    d_end: date | None = None,
) -> str:
    """「标签：日期 起止时间」；没有起止时间（自学）时只写「标签：日期」；日期写 2026.12.15.
    d_end（2026-12-23 自学区间）：与 d 不同日时拼成「最早～最晚」，如「自学：2026.01.01～2026.01.03」."""
    if not d:
        return ""
    ds = format_doc_date(d)
    if d_end and d_end != d:
        ds = f"{ds}～{format_doc_date(d_end)}"
    if t_start and t_end:
        return f"{label}：{ds} {t_start}—{t_end}"
    if t_start:
        return f"{label}：{ds} {t_start}"
    return f"{label}：{ds}"


def _fmt_slot(d: str, t_start: str, t_end: str, d_end: str = "") -> str:
    """「日期 起止时间」；没有起止时间（自学）时只写日期；时段里的 ISO 日期转成 2026.12.15.
    d_end（2026-12-23 自学区间）：与 d 不同日时拼成「最早～最晚」，如 2026.01.01～2026.01.03."""
    if not d:
        return ""
    ds = format_doc_date(d)
    if d_end and d_end != d:
        ds = f"{ds}～{format_doc_date(d_end)}"
    if t_start and t_end:
        return f"{ds} {t_start}—{t_end}"
    if t_start:
        return f"{ds} {t_start}"
    return ds


def _compute_hours_text(data: TrainingSignInSheetInput) -> str:
    if data.time_slots:
        total_minutes: float = 0
        for s in data.time_slots:
            t_start = s.get("start", "")
            t_end = s.get("end", "")
            if t_start and t_end:
                try:
                    s_dt = datetime.strptime(t_start, "%H:%M")
                    e_dt = datetime.strptime(t_end, "%H:%M")
                    diff = (e_dt - s_dt).total_seconds() / 60
                    if diff > 0:
                        total_minutes += diff
                except ValueError:
                    pass
        total_hours = round(total_minutes / 30) / 2
        if total_hours <= 0:
            return ""
        return f"{int(total_hours)}小时" if total_hours == int(total_hours) else f"{total_hours}小时"
    face_start = getattr(data, "face_to_face_time_start", None) or data.training_time_start
    face_end = getattr(data, "face_to_face_time_end", None) or data.training_time_end
    return _compute_duration_hours(face_start, face_end)


def _compute_date_text(data: TrainingSignInSheetInput) -> str:
    if data.time_slots:
        slot_parts = []
        for s in data.time_slots:
            d = s.get("date", "")
            if d:
                slot_parts.append(_fmt_slot(d, s.get("start", ""), s.get("end", ""), s.get("date_end", "")))
        return "；".join(slot_parts)
    face_date = getattr(data, "face_date", None) or data.training_date
    self_date = getattr(data, "self_study_date", None)
    self_date_end = getattr(data, "self_study_date_end", None)
    self_start = getattr(data, "self_study_time_start", None)
    self_end = getattr(data, "self_study_time_end", None)
    face_start = getattr(data, "face_to_face_time_start", None) or data.training_time_start
    face_end = getattr(data, "face_to_face_time_end", None) or data.training_time_end
    parts = []
    # 面授必须有时间才写，自学只选了日期也要写
    face_part = _fmt_date(face_date, face_start, face_end, "面授") if face_start else ""
    if face_part:
        parts.append(face_part)
    if self_date:
        parts.append(_fmt_date(self_date, self_start, self_end, "自学", self_date_end))
    date_text = "；".join(parts)
    return date_text or format_doc_date(data.training_date)


def _compute_trainee_text(data: TrainingSignInSheetInput) -> str:
    """培训对象（「x部门 + 群体词」，缺省群体词=全体成员，与培训通知同口径；病假/产假人数可省略）。

    trainee_group / omit_leave_note 走 getattr：兼容各调用方的本地 Input 类。
    调用方给了培训对象全文（trainee_target）就原样写，不再拼部门/群体词，也不附病产假。
    """
    target = (getattr(data, "trainee_target", None) or "").strip()
    if target:
        return target
    group = (getattr(data, "trainee_group", None) or "").strip() or "全体成员"
    people = f"「{data.department}」{group}"
    if getattr(data, "omit_leave_note", False):
        return people
    sick = data.sick_count if data.sick_count is not None else 0
    maternity = data.maternity_count if data.maternity_count is not None else 0
    return people + f"（病假{sick}人、产假{maternity}人除外）"


def _fill_metadata(doc: DocumentObject, data: TrainingSignInSheetInput) -> None:
    """Fill metadata markers (whole document scope; employee row markers untouched)."""
    replace_markers(doc, {
        "{培训内容}": _dash(data.topic),
        "{培训对象}": _compute_trainee_text(data),
        "{培训方式}": _dash(data.training_method),
        "{培训目的}": _dash(data.training_purpose),
        "{课时}": _dash(_compute_hours_text(data)),
        "{考核方式}": _dash(data.assessment_method),
        "{实施日期}": _dash(_compute_date_text(data)),
    })


def _fill_employee_rows(table: Table, employee_names: list[str], employee_departments: dict[str, str], default_department: str) -> None:
    """Clone the ``{姓名}`` template row for each employee and fill name + department."""
    tpl_idx = find_row_index_by_marker(table, NAME_MARKER)
    if tpl_idx is None:
        return

    tpl_row = table.rows[tpl_idx]
    footer_tr = table.rows[-1]._tr  # 培训师签字行固定是最后一行
    if not employee_names:
        # 无人员：移除模板行（与历史行为一致，不保留空白签到行）
        remove_row(table, tpl_idx)
        return
    # 先从干净模板行克隆出其余数据行，再逐行填充（第一人直接填模板行）
    for _ in range(len(employee_names) - 1):
        footer_tr.addprevious(copy.deepcopy(tpl_row._tr))
    for offset, name in enumerate(employee_names):
        replace_markers_in_row(table.rows[tpl_idx + offset], {
            NAME_MARKER: name,
            DEPT_MARKER: employee_departments.get(name, default_department),
        })


def _blank_header_page_numbers(doc: DocumentObject) -> None:
    """把页眉中的 {页码} / {总页数} 标记清成空白：页码栏保留、员工手写；缺失时保持模板原样。"""
    for section in doc.sections:
        header = section.header
        # 模板没有页眉时不访问 paragraphs——python-docx 会就地新建一个空页眉部件
        if header.is_linked_to_previous:
            continue
        for paragraph in header.paragraphs:
            for run in paragraph.runs:
                if PAGE_MARKER in run.text:
                    run.text = run.text.replace(PAGE_MARKER, PAGE_BLANK)
                if TOTAL_MARKER in run.text:
                    run.text = run.text.replace(TOTAL_MARKER, PAGE_BLANK)


# ─── public API ───

def _mark_header_rows_repeating(table: Table, tpl_idx: int) -> None:
    """签到行以上的行是表头：标成「标题行重复」，表格自动续页时每页顶部都带培训信息。"""
    for row in table.rows[:tpl_idx]:
        tr_pr = row._tr.get_or_add_trPr()
        if tr_pr.find(qn("w:tblHeader")) is None:
            tr_pr.insert_element_before(
                OxmlElement("w:tblHeader"),
                "w:tblCellSpacing", "w:jc", "w:hidden", "w:ins", "w:del", "w:trPrChange",
            )


def _keep_trainer_row_with_last_employee(table: Table) -> None:
    """最后一名学员那一行设「与下段同页」：页底放不下时它和培训师签字行一起翻页。"""
    if len(table.rows) < 2:
        return
    last_employee = table.rows[-2]
    # 合并单元格会重复出现，按格子元素去重
    for tc in dict.fromkeys(cell._tc for cell in last_employee.cells):
        for p_el in tc.findall(qn("w:p")):
            Paragraph(p_el, table).paragraph_format.keep_with_next = True


# 段落里有这些元素就不当空段落处理（图片、域、分页符、分节符都要原样留着）
_NON_BLANK_TAGS = (
    qn("w:drawing"), qn("w:pict"), qn("w:object"), qn("w:br"), qn("w:tab"),
    qn("w:fldChar"), qn("w:fldSimple"), qn("w:instrText"), qn("w:sectPr"),
)


def _collapse_empty_paragraphs_after_table(doc: DocumentObject, table: Table) -> None:
    """表格后面的空段落压到 1 磅高：表格排到页底时它不会被挤到新的一页，留出一页空白。"""
    children = list(doc.element.body)
    for el in children[children.index(table._tbl) + 1:]:
        if el.tag != qn("w:p"):
            continue
        if "".join(t.text or "" for t in el.iter(qn("w:t"))).strip():
            continue
        if any(el.find(".//" + tag) is not None for tag in _NON_BLANK_TAGS):
            continue
        fmt = Paragraph(el, doc).paragraph_format
        fmt.space_before = Pt(0)
        fmt.space_after = Pt(0)
        fmt.line_spacing = Pt(1)
        # 不对齐文档网格：否则 1 磅的行会被撑回一整格
        p_pr = el.get_or_add_pPr()
        snap = p_pr.find(qn("w:snapToGrid"))
        if snap is None:
            snap = OxmlElement("w:snapToGrid")
            p_pr.insert_element_before(
                snap, "w:spacing", "w:ind", "w:contextualSpacing", "w:mirrorIndents",
                "w:suppressOverlap", "w:jc", "w:textDirection", "w:textAlignment",
                "w:textboxTightWrap", "w:outlineLvl", "w:divId", "w:cnfStyle", "w:rPr",
                "w:sectPr", "w:pPrChange",
            )
        snap.set(qn("w:val"), "0")


def generate_training_sign_in_sheet(
    data: TrainingSignInSheetInput,
    template_bytes: bytes | None = None,
) -> BytesIO:
    """Generate sign-in sheet from template, matching the preview layout.

    Everyone goes into the template's single table.  No page breaks are
    written (see module docstring): the rows above ``{姓名}`` repeat on every
    page and Word/WPS flow the sign-in rows across pages by themselves.
    """
    raw = template_bytes or find_hr_template_bytes("training_signin_sheet")
    doc = Document(BytesIO(raw))
    _fill_metadata(doc, data)

    table = doc.tables[0]
    tpl_idx = find_row_index_by_marker(table, NAME_MARKER)
    _fill_employee_rows(table, data.employee_names, data.employee_departments, data.department)
    if tpl_idx is not None:
        _mark_header_rows_repeating(table, tpl_idx)
        if data.employee_names:
            _keep_trainer_row_with_last_employee(table)
    _collapse_empty_paragraphs_after_table(doc, table)

    _blank_header_page_numbers(doc)
    clear_unused_markers(doc)

    buf = BytesIO()
    doc.save(buf)
    buf.seek(0)
    return buf
