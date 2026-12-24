"""培训时间文本组装（2026-12-23 培训时间规则）— 厂级与 SOP 的材料生成共用。

三类口径（用户 12-23 拍板，SOP 培训 + 厂级培训）：
- 自学：通知/评估等材料只出一份，培训时间写「区间」——各场次日期的最早～最晚
  （2026.01.01～2026.01.03），每份签到表时间一致；自学不记钟点，课时写「—」；
- 面授：可选具体钟点（2026.01.01 16:00—18:00），结束时间按明细课时自动算、可手动微调；
- 双模式（面授+自学，厂级独有）：面授时段之外另选自学时间，两段都写进材料
  （「面授：…；自学：…」）；自学时间不触发任何场次功能。

通知/签到表生成器有自己的结构化字段渲染（time_slots 的 date_end、self_study_date_end），
本模块给评估表/问答实操记录表的「实施日期」提供同一份预拼文本（date_text），保证
「自学区间/双模式时段」写进各个材料；也承载钟点与自学日期的入参校验。
"""
from __future__ import annotations

import re
from datetime import date
from typing import Any

from app.modules.hr.docx_dates import format_doc_date

# 面授钟点入参：HH:mm（24 小时制）
_TIME_OF_DAY_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")


class TrainingTimeValueError(ValueError):
    """培训时间入参不合法（调用方转 422 报给前端）。"""


def clean_time_of_day(value: Any, field: str) -> str | None:
    """面授钟点入参规整：只认 HH:mm 文本。

    空串/None 返回 None（=没选钟点，材料回落只写日期）；不合法抛 TrainingTimeValueError。
    """
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    text = str(value).strip()
    if not _TIME_OF_DAY_RE.match(text):
        raise TrainingTimeValueError(f"{field}应为 HH:mm 格式（24 小时制），收到「{text}」")
    return text


def validate_time_pair(start: str | None, end: str | None, field_prefix: str = "面授") -> None:
    """起止钟点成对校验：都填时结束不得早于开始（跨天培训不支持，钟点只到当天内）。"""
    if not start or not end:
        return
    if end < start:  # HH:mm 字典序即时间序
        raise TrainingTimeValueError(f"{field_prefix}结束时间（{end}）不得早于开始时间（{start}）")


def normalize_self_study_dates(value: Any) -> list[date] | None:
    """双模式自学时间入参/入库 JSON → 升序去重的日期列表。

    接受 [ISO 日期文本]（1~2 个：单日或起止）；None/空列表返回 None；不合法抛
    TrainingTimeValueError。返回按升序去重，超过两个时只留最早与最晚（区间语义）。
    """
    if value is None:
        return None
    if not isinstance(value, (list, tuple)):
        raise TrainingTimeValueError("自学时间应为日期列表")
    dates: list[date] = []
    for raw in value:
        if raw is None or (isinstance(raw, str) and not raw.strip()):
            continue
        try:
            dates.append(date.fromisoformat(str(raw)[:10]))
        except ValueError as e:
            raise TrainingTimeValueError(f"自学时间「{raw}」不是有效日期") from e
    if not dates:
        return None
    dates = sorted(set(dates))
    if len(dates) > 2:
        dates = [dates[0], dates[-1]]
    return dates


def self_study_range_text(dates: list[date]) -> str:
    """自学时间区间文本：单日只写单日；多日写「最早～最晚」（2026.01.01～2026.01.03）。

    与用户口径一致：自学不记钟点，区间只到日期粒度。
    """
    unique = sorted(set(dates))
    if not unique:
        return ""
    if len(unique) == 1:
        return format_doc_date(unique[0])
    return f"{format_doc_date(unique[0])}～{format_doc_date(unique[-1])}"


def face_time_text(training_date: date, start: str | None, end: str | None) -> str:
    """面授场次的培训时间文本：选了钟点写「日期 起—止」（2026.01.01 16:00—18:00），
    没选只写日期（与通知/签到表 time_slots 的写法一致）。"""
    if not training_date:
        return ""
    if not start:
        return format_doc_date(training_date)
    return f"{format_doc_date(training_date)} {start}—{end}" if end else f"{format_doc_date(training_date)} {start}"


def dual_mode_text(
    face_date: date | None, start: str | None, end: str | None,
    self_dates: list[date] | None,
) -> str:
    """双模式（面授+自学）的培训时间全文：「面授：日期 起—止；自学：区间」。

    自学时间没选时只写面授段（跟一级材料现有兜底一致）；面授段与自学段写法
    与通知生成器的「面授：…；自学：…」逐字一致。
    """
    parts: list[str] = []
    if face_date:
        face = format_doc_date(face_date)
        if start and end:
            face = f"{face} {start}—{end}"
        elif start:
            face = f"{face} {start}"
        parts.append(f"面授：{face}")
    if self_dates:
        parts.append(f"自学：{self_study_range_text(self_dates)}")
    return "；".join(parts)
