"""离职证明生成：docxtpl 模板回填 → docx → PDF。

模板 ``assets/hr/离职证明模板.docx`` 由公司现行版式（表单编号 HR-RE-013）改写：正文一段
合并成一个 run 放占位符，页眉、印章浮动图、落款原样保留。原件内嵌的方正仿宋是只含原件
那几个字的子集，已剥掉——留着的话新员工的姓名、日期会回退成别的字体，正文成了拼盘；
字体统一在转 PDF 时兜底（见 docx_pdf）。
"""

import io
from dataclasses import dataclass
from datetime import date

from docxtpl import DocxTemplate  # type: ignore[import-untyped]

from app.modules.hr.offboarding import docx_pdf
from app.modules.hr.template_utils import find_hr_template

TEMPLATE_NAME = "离职证明模板.docx"


@dataclass(frozen=True, slots=True)
class CertificateFields:
    """证明上要填的全部字段（日期在这里已是 date，渲染时才格式化）。"""

    name: str
    id_number: str
    entry_date: date
    department: str
    position: str
    leave_date: date
    leave_reason: str
    issued_date: date


def fmt_date(value: date) -> str:
    """证明上的日期写法与原件一致：2026年3月4日（月日不补零）。"""
    return f"{value.year}年{value.month}月{value.day}日"


def render_docx(fields: CertificateFields) -> bytes:
    """模板回填后的 docx 字节。

    autoescape：姓名、部门里可能有 & <，docxtpl 是把渲染结果当 XML 片段拼进去的，
    不转义会生成打不开的文档。
    """
    template = DocxTemplate(str(find_hr_template(TEMPLATE_NAME)))
    template.render({
        "name": fields.name,
        "id_number": fields.id_number,
        "entry_date": fmt_date(fields.entry_date),
        "department": fields.department,
        "position": fields.position,
        "leave_reason": fields.leave_reason,
        "leave_date": fmt_date(fields.leave_date),
        "issued_date": fmt_date(fields.issued_date),
    }, autoescape=True)
    buffer = io.BytesIO()
    template.save(buffer)
    return buffer.getvalue()


async def render_pdf(fields: CertificateFields) -> bytes:
    """证明 PDF：填好的 docx 交给服务端 LibreOffice 转。"""
    return await docx_pdf.docx_to_pdf(render_docx(fields))
