"""考核题目的统一形态：考核矩阵选题、题库、厂级一级材料之间流转的题目都规整成这一种。

一道题 = {type, question, options, answer, score, source, file_no}：
- type：qa（问答/简答，问答实操记录表用的就是这种）、choice（单选）、true_false（判断）、
  multi_choice（多选）、fill_blank（填空）；
- 题库的题没有题型列——选择题入库时把选项并进了题干（每行一个「A. 选项」），答案只存选项字母。
  这里按这些特征把题型认回来，试卷才能按题型分区。
"""
from __future__ import annotations

import re
from typing import Any

QUESTION_TYPES = ("qa", "choice", "true_false", "multi_choice", "fill_blank")
# 各处对题型的叫法（AI 出题返回「问答」，旧试卷存的是英文键名）
_TYPE_ALIASES = {
    "问答": "qa", "简答": "qa", "简答题": "qa", "问答题": "qa", "short_answer": "qa",
    "单选": "choice", "单选题": "choice",
    "判断": "true_false", "判断题": "true_false",
    "多选": "multi_choice", "多选题": "multi_choice",
    "填空": "fill_blank", "填空题": "fill_blank",
}
# 并进题干的选项行：「A. 选项内容」（字母后跟点/顿号/冒号）
_OPTION_LINE = re.compile(r"^\s*([A-H])\s*[.．、:：]\s*(\S.*)$")
_ANSWER_SPLIT = re.compile(r"[,，、;；\s]+")


def _answer_letters(answer: str) -> list[str]:
    """选择题答案拆成选项字母（「A,B」「A、B」都认），不是纯字母组合时返回空。"""
    parts = [p.strip().upper() for p in _ANSWER_SPLIT.split((answer or "").strip()) if p.strip()]
    if not parts or any(not re.fullmatch(r"[A-H]", p) for p in parts):
        return []
    return parts


def infer_question_type(question: str, answer: str) -> str:
    """按题干和答案的特征认题型（题库的题、没带题型的旧数据用）。"""
    lines = [line for line in question.splitlines() if line.strip()]
    option_labels = [m.group(1) for line in lines[1:] if (m := _OPTION_LINE.match(line))]
    letters = _answer_letters(answer)
    if option_labels and letters and all(letter in option_labels for letter in letters):
        return "multi_choice" if len(letters) > 1 else "choice"
    if (answer or "").strip() in ("正确", "错误"):
        return "true_false"
    if "____" in question:
        return "fill_blank"
    return "qa"


def _clean_options(value: Any) -> list[dict[str, str]]:
    """选项规整：[{label, text}]，没给字母的按 A、B、C 顺排。"""
    options: list[dict[str, str]] = []
    for item in value if isinstance(value, list) else []:
        if not isinstance(item, dict):
            continue
        text = str(item.get("text") or "").strip()
        if not text:
            continue
        label = str(item.get("label") or "").strip().upper() or chr(65 + len(options))
        options.append({"label": label, "text": text})
    return options


def score_number(value: Any) -> int | float:
    """分值的数值形态：整数返回 int、x.5 返回 float（打印/求和/指纹共用）；0 与非法值返回 0。"""
    try:
        score = float(value or 0)
    except (TypeError, ValueError):
        return 0
    if score <= 0:
        return 0
    rounded = round(score, 1)
    return int(rounded) if rounded.is_integer() else rounded


def format_score(value: Any) -> str:
    """分值打印文本：整数不带小数点（12）、x.5 保留（12.5）、0/空返回空串。"""
    numeric = score_number(value)
    return str(numeric) if numeric > 0 else ""


def _clean_score(value: Any) -> int | float:
    """分值只在选题时赋：没赋过的题按 0 兜底，由生成闸门（ensure_scores_assigned）拦下。

    满分固定 100、按题数自动平均（12-24）：分值只允许整数或 x.5，存的时候保留一位小数
    （如 12.5）；其余小数仍按旧口径取整（题库导入等存量来源不受影响）。
    """
    if isinstance(value, bool) or value is None:
        return 0
    try:
        raw = float(value)
    except (TypeError, ValueError):
        return 0
    if raw <= 0:
        return 0
    if (round(raw, 1) * 2).is_integer():
        return score_number(raw)
    return int(raw)


