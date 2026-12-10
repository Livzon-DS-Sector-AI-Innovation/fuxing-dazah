"""花名册 Word 文档生成器"""

import re
from copy import deepcopy
from datetime import date
from io import BytesIO

from docx import Document
from docx.document import Document as DocumentObject

from app.modules.hr.docx_dates import format_doc_date
from app.modules.hr.template_utils import find_hr_template_bytes


def generate_roster_sync(
    employees: list[tuple[str | None, str | None, str | None, str | None, date | str | None, str | None]],
    department: str | None = None,
    template_bytes: bytes | None = None,
) -> BytesIO:
    """同步生成花名册。employees: list of (name, department, gender, education, hire_date, work_status)

    「备注」列写名单上的员工状态（在岗/产假/病假/事假），标记是 {员工状态}；
    2026-12 之前「备注」格里写的是 {人员状态}，上传过的自定义模板沿用同一个口径，
    两个标记导出的是同一个值。
    """
    raw = template_bytes or find_hr_template_bytes("roster")
    doc = Document(BytesIO(raw))

    # 修正页眉：保持 run 结构，仅加下划线
    for section in doc.sections:
        for p in section.header.paragraphs:
            for r in p.runs:
                t = r.text or ''
                if t.strip() == '第':
                    r.text = '第____'
                elif t.strip() == '共':
                    r.text = '共____'

    table = doc.tables[0]
    if len(table.rows) < 2 or not employees:
        return _save(doc)

    template_row = table.rows[1]
    tr_el = template_row._tr

    # Clone rows
    last_tr = tr_el
    for _ in range(1, len(employees)):
        new_tr = deepcopy(tr_el)
        last_tr.addnext(new_tr)
        last_tr = new_tr

    # Fill rows
    for i, emp in enumerate(employees):
        row_idx = 1 + i
        if row_idx >= len(table.rows):
            break
        name, dept, gender, edu, hire_date, work_status = emp
        # 入职日期统一写 2020.01.01；模板里带不带 customDate 过滤器写法都认
        hire_str = format_doc_date(hire_date)

        mapping = {
            "{$index+1}": str(i + 1),
            "{体现部门}": dept or "",
            "{姓名}": name or "",
            "{性别}": gender or "",
            "{学历}": edu or "",
            "{员工状态}": work_status or "在岗",
            # 旧写法兼容：当时的「备注」格写的是 {人员状态}，按同一口径输出员工状态
            "{人员状态}": work_status or "在岗",
        }

        for cell in table.rows[row_idx].cells:
            if not cell.paragraphs or not cell.paragraphs[0].runs:
                continue
            full = "".join(r.text for r in cell.paragraphs[0].runs)
            for ph, val in mapping.items():
                full = full.replace(ph, val)
            full = re.sub(r'\{入职日期(?:\|[^}]*)?\}', lambda _m: hire_str, full)
            full = re.sub(r'\{\#[\w一-鿿/]+\}', '', full)
            full = re.sub(r'\{\/[\w一-鿿/]+\}', '', full)

            cell.paragraphs[0].runs[0].text = full
            for r in cell.paragraphs[0].runs[1:]:
                r.text = ""

    return _save(doc)


def _save(doc: DocumentObject) -> BytesIO:
    buf = BytesIO()
    doc.save(buf)
    buf.seek(0)
    return buf
