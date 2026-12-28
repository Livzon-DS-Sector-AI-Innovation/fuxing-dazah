"""现场问答/实操记录表 Word 文档生成器 — 基于 {标记} 模板（模板可由用户自维护）。

模板标记清单见 training_template_registry（键 qa_record）：
- 头部：{培训内容} {实施日期} {培训方式} {培训对象} {培训目的}
- 考题模板行（以 {题目} 定位）：{$index+1} {文件编号} {题目} {正确答案} {分值}
- 受训人模板行（以 {姓名} 定位）：{姓名} {答题结果} {考核日期} {总分}
考题区/受训人区按数据条数克隆模板行；无考题时考题区保留空白行供打印后手写。
考题行与受训人行各在自己所在的表里定位：默认模板是「考题表 + 得分表」两张表（各带培训
信息栏与列头、中间分页，表头行设了「重复标题行」，翻页时每页顶部都带表头）；两类行写在
同一张表里的单表模板照常可用。
表头里系统该填的项（内容/日期/方式/对象）没内容时写「—」，与培训通知/签到表/效果评估表同口径；
考题没有 SOP 编号时（多见于年度计划带的题）「文件编号」栏写「——」不留白（2026-12-17 用户）；
培训目的写登记表/厂级一级输入的值（没填留空手写）、签字保持留空。受训人得分：调用方传 scores 写成绩，没传成绩
但开了 auto_fill_scores（12-10 用户拍板：导出即随机生成）且带题目时按考核矩阵
随机赋分的口径自动生成（见 qa_auto_scores）；其余情况留空现场手写。
"""

import copy
from datetime import date
from io import BytesIO
from typing import Any

from docx import Document
from docx.document import Document as DocumentObject
from docx.oxml.ns import qn
from docx.oxml.table import CT_Row
from docx.table import Table
from docx.text.paragraph import Paragraph

from app.modules.hr.docx_dates import format_doc_date
from app.modules.hr.docx_markers import (
    clear_unused_markers,
    find_row_index_by_marker,
    remove_row,
    replace_markers,
    replace_markers_in_row,
    row_text,
    set_cell_text,
)
from app.modules.hr.service.assessment_questions import format_score
from app.modules.hr.template_utils import find_hr_template_bytes

# 无题目导出时，考题区保留的空白行数（供打印后手写）
_BLANK_QUESTION_ROWS = 5

QUESTION_ANCHOR = "{题目}"
TRAINEE_ANCHOR = "{姓名}"

# 考题行的「文件编号」没填时写它（2026-12-17 用户）：年度计划带的题多没有 SOP 号，这格不留白。
# 与表头空值的单个「—」（_dash）不是一个写法，各按用户给的口径，别合并。
EMPTY_FILE_NO_MARK = "——"


def _clone_row_after(table: Table, tpl_tr: CT_Row, after_tr: CT_Row) -> None:
    """在 after_tr 之后深拷贝插入一行（样式随模板行）。"""
    after_tr.addnext(copy.deepcopy(tpl_tr))


def _find_marker_row(doc: DocumentObject, marker: str) -> tuple[Table, int] | None:
    """返回含指定标记的行所在的表及其行下标；考题行与受训人行可以各在一张表里。"""
    for table in doc.tables:
        idx = find_row_index_by_marker(table, marker)
        if idx is not None:
            return table, idx
    return None


def _remove_row_if_blank(table: Table, idx: int) -> None:
    """删掉模板自带的那一行空白行；那一行有内容就不动。

    单表模板里紧跟考题行的可能就是受训人行（模板没留空白行），不能一律当空白行删掉。
    """
    if idx < len(table.rows) and not row_text(table.rows[idx]).strip():
        remove_row(table, idx)


def _keep_last_trainee_with_signature(table: Table, last_trainee_idx: int) -> None:
    """最后一名受训人行设「与下段同页」：页底放不下时它和培训师签字行一起翻页，签字行不单独落页。"""
    if last_trainee_idx + 1 >= len(table.rows):
        return
    # 合并单元格会重复出现，按格子元素去重
    for tc in dict.fromkeys(cell._tc for cell in table.rows[last_trainee_idx].cells):
        for p_el in tc.findall(qn("w:p")):
            Paragraph(p_el, table).paragraph_format.keep_with_next = True


def _row_fill_mapping(entry: dict[str, Any]) -> dict[str, str]:
    # or '' 归一 None：段落式题库导入的题目 file_no/answer 可能为 null，
    # 直接传给替换函数会抛 "replace() argument 2 must be str, not None"
    return {
        "{$index+1}": str(entry.get("seq") or ""),
        "{文件编号}": _file_no(entry.get("file_no")),
        "{题目}": entry.get("question") or "",
        "{正确答案}": entry.get("answer") or "",
        "{分值}": str(entry.get("score") or ""),
    }


def _file_no(text: str | None) -> str:
    """考题行的文件编号：题目没带 SOP 编号时写「——」，不留白。

    只作用于有题的行；没题目时考题区的空白手写行不写（那是留给人现场填的）。
    """
    return text if text and text.strip() else EMPTY_FILE_NO_MARK


def _dash(text: str | None) -> str:
    """表头里系统该填的项没内容时写横杠，导出的记录表不留空白格（与培训通知/签到表/效果评估表同口径）.

    只用于表头；培训目的（没有数据来源）、受训人得分与签字（现场手写）留空。
    """
    return text if text and text.strip() else "—"


def _trainee_fill_mapping(entry: dict[str, Any]) -> dict[str, str]:
    return {
        "{姓名}": entry.get("name") or "",
        "{答题结果}": entry.get("result_text") or "",
        "{考核日期}": format_doc_date(entry.get("assessed_date")),
        "{总分}": format_score(entry.get("total_score")),
    }


