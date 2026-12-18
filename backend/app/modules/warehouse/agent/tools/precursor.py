"""易制毒 agent 工具：export_precursor_balance_sheet / remind_precursor_signers。

- 用户找机器人要某月的月度平衡表：口径与 Web 仓储平台「生成 → 导出平衡表」完全一致，
  实时读飞书多维表，用 precursor 模块同一套排版出 Excel，以文件消息发回当前会话。
- 平衡表里有批次出现负数：回查入库表 / 出库表找原因（``precursor.diagnostics``），文件
  照发，另发一张「数据异常」提示卡片；原因也放进工具结果（``data_issues``）让模型转告。
- 这个月还有没签的地方：发完表追问一句「要不要通知签字人签字」。用户回「需要 / 不需要」
  由 gateway 确定性处理（见 :func:`remember_sign_reminder_offer`）：「需要」就调用
  remind_precursor_signers，机器人逐个私信签名人，卡片直达要签的那一行。

失败返回 ``{"error": ...}`` 不中断 Runner 循环（同 hardware.py）。
"""

from __future__ import annotations

import logging
import re
import time
from calendar import monthrange
from collections.abc import Callable, Sequence
from datetime import date
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from app.modules.warehouse.precursor.balance import PrecursorReport
    from app.modules.warehouse.precursor.diagnostics import BalanceIssue

logger = logging.getLogger(__name__)

# 一张提示卡片里最多列这么多批次的原因（卡片内容有长度上限）
CARD_ISSUE_LIMIT = 10

