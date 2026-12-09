"""培训导出文档的日期写法 — 培训材料里数据格的日期统一写成 2026.12.08。

通知 / 签到表 / 评估表 / 问答记录表 / 入职培训记录 / 上岗证 / 岗前培训计划 /
个人培训登记表 / 花名册：凡是系统往数据格里填的日期（培训日期、考核日期、入职日期、
毕业时间、培训起止日期、计划完成期限）一律点分写法，不再出现 2026-12-08。

例外：培训通知落款的签发日期仍写「2026年12月08日」——纸质表单的落款行本身就是
「年/Y　月/M　日/D」的固定结构，不属于数据格（见 notification_document_generator）。

接口与时段列表传进来的仍是 ISO 文本（2026-12-08），只在写进文档的这一步转写法。
"""

from datetime import date, datetime

DOC_DATE_FORMAT = "%Y.%m.%d"


def format_doc_date(value: date | datetime | str | None) -> str:
    """日期 → 「2026.12.08」；没有日期（None / 空串）返回空串。

    接受 date / datetime，也接受调用方传来的 ISO 文本（2026-12-08、带时间的 2026-12-08 08:00）；
    认不出的文本原样返回——可能是人工填的说明，不吞掉。
    """
    if value is None:
        return ""
    if isinstance(value, date):  # datetime 是 date 的子类，一并覆盖
        return value.strftime(DOC_DATE_FORMAT)
    text = str(value).strip()
    if not text:
        return ""
    try:
        return date.fromisoformat(text[:10]).strftime(DOC_DATE_FORMAT)
    except ValueError:
        return text