def generate_qa_record(
    *,
    training_content: str = "",
    training_purpose: str = "",
    training_date: date | None = None,
    training_method: str = "",
    training_department: str = "",
    questions: list[dict[str, Any]] | None = None,
    trainee_names: list[str] | None = None,
    scores: list[dict[str, Any]] | None = None,
    auto_fill_scores: bool = False,
    trainer_name: str = "",
    trainee_group: str | None = None,
    trainee_target: str | None = None,
    date_text: str | None = None,
    template_bytes: bytes | None = None,
) -> BytesIO:
    """生成现场问答/实操记录表（marker-based）。

    trainee_target：培训对象全文，提供时原样写入（厂级一级培训：发起部门、勾选部门全体员工，
    及其余部门带出的角色），不再按「部门 + 群体词」拼。

    date_text（2026-12-23）：培训时间全文（自学区间/面授钟点/双模式两段），设置时
    「实施日期」原样写入、与通知/签到表同一份文本；缺省只写培训日期（旧口径）。

    auto_fill_scores：没传 scores 时按名单+题目自动随机生成得分情况（口径同考核矩阵
    「随机生成成绩」，见 qa_auto_scores）。本函数不落库——各导出链路首次生成后由调用方
    定稿存住，重导时传 scores 渲染同一份。
    只在有题目时生效——没题目考题区本来就是空白行手写，得分跟着留空。
    """
    raw = template_bytes or find_hr_template_bytes("qa_record")
    doc = Document(BytesIO(raw))
    # 考题行与受训人行各在自己所在的表里定位，不假设都在第一张表里：默认模板是
    # 「考题表 + 得分表」两张表，受训人行在第二张表
    q_row = _find_marker_row(doc, QUESTION_ANCHOR)

    date_str = (date_text or "").strip() or format_doc_date(training_date)
    questions = questions or []
    trainee_names = trainee_names or []
    # 培训对象与同套材料同口径：调用方给了全文就原样写；否则「x部门 + 群体词」（缺省群体词=全体成员）
    trainee_text = (trainee_target or "").strip()
    if not trainee_text:
        group = (trainee_group or "").strip() or "全体成员"
        trainee_text = f"「{training_department}」{group}" if training_department else ""

    # ── 头部标记 ──
    replace_markers(doc, {
        "{培训内容}": _dash(training_content),
        "{实施日期}": _dash(date_str),
        "{培训方式}": _dash(training_method),
        "{培训对象}": _dash(trainee_text),
        # 培训目的：登记表/厂级一级输入的值（12-25 口径：问答实操表/评估表保留，通知/签到表不写）
        "{培训目的}": training_purpose or "",
    })

    # ── 考题区域 ──
    if q_row is not None:
        table, q_tpl_idx = q_row
        q_tpl_tr = table.rows[q_tpl_idx]._tr
        if questions:
            entries = [
                {**q, "seq": qi}
                for qi, q in enumerate(questions, start=1)
            ]
            # 先克隆出其余数据行（保持干净模板行），再逐行填充
            after_tr = q_tpl_tr
            for _ in entries[1:]:
                _clone_row_after(table, q_tpl_tr, after_tr)
                after_tr = after_tr.getnext()
            for qi, entry in enumerate(entries):
                replace_markers_in_row(table.rows[q_tpl_idx + qi], _row_fill_mapping(entry))
            # 删除模板自带的空白行（紧随数据块之后的那一行）
            _remove_row_if_blank(table, q_tpl_idx + len(entries))
        else:
            # 没有题目：清空模板行并补足空白行供打印后手写
            for cell in table.rows[q_tpl_idx].cells:
                set_cell_text(cell, "")
            after_tr = q_tpl_tr
            for _ in range(_BLANK_QUESTION_ROWS - 1):
                _clone_row_after(table, q_tpl_tr, after_tr)
                after_tr = after_tr.getnext()
            # 删除模板自带的空行（现在位于空白块之后）
            _remove_row_if_blank(table, q_tpl_idx + _BLANK_QUESTION_ROWS)
        # 模板行本身保留（有题时它是第一道题，无题时是第一个空白行）

    # ── 受训人员区域 ──（考题区克隆/删行之后再定位：单表模板里受训人行的行号会跟着变）
    t_row = _find_marker_row(doc, TRAINEE_ANCHOR)
    if t_row is not None:
        table, t_tpl_idx = t_row
        t_tpl_tr = table.rows[t_tpl_idx]._tr
        if scores:
            entries = [dict(s) for s in scores]
        elif auto_fill_scores and questions:
            # 没传 scores：导出即随机生成「得分情况」（12-10 用户拍板）。本函数不落库，
            # 定稿由调用方存取（见 qa_auto_scores）
            from app.modules.hr.service.qa_auto_scores import build_auto_score_rows

            entries = build_auto_score_rows(questions, trainee_names, training_date)
        else:
            entries = [{"name": n} for n in trainee_names]
        if entries:
            after_tr = t_tpl_tr
            for _ in entries[1:]:
                _clone_row_after(table, t_tpl_tr, after_tr)
                after_tr = after_tr.getnext()
            for ei, entry in enumerate(entries):
                replace_markers_in_row(table.rows[t_tpl_idx + ei], _trainee_fill_mapping(entry))
            _keep_last_trainee_with_signature(table, t_tpl_idx + len(entries) - 1)
        else:
            # 无数据：清空模板行保留空白行（与历史行为一致）
            for cell in table.rows[t_tpl_idx].cells:
                set_cell_text(cell, "")

    clear_unused_markers(doc)

    buf = BytesIO()
    doc.save(buf)
    buf.seek(0)
    return buf
