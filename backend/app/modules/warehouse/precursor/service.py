"""易制毒三表编排：读运行参数坐标 → 读飞书 → 组装 →（可选）导出。

即读即算、不落库：「生成」每次实时读飞书多维表。入库表 / 出库表由流水按时间段列出，
月度平衡表不在平台计算，直接读飞书「月度平衡表」对应月份的数据。生成结果由前端保存在
浏览器里，之后可以原样交回来导出（:func:`export_saved_report`，不重读飞书，导出件与页面所见一致）。

生成的是当月的平衡表时，还要提醒各签名人去飞书表里在线签字
（:func:`plan_sign_reminders` / :func:`send_sign_reminders`，名单与发送见 sign_notify）。
"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from datetime import date
from decimal import Decimal, InvalidOperation
from uuid import UUID

from app.modules.warehouse.feishu.notify_gate import is_dry_run
from app.modules.warehouse.precursor import sign_notify
from app.modules.warehouse.precursor.balance import (
    BalanceGroup,
    BalanceLine,
    InboundRow,
    OutboundRow,
    PrecursorReport,
    ReportWarning,
    Signoff,
    StockItem,
    build_report,
    sort_outbound_rows,
)
from app.modules.warehouse.precursor.balance_records import read_balance
from app.modules.warehouse.precursor.excel_export import (
    export_filename,
    export_report_workbook,
)
from app.modules.warehouse.precursor.feishu_reader import (
    PrecursorFeishuReader,
    load_material_names,
    resolve_coordinates,
)
from app.modules.warehouse.precursor.records import MovementRecord
from app.modules.warehouse.precursor.schemas import (
    PrecursorReportResponse,
    PrecursorSignoff,
    PrecursorSignReminderSummary,
)

# 单次可生成的最长跨度（防止误选过长区间导致行列失控）
MAX_PERIOD_DAYS = 366


class PrecursorPeriodError(ValueError):
    """时间段不合法（起止颠倒 / 跨度过长）。"""


class PrecursorPayloadError(ValueError):
    """前端交回的报表数据不合法（数量/日期文本不是合法值）。"""


def validate_period(start_date: date, end_date: date) -> None:
    """校验时间段：开始不得晚于结束，跨度不超过 ``MAX_PERIOD_DAYS`` 天。"""
    if start_date > end_date:
        raise PrecursorPeriodError("开始日期不能晚于结束日期")
    if (end_date - start_date).days + 1 > MAX_PERIOD_DAYS:
        raise PrecursorPeriodError(f"时间段跨度不能超过 {MAX_PERIOD_DAYS} 天")


async def generate_report_with_records(
    start_date: date, end_date: date
) -> tuple[PrecursorReport, tuple[MovementRecord, ...], tuple[MovementRecord, ...]]:
    """读飞书生成三表，并把读到的入库 / 出库流水（全部历史）一并带出来。

    报表里只留时间段内的流水；平衡表出现负数时要回查这批的全部流水找原因
    （见 ``diagnostics``），这条路径把原始流水一起返回，省得再读一遍飞书。
    平衡表与两张流水表并发读取：平衡表按时间段覆盖的月份取「月份」列匹配的行。
    """
    coordinates = resolve_coordinates()
    reader = PrecursorFeishuReader()
    (inbound, outbound), balance_items = await asyncio.gather(
        reader.fetch_records(coordinates), reader.fetch_balance_rows(coordinates)
    )
    materials = load_material_names()
    balance = read_balance(balance_items, start_date, end_date, materials)
    report = build_report(inbound, outbound, start_date, end_date, materials, balance)
    return report, tuple(inbound), tuple(outbound)


async def generate_report(start_date: date, end_date: date) -> PrecursorReport:
    """读飞书入库表/出库表与月度平衡表，生成指定时间段的三表与现存量。"""
    report, _, _ = await generate_report_with_records(start_date, end_date)
    return report


def _checked_quantity(text: str) -> str:
    """数量文本须是有限的合法数字（数据来自前端，不能让坏值进到导出）。"""
    try:
        number = Decimal(text)
    except InvalidOperation as exc:
        raise PrecursorPayloadError(f"报表数据里的数量不是合法数字：{text[:40]}") from exc
    if not number.is_finite():
        raise PrecursorPayloadError(f"报表数据里的数量不是有限数字：{text[:40]}")
    return text


def _checked_date(text: str) -> str:
    """日期文本须是 ISO 日期。"""
    try:
        date.fromisoformat(text)
    except ValueError as exc:
        raise PrecursorPayloadError(f"报表数据里的日期不是合法格式：{text[:40]}") from exc
    return text


def _quantity(text: str | None) -> str | None:
    return None if text is None else _checked_quantity(text)


def _iso_date(text: str | None) -> str | None:
    return None if text is None else _checked_date(text)


def _signoff(signoff: PrecursorSignoff) -> Signoff:
    """前端交回的签名只有姓名；open_id、有没有签名图片每次生成时现读，不从数据里带。"""
    return Signoff(names=tuple(signoff.names))


def report_from_payload(payload: PrecursorReportResponse) -> PrecursorReport:
    """前端保存的报表数据（``GET /reports`` 的返回体）→ 计算结果对象。

    字段同名直取；数量/日期是文本承载的，这里校验合法性，坏数据抛
    :class:`PrecursorPayloadError`（API 回 422）。签名（签的人）只在页面展示、不进导出件，
    原样带回。出库行再按现行行序排一次（同物品内相同领料部门排在一起）：数据是早先按旧行序
    保存的，导出件也是新行序。
    """
    return PrecursorReport(
        start_date=payload.start_date,
        end_date=payload.end_date,
        inbound_rows=tuple(
            InboundRow(
                cert=row.cert,
                cert_display=row.cert_display,
                name=row.name,
                qty=_checked_quantity(row.qty),
                unit=row.unit,
                date=_checked_date(row.date),
                doc_no=row.doc_no,
                supplier=row.supplier,
                batch=row.batch,
                grade=row.grade,
            )
            for row in payload.inbound_rows
        ),
        outbound_rows=sort_outbound_rows(
            OutboundRow(
                cert=row.cert,
                cert_display=row.cert_display,
                name=row.name,
                qty=_checked_quantity(row.qty),
                unit=row.unit,
                date=_checked_date(row.date),
                doc_no=row.doc_no,
                dept=row.dept,
                batch=row.batch,
                grade=row.grade,
            )
            for row in payload.outbound_rows
        ),
        balance_groups=tuple(
            BalanceGroup(
                month=group.month,
                cert=group.cert,
                cert_display=group.cert_display,
                batch=group.batch,
                name=group.name,
                display_name=group.display_name,
                grade=group.grade,
                unit=group.unit,
                has_inbound=group.has_inbound,
                inbound_qty=_quantity(group.inbound_qty),
                inbound_date=_iso_date(group.inbound_date),
                opening=_quantity(group.opening),
                keeper_sign=_signoff(group.keeper_sign),
                lines=tuple(
                    BalanceLine(
                        dept=line.dept,
                        qty=_quantity(line.qty),
                        date_from=_iso_date(line.date_from),
                        date_to=_iso_date(line.date_to),
                        balance=_checked_quantity(line.balance),
                        user_sign=_signoff(line.user_sign),
                        picker_sign=_signoff(line.picker_sign),
                    )
                    for line in group.lines
                ),
                closing=_checked_quantity(group.closing),
                negative=group.negative,
            )
            for group in payload.balance_groups
        ),
        stock_months=tuple(payload.stock_months),
        stock_items=tuple(
            StockItem(
                name=item.name,
                unit=item.unit,
                values={
                    month: _quantity(value) for month, value in item.values.items()
                },
            )
            for item in payload.stock_items
        ),
        warnings=tuple(
            ReportWarning(
                code=warning.code,
                message=warning.message,
                count=warning.count,
                samples=tuple(warning.samples),
            )
            for warning in payload.warnings
        ),
        source_inbound_count=payload.source_inbound_count,
        source_outbound_count=payload.source_outbound_count,
        generated_at=payload.generated_at,
        balance_months=tuple(payload.balance_months),
    )


def export_saved_report(
    payload: PrecursorReportResponse, sheets: Sequence[str]
) -> tuple[bytes, str]:
    """按前端已保存的报表数据排版 Excel，返回 ``(xlsx 字节, 文件名)``；不读飞书。"""
    report = report_from_payload(payload)
    return export_report_workbook(report, sheets), export_filename(report, sheets)


async def export_report(
    start_date: date, end_date: date, sheets: Sequence[str]
) -> tuple[bytes, str]:
    """实时读飞书生成并导出 Excel，返回 ``(xlsx 字节, 文件名)``。"""
    report = await generate_report(start_date, end_date)
    return export_report_workbook(report, sheets), export_filename(report, sheets)


def plan_sign_reminders(
    report: PrecursorReport, today: date | None = None
) -> sign_notify.SignReminderPlan | None:
    """生成的是当月平衡表时给出要提醒签字的名单，否则 None（规则见 sign_notify）。"""
    return sign_notify.plan_sign_reminders(report, today)


def sign_reminder_summary(
    plan: sign_notify.SignReminderPlan,
) -> PrecursorSignReminderSummary:
    """提醒名单给页面看的概要；提醒本身在响应发出之后才发。"""
    return PrecursorSignReminderSummary(
        month=plan.month,
        recipients=len(plan.recipients),
        unsigned=plan.unsigned,
        unreachable=list(plan.unreachable),
        dry_run=is_dry_run(None),
    )


async def send_sign_reminders(
    plan: sign_notify.SignReminderPlan, *, user_id: UUID | None = None
) -> None:
    """后台任务：给名单上的人发签字提醒卡片并留审计（触发人 = ``user_id``）。"""
    await sign_notify.send_sign_reminders(plan, user_id=user_id)
