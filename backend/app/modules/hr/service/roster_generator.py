"""花名册 Word 文档生成器"""

import re
from copy import deepcopy
from datetime import date
from io import BytesIO

from docx import Document
from docx.document import Document as DocumentObject
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Pt
from docx.table import Table
from docx.text.paragraph import Paragraph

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

    # 页眉（页码「第␣␣页，共␣␣页」等）是表单格式的一部分，模板写什么样导出就什么样，
    # 这里不做任何改写——以前往「第/共」后面补「____」会把用户真实表单的页码挤变形。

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

    # 表尾签名栏（颁发人/编制人/审核人）恒定跟着表格：数据行排满页底时它跟最后一名员工一起翻页，
    # 不允许签名栏单独出现在一页上
    _keep_signature_block_with_table(table, len(employees))
    # 表格后面的空段落压扁：数据行+签名栏恰好排满一页时，它们不再把版面顶出一页只有页眉的空白页
    _collapse_empty_paragraphs_after_table(doc, table)

    return _save(doc)


def _keep_signature_block_with_table(table: Table, data_row_count: int) -> None:
    """把表尾签名栏与最后一名员工行设成「与下段同页」整块绑定。

    页底放不下签名栏时，最后一名员工行跟着签名栏一起翻页——签名栏永远贴着表格、
    不会单独出现在一页上。数据行是 1..data_row_count，之后的行都是签名栏；签名栏
    最后一行不再设，免得把表格后面的空段落也拖到下一页。自定义模板数据行后面
    没有签名行时（last_row_idx == data_row_count）不做任何绑定，避免把孤零零一行
    数据拖到新页。
    """
    last_row_idx = len(table.rows) - 1
    # 合并单元格会重复出现，按格子元素去重
    for row in table.rows[data_row_count:last_row_idx]:
        for tc in dict.fromkeys(cell._tc for cell in row.cells):
            for p_el in tc.findall(qn("w:p")):
                Paragraph(p_el, table).paragraph_format.keep_with_next = True


# run 里有这些元素就不当空段落处理（图片、域、分页符都要原样留着）；
# 制表符只认 run 里的（w:r/w:tab）：模板段落 pPr 里的 <w:tabs> 制表位定义不是内容，
# 照签到表那版直接 find(".//w:tab") 会把 WPS 模板的空段落全数误判成有内容、一个都压不到
_CONTENT_TAGS = (
    qn("w:drawing"), qn("w:pict"), qn("w:object"), qn("w:br"),
    qn("w:fldChar"), qn("w:fldSimple"), qn("w:instrText"),
)


def _collapse_empty_paragraphs_after_table(doc: DocumentObject, table: Table) -> None:
    """表格后面的空段落压到 1 磅高：表格排满页底时它们不再被挤到新的一页，多出一页只有页眉的空白页。

    花名册模板表格后面留着两个空段落，数据行+签名栏恰好排满一页时它们会单独成页——
    与签到表同一根因（signin_document_generator 同名函数是 12-08 验证过的修法）。
    段前段后的行距变体（w:beforeLines/w:afterLines，WPS 按行计的间距）一并清零，
    否则光压 w:before/w:after 时它们仍然生效。
    """
    children = list(doc.element.body)
    for el in children[children.index(table._tbl) + 1:]:
        if el.tag != qn("w:p"):
            continue
        if "".join(t.text or "" for t in el.iter(qn("w:t"))).strip():
            continue
        if any(el.find(".//" + tag) is not None for tag in _CONTENT_TAGS):
            continue
        if el.find(f".//{qn('w:r')}/{qn('w:tab')}") is not None:
            continue
        p_pr = el.find(qn("w:pPr"))
        if p_pr is not None and p_pr.find(qn("w:sectPr")) is not None:
            continue  # 分节符段落原样留着
        fmt = Paragraph(el, doc).paragraph_format
        fmt.space_before = Pt(0)
        fmt.space_after = Pt(0)
        fmt.line_spacing = Pt(1)
        # 不对齐文档网格：否则 1 磅的行会被撑回一整格
        if p_pr is None:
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
        spacing = p_pr.find(qn("w:spacing"))
        if spacing is not None:
            for attr in ("w:beforeLines", "w:afterLines"):
                if spacing.get(qn(attr)) is not None:
                    spacing.set(qn(attr), "0")


def _save(doc: DocumentObject) -> BytesIO:
    buf = BytesIO()
    doc.save(buf)
    buf.seek(0)
    return buf