def _split_stem_options(question: str, options: list[dict[str, str]]) -> tuple[str, list[dict[str, str]]]:
    """没带选项、选项并题干里的（题库的存法：题干后面每行一个「A. 选项」），把选项拆出来。

    拆出来试卷才能把选项单独排版，参考答案才能连选项内容一起写。要求：从某一行起是 A，往下依次 B、C…
    一直到题干末尾，至少两个选项；中间夹了别的行就当不是选项，题干原样留着。
    """
    if options:
        return question, options
    lines = question.splitlines()
    start = next(
        (
            index for index, line in enumerate(lines[1:], start=1)
            if (match := _OPTION_LINE.match(line)) and match.group(1) == "A"
        ),
        None,
    )
    if start is None:
        return question, []
    found: list[dict[str, str]] = []
    for offset, line in enumerate(lines[start:]):
        match = _OPTION_LINE.match(line)
        if not match or match.group(1) != chr(65 + offset):
            return question, []
        found.append({"label": match.group(1), "text": match.group(2).strip()})
    stem = "\n".join(lines[:start]).strip()
    if not stem or len(found) < 2:
        return question, []
    return stem, found


def normalize_question(item: dict[str, Any], default_source: str = "手工录入") -> dict[str, Any] | None:
    """一道题规整成统一形态；题干为空的丢弃（返回 None）。"""
    question = str(item.get("question") or item.get("content") or "").strip()
    if not question:
        return None
    given_options = _clean_options(item.get("options"))
    answer = str(item.get("answer") or "").strip()
    qtype = str(item.get("type") or "").strip()
    qtype = qtype if qtype in QUESTION_TYPES else _TYPE_ALIASES.get(qtype, "")
    if not qtype:
        # 带选项的是选择题（按答案几个字母分单选/多选）；其余按题干特征认
        if given_options:
            qtype = "multi_choice" if len(_answer_letters(answer)) > 1 else "choice"
        else:
            qtype = infer_question_type(question, answer)
    file_no = str(item.get("file_no") or "").strip()
    # 题型按原来的题干认完了，再把并在一起的选项拆出来
    question, options = _split_stem_options(question, given_options)
    return {
        "type": qtype,
        "question": question,
        "options": options,
        "answer": answer,
        "score": _clean_score(item.get("score")),
        "source": str(item.get("source") or default_source).strip(),
        "file_no": file_no or None,
    }


def normalize_questions(
    items: list[dict[str, Any]] | None, default_source: str = "手工录入"
) -> list[dict[str, Any]]:
    """一批题规整成统一形态（题干为空的行丢弃）。"""
    result: list[dict[str, Any]] = []
    for item in items or []:
        if isinstance(item, dict):
            question = normalize_question(item, default_source)
            if question:
                result.append(question)
    return result


def question_text(question: dict[str, Any]) -> str:
    """题干的展示文本：选择题把选项逐行接在题干后面（题库存的就是这个写法）。"""
    text = str(question.get("question") or "").strip()
    options = question.get("options") or []
    if options:
        text = "\n".join(
            [text, *(f"{o.get('label', '')}. {o.get('text', '')}" for o in options)]
        )
    return text


def total_score(questions: list[dict[str, Any]]) -> int | float:
    """一套题的满分（各题分值之和，整数保持整数、x.5 保持一位小数）。"""
    total = round(sum(float(q.get("score") or 0) for q in questions), 1)
    return int(total) if total.is_integer() else total


def to_record_rows(questions: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    """转成问答实操记录表 / 考核矩阵用的行：选项并进题干，只留 {file_no, question, answer, score}。"""
    return [
        {
            "file_no": q.get("file_no") or "",
            "question": question_text(q),
            "answer": str(q.get("answer") or ""),
            "score": score_number(q.get("score")),
        }
        for q in questions or []
    ]


def unscored_questions(questions: list[dict[str, Any]] | None) -> list[str]:
    """选题赋分后的闸门：返回没有正分值的题面（没赋分的题不再默认 10 分，生成时拦下）。"""
    out: list[str] = []
    for q in questions or []:
        score = q.get("score") if isinstance(q, dict) else None
        try:
            numeric = float(score or 0)
        except (TypeError, ValueError):
            numeric = 0
        if numeric <= 0:
            text = str((q or {}).get("question") or "").strip()
            out.append(text[:40] + ("…" if len(text) > 40 else ""))
    return out
