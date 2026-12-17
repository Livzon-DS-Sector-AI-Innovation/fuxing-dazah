"""易制毒 agent 工具：export_precursor_balance_sheet（生成某月月度平衡表并发给用户）。

口径与 Web 仓储平台「生成 → 导出平衡表」完全一致：实时读飞书多维表，用 precursor
模块同一套排版出 Excel，再以文件消息发回当前会话。失败返回 ``{"error": ...}``
不中断 Runner 循环（同 hardware.py）。
"""

from __future__ import annotations

import logging
import re
from calendar import monthrange
from collections.abc import Callable
from datetime import date
from typing import Any

logger = logging.getLogger(__name__)

EXPORT_PRECURSOR_BALANCE_SHEET_SCHEMA: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "export_precursor_balance_sheet",
            "description": (
                "生成指定月份的易制毒月度平衡表（与 Web 仓储平台导出的是同一份 "
                "Excel），并以文件消息发到当前会话。用户说「生成X月的易制毒平衡表/"
                "报表」「易制毒月报发我」时调用。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "month": {
                        "type": "string",
                        "description": "月份，如 2026-11；也接受「本月」「上月」",
                    }
                },
                "required": ["month"],
            },
        },
    }
]

# 「本月 / 上月」这类相对月份：相对当月的偏移量
_RELATIVE_MONTHS: dict[str, int] = {
    "本月": 0,
    "这个月": 0,
    "当月": 0,
    "上月": -1,
    "上个月": -1,
}


def parse_month(text: str, *, today: date | None = None) -> tuple[date, date] | None:
    """月份说法 → 该月起止日期（含）；认不出的返回 None（由调用方请用户换个说法）。

    认这些写法：2026-11 / 2026年11月 / 2026/11 / 202611 / 2026-11-15 / 2026年11月15日 /
    11月 / 11（年缺省为今年）/ 本月 / 上月。
    """
    text = (text or "").strip()
    today = today or date.today()
    if text in _RELATIVE_MONTHS:
        year, month = today.year, today.month + _RELATIVE_MONTHS[text]
        if month < 1:
            year, month = year - 1, 12
        elif month > 12:
            year, month = year + 1, 1
    else:
        # 把数字拆出来：[年, 月(, 日)] / [年月] / [月]
        parts = [int(part) for part in re.findall(r"\d+", text)]
        if len(parts) == 1 and len(str(parts[0])) == 6:
            year, month = divmod(parts[0], 100)
        elif len(parts) == 1:
            year, month = today.year, parts[0]
        elif len(parts) in (2, 3):
            year, month = parts[0], parts[1]
        else:
            return None
    if not 1 <= month <= 12 or not 2000 <= year <= 2100:
        return None
    return date(year, month, 1), date(year, month, monthrange(year, month)[1])


async def export_precursor_balance_sheet(
    month: str, *, _ctx: dict[str, Any] | None = None
) -> dict[str, Any]:
    """生成某月易制毒月度平衡表（平台同一份 Excel）→ 文件消息发回当前会话。"""
    ctx = _ctx or {}
    chat_id = str(ctx.get("chat_id") or "")
    if not chat_id:
        return {"error": "会话上下文缺失（chat_id），无法发送文件"}
    try:
        from app.modules.warehouse.feishu import media
        from app.modules.warehouse.precursor import service as precursor
        from app.modules.warehouse.precursor.excel_export import (
            export_filename,
            export_report_workbook,
        )

        span = parse_month(month)
        if span is None:
            return {"error": f"没听懂月份「{str(month)[:10]}」，请换成 2026-11 这样的写法"}
        start_date, end_date = span
        label = f"{start_date:%Y-%m}"
        report = await precursor.generate_report(start_date, end_date)
        if not report.balance_groups:
            return {
                "sent": False,
                "month": label,
                "note": f"飞书月度平衡表里还没有 {label} 的数据，没有可生成的表",
            }
        content = export_report_workbook(report, ("balance",))
        filename = export_filename(report, ("balance",))
        if not await media.send_file_to_chat(chat_id, content, filename):
            return {"error": f"{filename} 发送失败，请稍后重试或到 Web 端易制毒页面导出"}
        return {
            "sent": True,
            "month": label,
            "filename": filename,
            "groups": len(report.balance_groups),
            "note": "Excel 已发送到当前会话",
        }
    except Exception as exc:  # noqa: BLE001 — 工具层兜底，不中断 Runner
        logger.exception("export_precursor_balance_sheet failed")
        return {"error": f"易制毒月度平衡表生成失败：{str(exc)[:300]}"}


PRECURSOR_TOOL_FUNCS: dict[str, Callable[..., Any]] = {
    "export_precursor_balance_sheet": export_precursor_balance_sheet,
}

PRECURSOR_TOOLS_SCHEMA: list[dict[str, Any]] = [*EXPORT_PRECURSOR_BALANCE_SHEET_SCHEMA]
