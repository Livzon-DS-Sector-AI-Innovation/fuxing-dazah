"""从 .docx 提取问答题目，供一键导入共享题库。

自动识别两种板式：

1. 培训记录表（表格式）：含「培训内容」信息表与 文件编号/考题/答案 问答记录表；
2. 现场口头问答题库（段落式）：

   第X部分　主题（N 题）
   1．问：题干
   考点：……
   答（要点）：
   · 要点一
   · 要点二

段落式中「第X部分」作为题目主题（subject），「考点」并入答案首行（【考点】…），
要点逐条拼接；「附：」开头的附录段落与表格不参与解析。
"""

import re
from pathlib import Path
from typing import Any

from docx import Document

# 段落式题库的结构行
_QUESTION_RE = re.compile(r"^\s*(\d+)\s*[．.]\s*问\s*[:：]\s*(.*?)\s*$")
_EXAM_POINT_RE = re.compile(r"^\s*考点\s*[:：]\s*(.*?)\s*$")
_ANSWER_HEADER_RE = re.compile(r"^\s*答\s*(?:[（(]要点[)）])?\s*[:：]\s*$")
_PART_HEADER_RE = re.compile(r"^\s*第[一二三四五六七八九十百0-9]+\s*部分[　\s]*[:：]?\s*(.*?)\s*$")
_PART_COUNT_SUFFIX_RE = re.compile(r"[（(]\s*\d+\s*题\s*[)）]\s*$")
_APPENDIX_RE = re.compile(r"^\s*附\s*[:：]")
_BULLET_RE = re.compile(r"^\s*[·•▪◦●＊*\-—]\s*(.*?)\s*$")


def extract_subject(doc: Document) -> str:
    """从第一个含"培训内容"字样的表格中提取主题。"""
    for table in doc.tables:
        for row in table.rows:
            texts = [c.text.strip() for c in row.cells]
            line = " ".join(texts)
            if "培训内容" in line:
                # 取后面非空的单元格内容作为主题
                for t in texts[1:]:
                    if t:
                        return re.sub(r"^Training\s*content", "", t).strip()
    return ""


def _is_qa_header(row_cells: list[Any]) -> bool:
    """判断是否为问答记录表的表头行（含 文件编号+考题+答案）。"""
    texts = [c.text.strip() for c in row_cells]
    joined = " ".join(texts)
    has_file = "文件编号" in joined or "Document No" in joined
    has_question = "考题" in joined or "Question" in joined
    has_answer = "答案" in joined or "Answer" in joined
    return has_file and (has_question or has_answer)


def _is_data_terminator(row_cells: list[Any]) -> bool:
    """判断是否为题目数据区的结束行（出现"姓名"或空白行）。"""
    texts = [c.text.strip() for c in row_cells]
    joined = " ".join(texts)
    return "姓名" in joined or ("Name" in joined and "考核" in joined) or all(t == "" for t in texts)


def extract_questions(doc: Document) -> list[dict[str, Any]]:
    """从 docx 的所有表格中提取问答题目（表格式培训记录板式）。"""
    results: list[dict[str, Any]] = []

    for table in doc.tables:
        rows = list(table.rows)
        for ri, row in enumerate(rows):
            if not _is_qa_header(row.cells):
                continue
            # 找到表头后的数据行
            for data_row in rows[ri + 1:]:
                if _is_data_terminator(data_row.cells):
                    break
                texts = [c.text.strip() for c in data_row.cells]
                # 去重合并单元格导致的重复
                seen, cells = set(), []
                for t in texts:
                    if t not in seen:
                        seen.add(t)
                        cells.append(t)
                # 格式：序号, 文件编号, (空合并列), (空), 考题, (空), (空), 答案, 分数
                # 过滤掉序号（纯数字）和仅含空格/符号的残留
                meaningful = [t for t in cells if t and not t.isspace() and not re.fullmatch(r"\d+", t)]
                if len(meaningful) < 3:
                    continue
                # 如果 meaningful 的第 0 个是文件编号，取 file_no=meaningful[0]
                # 否则取 question, answer, score 尽量匹配
                file_no = meaningful[0] if len(meaningful) > 0 else ""
                question = meaningful[1] if len(meaningful) > 1 else ""
                answer = meaningful[2] if len(meaningful) > 2 else ""
                score_str = meaningful[3] if len(meaningful) > 3 else ""
                try:
                    score = int(score_str)
                except (ValueError, TypeError):
                    score = 10
                if question:
                    results.append({
                        "file_no": file_no,
                        "question": question,
                        "answer": answer,
                        "score": score,
                    })
            # 一张表只取一块问答区
            break

    return results


def extract_paragraph_questions(doc: Document) -> list[dict[str, Any]]:
    """从段落式问答题库中提取题目（含 考点 与逐条答案要点）。"""
    questions: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    part_title = ""
    in_answer = False
    in_appendix = False

    for para in doc.paragraphs:
        text = para.text.strip()
        if not text:
            continue
        if _APPENDIX_RE.match(text):
            in_appendix = True
            current = None
            in_answer = False
            continue
        if in_appendix:
            continue

        m = _PART_HEADER_RE.match(text)
        if m:
            part_title = _PART_COUNT_SUFFIX_RE.sub("", m.group(1)).strip()
            continue

        m = _QUESTION_RE.match(text)
        if m:
            current = {
                "file_no": None,
                "question": m.group(2).strip(),
                "exam_point": "",
                "answer_lines": [],
                "score": 10,
                "subject": part_title or None,
            }
            questions.append(current)
            in_answer = False
            continue

        if current is None:
            # 题前的标题、使用说明等内容
            continue

        m = _EXAM_POINT_RE.match(text)
        if m:
            current["exam_point"] = m.group(1).strip()
            in_answer = False
            continue

        if _ANSWER_HEADER_RE.match(text):
            in_answer = True
            continue

        if in_answer:
            bm = _BULLET_RE.match(text)
            current["answer_lines"].append((bm.group(1) if bm else text).strip())

    results: list[dict[str, Any]] = []
    for q in questions:
        parts: list[str] = []
        if q["exam_point"]:
            parts.append(f"【考点】{q['exam_point']}")
        parts.extend(q["answer_lines"])
        results.append({
            "file_no": None,
            "question": q["question"],
            "answer": "\n".join(parts) or None,
            "score": q["score"],
            "subject": q["subject"],
        })
    return results


def parse_qbank_docx(file_bytes: bytes, filename: str = "") -> tuple[str, list[dict[str, Any]]]:
    """解析题库/培训记录 docx，返回 (主题, 题目列表)。表格式与段落式自动识别。"""
    from io import BytesIO

    doc = Document(BytesIO(file_bytes))
    subject = extract_subject(doc)
    questions = extract_questions(doc)
    if not questions:
        questions = extract_paragraph_questions(doc)
    if not subject:
        # 段落式题库没有「培训内容」表：取文档首个非空段落作为主题
        for para in doc.paragraphs:
            if para.text.strip():
                subject = para.text.strip()
                break
    subject = subject or Path(filename).stem
    for q in questions:
        if not q.get("subject"):
            q["subject"] = subject
    return subject, questions
