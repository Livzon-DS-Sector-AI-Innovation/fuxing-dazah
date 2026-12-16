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

选题弹窗的「上传题目」（parse_question_file，只解析不入库）在以上两种之外还认：
带「题目/答案」表头的表、一行题一行答的编号段落、Excel 题目表、txt。
这些宽松板式只用于解析预览（解析完可以改），不放进题库导入，免得误把别的表当题目入库。
"""

import re
from collections.abc import Sequence
from io import BytesIO
from pathlib import Path
from typing import Any

from docx import Document
from docx.document import Document as DocumentObject
from docx.table import Table

# 段落式题库的结构行
_QUESTION_RE = re.compile(r"^\s*(\d+)\s*[．.]\s*问\s*[:：]\s*(.*?)\s*$")
_EXAM_POINT_RE = re.compile(r"^\s*考点\s*[:：]\s*(.*?)\s*$")
_ANSWER_HEADER_RE = re.compile(r"^\s*答\s*(?:[（(]要点[)）])?\s*[:：]\s*$")
_PART_HEADER_RE = re.compile(r"^\s*第[一二三四五六七八九十百0-9]+\s*部分[　\s]*[:：]?\s*(.*?)\s*$")
_PART_COUNT_SUFFIX_RE = re.compile(r"[（(]\s*\d+\s*题\s*[)）]\s*$")
_APPENDIX_RE = re.compile(r"^\s*附\s*[:：]")
_BULLET_RE = re.compile(r"^\s*[·•▪◦●＊*\-—]\s*(.*?)\s*$")


def extract_subject(doc: DocumentObject) -> str:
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


def _is_qa_header(row_cells: Sequence[Any]) -> bool:
    """判断是否为问答记录表的表头行（含 文件编号+考题+答案）。"""
    texts = [c.text.strip() for c in row_cells]
    joined = " ".join(texts)
    has_file = "文件编号" in joined or "Document No" in joined
    has_question = "考题" in joined or "Question" in joined
    has_answer = "答案" in joined or "Answer" in joined
    return has_file and (has_question or has_answer)


def _is_data_terminator(row_cells: Sequence[Any]) -> bool:
    """判断是否为题目数据区的结束行（出现"姓名"或空白行）。"""
    texts = [c.text.strip() for c in row_cells]
    joined = " ".join(texts)
    return "姓名" in joined or ("Name" in joined and "考核" in joined) or all(t == "" for t in texts)


def extract_questions(doc: DocumentObject) -> list[dict[str, Any]]:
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


def extract_paragraph_questions(doc: DocumentObject) -> list[dict[str, Any]]:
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


# ─── 宽松板式（只给选题弹窗的「上传题目」解析预览用，不进题库导入） ───


# 带表头的题目表：各列的表头关键词（中英文都认）
_QUESTION_HEADERS = ("题目", "考题", "问题", "试题", "question")
_ANSWER_HEADERS = ("参考答案", "标准答案", "正确答案", "答案", "answer")
_SCORE_HEADERS = ("分值", "分数", "得分", "score")
_TYPE_HEADERS = ("题型", "类型", "type")
_FILE_NO_HEADERS = ("文件编号", "文件号", "sop编号", "document no", "file no")
# 编号的题：「1. 题干」「2、题干」「（3）题干」；编号后面必须跟分隔符，免得把「2026年…」当成题
_NUMBERED_RE = re.compile(r"^\s*(?:\d{1,3}\s*[.．、:：]|[（(]\d{1,3}[)）])\s*(\S.*?)\s*$")
# 答案行：「答：…」「参考答案：…」「答案 …」
_ANSWER_RE = re.compile(r"^\s*(?:参考答案|标准答案|正确答案|答案|答)\s*[:：]?\s*(.*?)\s*$")
_NUMERIC_RE = re.compile(r"^\d+(?:\.\d+)?$")


def _header_matches(text: str, keywords: tuple[str, ...]) -> bool:
    """表头格含任一关键词（表头常是中英双语换行写，压成一行再比，不分大小写）。"""
    flat = re.sub(r"\s+", " ", text).lower()
    return any(keyword in flat for keyword in keywords)


def _find_columns(cells: list[str]) -> dict[str, int] | None:
    """表头行 → {列名: 列号}；没有题目列或答案列返回 None。"""
    columns: dict[str, int] = {}
    for name, keywords in (
        ("question", _QUESTION_HEADERS), ("answer", _ANSWER_HEADERS),
        ("score", _SCORE_HEADERS), ("type", _TYPE_HEADERS), ("file_no", _FILE_NO_HEADERS),
    ):
        for index, cell in enumerate(cells):
            if index not in columns.values() and _header_matches(cell, keywords):
                columns[name] = index
                break
    if "question" not in columns or "answer" not in columns:
        return None
    return columns


def _to_score(value: str) -> int:
    return int(float(value)) if _NUMERIC_RE.match(value) and float(value) > 0 else 10


def _table_questions(rows: list[list[str]], *, allow_positional: bool = False) -> list[dict[str, Any]]:
    """表格行 → 题目：有「题目/答案」表头按表头取列；没有表头时（可选）按前两列是题目、答案。

    allow_positional 只给 Excel 用：题目表常不写表头。行首是纯数字的序号列会被跳过。
    """
    header_index = next((i for i, cells in enumerate(rows) if _find_columns(cells)), None)
    if header_index is not None:
        columns = _find_columns(rows[header_index]) or {}
        results = []
        for cells in rows[header_index + 1:]:
            if len(cells) <= max(columns["question"], columns["answer"]):
                continue
            question, answer = cells[columns["question"]], cells[columns["answer"]]
            if not question:
                continue
            score_cell = cells[columns["score"]] if "score" in columns and len(cells) > columns["score"] else ""
            item: dict[str, Any] = {
                "file_no": (cells[columns["file_no"]] if "file_no" in columns else "") or None,
                "question": question,
                "answer": answer,
                "score": _to_score(score_cell),
                "subject": None,
            }
            if "type" in columns and len(cells) > columns["type"]:
                item["type"] = cells[columns["type"]]
            results.append(item)
        return results
    if not allow_positional:
        return []
    results = []
    for cells in rows:
        values = [c for c in cells if c]
        if len(values) >= 3 and _NUMERIC_RE.match(values[0]):
            values = values[1:]  # 序号列
        if len(values) < 2 or _header_matches(values[0], _QUESTION_HEADERS + _ANSWER_HEADERS):
            continue
        results.append({
            "file_no": None, "question": values[0], "answer": values[1],
            "score": _to_score(values[2]) if len(values) > 2 else 10, "subject": None,
        })
    return results


def _table_rows_text(table: Table) -> list[list[str]]:
    """表格每行的单元格文本（合并单元格去重）。"""
    rows: list[list[str]] = []
    for row in table.rows:
        seen: set[Any] = set()
        cells: list[str] = []
        for cell in row.cells:
            if cell._tc in seen:
                continue
            seen.add(cell._tc)
            cells.append(cell.text.strip())
        rows.append(cells)
    return rows


def extract_header_table_questions(doc: DocumentObject) -> list[dict[str, Any]]:
    """带「题目/答案」表头的表（Word 里最常见的题目表写法）。"""
    for table in doc.tables:
        questions = _table_questions(_table_rows_text(table))
        if questions:
            return questions
    return []


def _numbered_line_questions(lines: list[str]) -> list[dict[str, Any]]:
    """一行题一行答的编号段落：「1. 题干」起一道题，下面的「答：…」是它的答案。

    编号行后头跟着答案行、或者题干本身以问号结尾才算题——「1. 本题库共 2 题」这类
    使用说明不会被当成题目。
    """
    blocks: list[tuple[str, list[str]]] = []
    for raw in lines:
        text = raw.strip()
        if not text:
            continue
        match = _NUMBERED_RE.match(text)
        if match:
            blocks.append((re.sub(r"^问\s*[:：]\s*", "", match.group(1)), []))
        elif blocks:
            blocks[-1][1].append(text)
    questions: list[dict[str, Any]] = []
    for stem, tail in blocks:
        answer_lines: list[str] = []
        in_answer = False
        for line in tail:
            if _PART_HEADER_RE.match(line) or _APPENDIX_RE.match(line):
                break  # 下一部分的标题、附录：不属于这道题
            answer_match = _ANSWER_RE.match(line)
            if answer_match:
                in_answer = True
                if answer_match.group(1):
                    answer_lines.append(answer_match.group(1))
            elif in_answer:
                answer_lines.append(line)  # 答案的续行
        if not answer_lines and not stem.endswith(("？", "?")):
            continue
        questions.append({
            "file_no": None, "question": stem,
            "answer": "\n".join(answer_lines), "score": 10, "subject": None,
        })
    return questions


def extract_numbered_questions(doc: DocumentObject) -> list[dict[str, Any]]:
    """段落里一行题一行答的写法（没按「问：/答（要点）：」题库格式写的文档）。"""
    return _numbered_line_questions([p.text for p in doc.paragraphs])


def parse_qbank_xlsx(file_bytes: bytes, filename: str = "") -> tuple[str, list[dict[str, Any]]]:
    """Excel 题目表：有「题目/答案」表头按表头取列，没有表头按前两列是题目、答案。"""
    from openpyxl import load_workbook

    workbook = load_workbook(BytesIO(file_bytes), read_only=True, data_only=True)
    try:
        for sheet in workbook.worksheets:
            rows = [
                [("" if value is None else str(value)).strip() for value in row]
                for row in sheet.iter_rows(values_only=True)
            ]
            questions = _table_questions(rows, allow_positional=True)
            if questions:
                return (sheet.title or Path(filename).stem).strip(), questions
    finally:
        workbook.close()
    return Path(filename).stem, []


def parse_qbank_txt(file_bytes: bytes, filename: str = "") -> tuple[str, list[dict[str, Any]]]:
    """txt：一行题一行答（UTF-8 或 GBK 编码都认）。"""
    try:
        text = file_bytes.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = file_bytes.decode("gb18030", errors="ignore")
    return Path(filename).stem, _numbered_line_questions(text.splitlines())


def parse_question_file(file_bytes: bytes, filename: str = "") -> tuple[str, list[dict[str, Any]]]:
    """解析上传的题目文件（只解析、不入库），按扩展名分流；返回 (主题, 题目列表)。

    Word 先按题库导入的两种板式认，认不出再按宽松板式（题目/答案表头的表、编号段落）。
    """
    suffix = Path(filename).suffix.lower()
    if suffix == ".docx":
        subject, questions = parse_qbank_docx(file_bytes, filename)
        if questions:
            return subject, questions
        doc = Document(BytesIO(file_bytes))
        questions = extract_header_table_questions(doc) or extract_numbered_questions(doc)
        subject = subject or Path(filename).stem
        for q in questions:
            q["subject"] = subject
        return subject, questions
    if suffix == ".xlsx":
        return parse_qbank_xlsx(file_bytes, filename)
    if suffix == ".txt":
        return parse_qbank_txt(file_bytes, filename)
    raise ValueError("仅支持 .docx / .xlsx / .txt 格式")
