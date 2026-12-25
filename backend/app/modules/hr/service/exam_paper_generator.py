"""笔试试卷生成器 — 基于 {标记} 模板（模板可由用户自维护）。"""

from datetime import date
from io import BytesIO
from typing import Any

from docx import Document
from docx.document import Document as DocxDocument
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml.ns import qn
from docx.shared import Pt
from docx.text.paragraph import Paragraph

from app.modules.hr.service.assessment_questions import format_score
from app.modules.hr.template_utils import find_hr_template_bytes

Question = dict[str, Any]
# 选项的两种存法：{label, text}，或旧数据里的整行字符串（「A. 洗手」）
Option = dict[str, Any] | str

# 试卷分区的顺序与名称；题型不在这四类里的（问答/简答）归到「问答题」
_TYPED_SECTIONS = (
    ("单选题", "choice"),
    ("判断题", "true_false"),
    ("多选题", "multi_choice"),
    ("填空题", "fill_blank"),
)
_CN_NUMERALS = ["一", "二", "三", "四", "五", "六", "七", "八", "九", "十"]


def _replace_para_text(paragraph: Paragraph, text: str) -> None:
    if paragraph.runs:
        paragraph.runs[0].text = text
        for r in paragraph.runs[1:]:
            r.text = ""


def _option_text(option: Option) -> str:
    """选项的展示文本：「A. 洗手」。"""
    if isinstance(option, dict):
        label, text = option.get("label", ""), option.get("text", "")
        return f"{label}. {text}" if label else str(text)
    return str(option)


def _option_letter(option: Option) -> str:
    """选项字母：{label} 或整行字符串开头的字母。"""
    if isinstance(option, dict):
        return str(option.get("label", "")).strip().upper()
    return str(option).strip()[:1].upper()


def exam_sections(questions: list[Question] | None) -> list[tuple[str, list[Question]]]:
    """试题分区：[(题型名, 该题型的题)]，按 单选→判断→多选→填空→问答 排，空题型不出。

    学员卷和参考答案共用这一份分区，两边的题号、分区才对得上。
    """
    typed = {qtype: [q for q in questions or [] if q.get("type") == qtype] for _, qtype in _TYPED_SECTIONS}
    known = {qtype for _, qtype in _TYPED_SECTIONS}
    sections = [(name, typed[qtype]) for name, qtype in _TYPED_SECTIONS]
    sections.append(("问答题", [q for q in questions or [] if q.get("type") not in known]))
    return [(name, qs) for name, qs in sections if qs]


def _add_text(paragraph: Paragraph, text: str) -> None:
    """往段落里写一段 12 号字，并且和下一段同页。"""
    paragraph.paragraph_format.keep_with_next = True
    run = paragraph.add_run(text)
    run.font.size = Pt(12)


def _add_question(doc: DocxDocument, no: int, q: Question) -> None:
    """一道题：题干一行，下面是选项 / 判断框 / 作答横线。

    题里各段都设了「与下段同页」，分页只会落在题和题之间，不会把一道题拆到两页上。
    分值紧跟题号写（「5.（10分）……」）：放在行尾的话，行将满时会被拆成两行——右对齐制表位照样拆；
    拆成「题干 | 分值」两格的表虽然不拆，但表格和下面的选项锁不到同一页上。
    """
    q_text = q.get("question") or q.get("content") or ""
    _add_text(doc.add_paragraph(), f"{no}.（{q.get('score', '')}分）{q_text}")

    for opt in q.get("options") or []:
        _add_text(doc.add_paragraph(), f"    {_option_text(opt)}")
    if q.get("type") == "true_false":
        _add_text(doc.add_paragraph(), "    对 □    错 □")
    if q.get("type") == "fill_blank":
        _add_text(doc.add_paragraph(), "    ____________________")
    if q.get("type") not in ("choice", "true_false", "multi_choice", "fill_blank"):
        # 问答/简答：留答题横线
        _add_text(doc.add_paragraph(), "    " + "_" * 46)
        _add_text(doc.add_paragraph(), "    " + "_" * 46)
    doc.add_paragraph("")


def _answer_text(q: Question) -> str:
    """参考答案的写法：选择题连选项内容一起写（阅卷不用翻卷子对选项），其余照答案原文。"""
    answer = str(q.get("answer") or "").strip()
    options: list[Option] = q.get("options") or []
    if options and q.get("type") in ("choice", "multi_choice") and answer:
        letters = {ch for ch in answer.upper() if ch.isalpha()}
        chosen = [opt for opt in options if _option_letter(opt) in letters]
        if chosen:
            return "；".join(_option_text(opt) for opt in chosen)
    return answer or "（无参考答案）"


