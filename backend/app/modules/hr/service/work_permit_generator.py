"""Generate 上岗证 (work permit) from DOCX template."""

from io import BytesIO
from typing import Any

from docx import Document
from docx.document import Document as DocumentObject

from app.modules.hr.docx_dates import format_doc_date
from app.modules.hr.service.training_person import TrainingPerson
from app.modules.hr.template_utils import find_hr_template_bytes

# 新员工入职培训的固定必修课（2026-12-18 用户口径）：上岗证的培训内容不管什么岗位
# 都必然包含这三项，授课人固定；页面按岗位带出的 SOP 板块内容跟在其后。
WORK_PERMIT_REQUIRED_ITEMS: tuple[dict[str, str], ...] = (
    {"content": "企业文化与制度", "trainer": "刘欣文"},
    {"content": "安全培训教育", "trainer": "段荣梅"},
    {"content": "GMP基础知识", "trainer": "徐媛"},
)


def _replace_all(doc: DocumentObject, placeholders: dict[str, str]) -> None:
    ordered = sorted(placeholders.items(), key=lambda kv: -len(kv[0]))
    for table in doc.tables:
        for row in table.rows:
            for cell in row.cells:
                for para in cell.paragraphs:
                    for key, val in ordered:
                        if key in para.text:
                            para.text = para.text.replace(key, val)


def generate_work_permit(
    employee: TrainingPerson,
    training_items: list[dict[str, Any]] | None = None,
    template_bytes: bytes | None = None,
    department: str | None = None,
) -> BytesIO:
    """生成上岗证 Word 文档。

    training_items 每项包含: file_name, trainer, plan_date
    - 培训内容: 三门必修课（企业文化与制度/安全培训教育/GMP基础知识，授课人固定）
      排最前，页面按岗位传入的 SOP 板块内容跟在后面，顿号拼接
    - 培训起止日期: 从 plan_date 中取最早和最晚（必修课没有计划日期，不参与计算）
    - 培训师: 必修课授课人 + 各行培训师，去重后顿号拼接
    department: 体现部门覆盖值。转岗/晋升员工传最近一次异动的目标部门
    （异动记录不回写档案，档案同步跟进前按异动口径出文档），不传写员工档案部门
    """
    raw = template_bytes or find_hr_template_bytes("work_permit")
    doc = Document(BytesIO(raw))

    # ── 计算培训计划的日期和内容 ──
    # 页面传入的行与必修课同名时去重（保留必修课的固定授课人口径）
    required_names = {it["content"] for it in WORK_PERMIT_REQUIRED_ITEMS}
    items = [
        it for it in (training_items or [])
        if (it.get("content") or it.get("file_name") or "").strip() not in required_names
    ]
    dates: list[Any] = [it.get("plan_date") for it in items if it.get("plan_date")]
    content_names = [it["content"] for it in WORK_PERMIT_REQUIRED_ITEMS]
    content_names += [it.get("content") or it.get("file_name") or "" for it in items]
    trainer_names: list[str] = [it["trainer"] for it in WORK_PERMIT_REQUIRED_ITEMS]
    for it in items:
        t = (it.get("trainer") or "").strip()
        if t and t not in trainer_names:
            trainer_names.append(t)

    date_range = ""
    if dates:
        sorted_dates = sorted(dates)
        date_range = f"{format_doc_date(sorted_dates[0])} ~ {format_doc_date(sorted_dates[-1])}"

    content_list = "、".join(filter(None, content_names))
    trainer_list = "、".join(trainer_names)

    _replace_all(doc, {
        "{姓名}": employee.name or "",
        "{性别}": employee.gender or "",
        "{学历}": employee.education or "",
        "{体现部门}": department or employee.department or "",
        "{培训起止日期}": date_range,
        "{培训清单内容}": content_list,
        "{培训师}": trainer_list,
    })

    buffer = BytesIO()
    doc.save(buffer)
    buffer.seek(0)
    return buffer