EXPORT_PRECURSOR_BALANCE_SHEET_SCHEMA: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "export_precursor_balance_sheet",
            "description": (
                "生成指定月份的易制毒月度平衡表（与 Web 仓储平台导出的是同一份 "
                "Excel），并以文件消息发到当前会话；表里有批次出现负数时会另发"
                "数据异常提示卡片说明原因。用户说「生成X月的易制毒平衡表/报表」"
                "「易制毒月报发我」时调用。"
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

REMIND_PRECURSOR_SIGNERS_SCHEMA: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "remind_precursor_signers",
            "description": (
                "通知指定月份易制毒月度平衡表的签名人去飞书表里签字：仓储机器人逐个"
                "私信，卡片直达要签的那一行。用户明确要通知 / 提醒签字人签字时调用；"
                "month 传 YYYY-MM（接着刚才发的表，就是那个月）。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "month": {
                        "type": "string",
                        "description": "月份，如 2026-11",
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

# 用户对「要不要通知签字人」的正面 / 否定回答（去掉空格和标点后比较）；别的说法交给模型
_YES_ANSWERS = frozenset(
    {"需要", "要", "是的", "是", "好的", "好", "嗯", "可以", "发吧", "通知吧", "需要通知", "要通知"}
)
_NO_ANSWERS = frozenset(
    {
        "不需要",
        "不用",
        "不要",
        "否",
        "不了",
        "不用了",
        "不需要了",
        "先不用",
        "暂时不用",
        "先不要",
    }
)
_ANSWER_NOISE = re.compile(r"[\s，。！？!?、,.~～]")

# 挂着的「要不要通知签字人」追问：(chat_id, open_id) → (月份, 追问时刻)
SIGN_REMINDER_OFFER_TTL = 1800.0
_sign_reminder_offers: dict[tuple[str, str], tuple[str, float]] = {}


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


def parse_sign_reminder_answer(text: str) -> bool | None:
    """用户对「要不要通知签字人」的回答：True = 需要，False = 不需要；别的话返回 None。"""
    answer = _ANSWER_NOISE.sub("", text or "")
    if answer in _YES_ANSWERS:
        return True
    if answer in _NO_ANSWERS:
        return False
    return None


def remember_sign_reminder_offer(chat_id: str, open_id: str, month: str) -> None:
    """发完平衡表后记一笔：这个人在这个会话里被问了「要不要通知签字人」。"""
    if chat_id and open_id:
        _sign_reminder_offers[(chat_id, open_id)] = (month, time.monotonic())


def take_sign_reminder_offer(chat_id: str, open_id: str) -> str | None:
    """取走挂着的追问（月份）；没有或已过期返回 None。

    取走即作废：追问只对这个人紧接着的下一条消息有效，之后别处冒出来的「需要」不会被
    当成回答。
    """
    offer = _sign_reminder_offers.pop((chat_id, open_id), None)
    if offer is None:
        return None
    month, offered_at = offer
    return month if time.monotonic() - offered_at <= SIGN_REMINDER_OFFER_TTL else None


def _count_unsigned(report: PrecursorReport) -> int:
    """这个月还没签字的地方有几处：有入库的批次算仓管员一处，有出库的行算使用人、领料人各一处。"""
    count = 0
    for group in report.balance_groups:
        if group.has_inbound and not group.keeper_sign.has_signature:
            count += 1
        for line in group.lines:
            if line.qty is not None:
                count += (not line.user_sign.has_signature) + (not line.picker_sign.has_signature)
    return count


# 没签的地方「人员」列没选人：机器人不知道该通知谁
_NO_PERSON_NOTE = (
    "平衡表有 {unsigned} 处还没签字，但「人员」列没有选人，机器人通知不到，"
    "请先在飞书表的「仓管员人员 / 使用人人员 / 领料人人员」列选上人"
)


def build_issue_card(month: str, issues: Sequence[BalanceIssue]) -> dict[str, Any]:
    """平衡表数据异常提示卡：哪几个批次有负数、负在哪、回查入库表 / 出库表查到的原因。"""
    from app.modules.warehouse.agent.cards import build_card

    blocks: list[str] = []
    for issue in issues[:CARD_ISSUE_LIMIT]:
        lines = [f"**{issue.title}**", "负数：" + "；".join(issue.negatives)]
        lines += [f"{index}. {cause}" for index, cause in enumerate(issue.causes, start=1)]
        blocks.append("\n".join(lines))
    hidden = len(issues) - CARD_ISSUE_LIMIT
    if hidden > 0:
        blocks.append(f"……另有 {hidden} 个批次也有负数，请到 Web 端易制毒页面查看")
    elements: list[dict[str, Any]] = [
        {
            "tag": "markdown",
            "content": (
                f"{month} 易制毒月度平衡表里有 {len(issues)} 个批次出现负数，"
                "回查入库表 / 出库表发现："
            ),
        },
        {"tag": "hr"},
        {"tag": "markdown", "content": "\n\n".join(blocks)},
        {"tag": "hr"},
        {"tag": "markdown", "content": "请核对上面的流水，改正后重新生成平衡表。"},
    ]
    return build_card(
        title=f"⚠️ {month} 易制毒平衡表数据异常", template="red", elements=elements
    )


async def export_precursor_balance_sheet(
    month: str, *, _ctx: dict[str, Any] | None = None
) -> dict[str, Any]:
    """生成某月易制毒月度平衡表（平台同一份 Excel）→ 文件消息发回当前会话。

    平衡表里有批次出现负数时文件照发，另发一张数据异常提示卡片说明原因。
    这个月还有没签的地方时，记下一次「要不要通知签字人」的追问——这里只追问不发，
    发提醒走 remind_precursor_signers（用户答「需要」之后）。
    """
    ctx = _ctx or {}
    chat_id = str(ctx.get("chat_id") or "")
    if not chat_id:
        return {"error": "会话上下文缺失（chat_id），无法发送文件"}
    try:
        from app.modules.warehouse.feishu import media, notification
        from app.modules.warehouse.precursor import service as precursor
        from app.modules.warehouse.precursor.diagnostics import diagnose_report
        from app.modules.warehouse.precursor.excel_export import (
            export_filename,
            export_report_workbook,
        )

        span = parse_month(month)
        if span is None:
            return {"error": f"没听懂月份「{str(month)[:10]}」，请换成 2026-11 这样的写法"}
        start_date, end_date = span
        label = f"{start_date:%Y-%m}"
        report, inbound, outbound = await precursor.generate_report_with_records(
            start_date, end_date
        )
        if not report.balance_groups:
            return {
                "sent": False,
                "month": label,
                "note": f"飞书月度平衡表里还没有 {label} 的数据，没有可生成的表",
            }
        # 平衡表里有负数：回查这批的入库 / 出库流水找原因，随表告诉用户
        issues = diagnose_report(report, inbound, outbound)
        content = export_report_workbook(report, ("balance",))
        filename = export_filename(report, ("balance",))
        if not await media.send_file_to_chat(chat_id, content, filename):
            return {"error": f"{filename} 发送失败，请稍后重试或到 Web 端易制毒页面导出"}
        result: dict[str, Any] = {
            "sent": True,
            "month": label,
            "filename": filename,
            "groups": len(report.balance_groups),
            "note": "Excel 已发送到当前会话",
        }
        if issues:
            # 提示卡片由工具直接发，不靠模型转述；发不出去时原因仍在结果里，由模型转告
            card_sent = (
                await notification.send_card(chat_id, build_issue_card(label, issues))
                is not None
            )
            result["data_issues"] = [issue.to_dict() for issue in issues]
            result["note"] += (
                f"；平衡表里有 {len(issues)} 个批次出现负数，原因见 data_issues"
                + (
                    "，已另发数据异常提示卡片，请提醒用户查看"
                    if card_sent
                    else "，但提示卡片发送失败，请把 data_issues 里的原因原样转告用户"
                )
            )
        # 这个月还有没签的地方：追问要不要通知签字人（回答由 gateway 直接处理）
        plan = precursor.plan_sign_reminders(report, start_date)
        unsigned = _count_unsigned(report)
        if plan is not None and plan.recipients:
            remember_sign_reminder_offer(chat_id, str(ctx.get("open_id") or ""), label)
            result["sign_reminder"] = {
                "recipients": len(plan.recipients),
                "unsigned": plan.unsigned,
                "unreachable": list(plan.unreachable),
            }
            result["note"] += (
                f"；{label} 的平衡表还有 {plan.unsigned} 处待签字、涉及 "
                f"{len(plan.recipients)} 人，请追问用户是否需要通知签字人签字"
                "（用户只需回答需要或不需要）"
            )
        elif unsigned:
            # 没签、但「人员」列没选人：不知道该通知谁，不追问，如实告诉用户
            result["note"] += f"；{label} 的" + _NO_PERSON_NOTE.format(unsigned=unsigned)
        return result
    except Exception as exc:  # noqa: BLE001 — 工具层兜底，不中断 Runner
        logger.exception("export_precursor_balance_sheet failed")
        return {"error": f"易制毒月度平衡表生成失败：{str(exc)[:300]}"}


async def remind_precursor_signers(
    month: str, *, _ctx: dict[str, Any] | None = None
) -> dict[str, Any]:
    """通知某月平衡表的签名人去签字（和平台生成当月平衡表后的提醒是同一套卡片）。

    重新读表取最新签名情况：已经签了的不再提醒；没有任何待签的地方时不发。
    """
    try:
        from app.modules.warehouse.precursor import service as precursor
        from app.modules.warehouse.precursor.sign_notify import send_sign_reminders

        span = parse_month(month)
        if span is None:
            return {"error": f"没听懂月份「{str(month)[:10]}」，请换成 2026-11 这样的写法"}
        start_date, end_date = span
        label = f"{start_date:%Y-%m}"
        report, _, _ = await precursor.generate_report_with_records(start_date, end_date)
        plan = precursor.plan_sign_reminders(report, start_date)
        if plan is None:
            unsigned = _count_unsigned(report)
            if unsigned:
                return {
                    "sent": False,
                    "month": label,
                    "note": f"{label} 的" + _NO_PERSON_NOTE.format(unsigned=unsigned),
                }
            return {
                "sent": False,
                "month": label,
                "note": f"{label} 的平衡表没有需要提醒签字的地方（都已签好）",
            }
        summary = await send_sign_reminders(plan)
        result: dict[str, Any] = {
            "sent": bool(summary.sent),
            "month": label,
            "recipients": len(summary.sent),
            "unsigned": summary.unsigned,
            "unreachable": list(summary.unreachable),
            "failed": list(summary.failed),
            "dry_run": summary.dry_run,
        }
        if summary.sent:
            note = f"已通知 {len(summary.sent)} 位签名人，共 {summary.unsigned} 处待签字"
        elif summary.failed:
            note = f"提醒没有发出去：{len(summary.failed)} 人发送失败，请稍后重试"
        else:
            note = f"{label} 的平衡表有 {summary.unsigned} 处待签字，但人员列没有选人，通知不到，请人工提醒签字"
        if summary.failed and summary.sent:
            note += f"；另有 {len(summary.failed)} 人发送失败（{'、'.join(summary.failed)}）"
        if summary.unreachable and summary.sent:
            note += f"；有 {len(summary.unreachable)} 处人员列没有选人，通知不到，请人工提醒"
        if summary.dry_run:
            note += "（当前是演练模式，只记了日志，没有真发）"
        result["note"] = note
        return result
    except Exception as exc:  # noqa: BLE001 — 工具层兜底，不中断 Runner
        logger.exception("remind_precursor_signers failed")
        return {"error": f"通知签字人失败：{str(exc)[:300]}"}


PRECURSOR_TOOL_FUNCS: dict[str, Callable[..., Any]] = {
    "export_precursor_balance_sheet": export_precursor_balance_sheet,
    "remind_precursor_signers": remind_precursor_signers,
}

PRECURSOR_TOOLS_SCHEMA: list[dict[str, Any]] = [
    *EXPORT_PRECURSOR_BALANCE_SHEET_SCHEMA,
    *REMIND_PRECURSOR_SIGNERS_SCHEMA,
]