def _add_section_heading(doc: DocxDocument, section_no: int, name: str, count: int) -> None:
    """分区标题（「一、单选题（共6题）」）：和它下面第一道题同页，不留个标题在页底。"""
    p = doc.add_paragraph()
    p.paragraph_format.keep_with_next = True
    run = p.add_run(f"{_CN_NUMERALS[section_no - 1]}、{name}（共{count}题）")
    run.bold = True
    run.font.size = Pt(14)
    blank = doc.add_paragraph("")
    blank.paragraph_format.keep_with_next = True


def generate_exam_paper_docx(
    *, subject: str, department: str | None = None,
    training_date: date | None = None, training_method: str | None = None,
    questions: list[Question] | None = None, full_score: int | float = 100, pass_line: int = 60,
    template_bytes: bytes | None = None,
) -> BytesIO:
    raw = template_bytes or find_hr_template_bytes("exam_paper")
    doc = Document(BytesIO(raw))

    # 替换标题占位符
    for p in doc.paragraphs:
        if "{{培训内容}}" in (p.text or ""):
            _replace_para_text(p, f"{subject or ''}试题")
            break

    # 添加题目（学员卷不带答案；参考答案另出一份，见 generate_exam_answer_key_docx）
    no = 1
    for section_no, (name, qs) in enumerate(exam_sections(questions), start=1):
        _add_section_heading(doc, section_no, name, len(qs))
        for q in qs:
            _add_question(doc, no, q)
            no += 1

    buf = BytesIO()
    doc.save(buf)
    buf.seek(0)
    return buf


def generate_exam_answer_key_docx(
    *, subject: str, questions: list[Question] | None = None, template_bytes: bytes | None = None,
) -> BytesIO:
    """试卷参考答案（单独一份，给阅卷的人）：和学员卷同一份模板（页眉、纸张一致），分区和题号与学员卷一致。"""
    raw = template_bytes or find_hr_template_bytes("exam_paper")
    doc = Document(BytesIO(raw))
    title = f"{subject or ''}试题 参考答案"
    heading = next((p for p in doc.paragraphs if "{{培训内容}}" in (p.text or "")), None)
    if heading is not None:
        _replace_para_text(heading, title)
        # 标题后面是学员卷的「制定人 / 部门 / 姓名 / 得分」栏，参考答案用不上：去掉
        # （带分节属性的那段留着，删了页面设置就跟着没了）
        body = doc.element.body
        after_title = False
        for element in list(body):
            if element is heading._element:
                after_title = True
            elif (
                after_title
                and element.tag == qn("w:p")
                and element.find(f"{qn('w:pPr')}/{qn('w:sectPr')}") is None
            ):
                body.remove(element)
    else:
        # 模板里没放标题标记：自己补一个居中标题
        heading = doc.add_paragraph()
        heading.alignment = WD_ALIGN_PARAGRAPH.CENTER
        run = heading.add_run(title)
        run.bold = True
        run.font.size = Pt(16)
        body = doc.element.body
        body.remove(heading._element)
        body.insert(0, heading._element)

    total = sum(float(q.get("score") or 0) for q in questions or [])
    _add_text(doc.add_paragraph(), f"满分 {format_score(total)} 分")
    doc.add_paragraph("")

    no = 1
    for section_no, (name, qs) in enumerate(exam_sections(questions), start=1):
        _add_section_heading(doc, section_no, name, len(qs))
        for q in qs:
            score_text = format_score(q.get("score")) or "0"
            run = doc.add_paragraph(f"{no}. {_answer_text(q)}（{score_text}分）").runs[0]
            run.font.size = Pt(12)
            no += 1
        doc.add_paragraph("")

    buf = BytesIO()
    doc.save(buf)
    buf.seek(0)
    return buf


def generate_exam_paper(paper: Any, template_bytes: bytes | None = None) -> BytesIO:
    """从 ExamPaper ORM 对象生成 Word 文档。"""
    questions: dict[str, Any] = paper.questions or {}
    # 按来源分类标注 type，兼容无 type 字段的旧数据
    type_map: dict[str, str] = {
        "choice_questions": "choice",
        "true_false_questions": "true_false",
        "multi_choice_questions": "multi_choice",
        "fill_blank_questions": "fill_blank",
    }
    q_list: list[Question] = []
    for key, qtype in type_map.items():
        for q in questions.get(key) or []:
            q_copy = dict(q)
            q_copy["type"] = qtype
            q_list.append(q_copy)

    return generate_exam_paper_docx(
        subject=paper.subject,
        department=paper.department,
        training_date=paper.training_date,
        training_method=paper.training_method,
        questions=q_list,
        full_score=paper.full_score,
        pass_line=paper.pass_line,
        template_bytes=template_bytes,
    )
