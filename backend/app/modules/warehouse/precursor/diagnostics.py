"""易制毒月度平衡表「出现负数」的原因排查（纯函数，无 IO）。

平衡表在飞书里是公式表：某个批次出现负数时，光看平衡表看不出是哪条流水错了。
这里拿这批在入库表 / 出库表里的全部流水和平衡表上的数字对账，按下面的顺序找原因，
每条原因都带着具体的流水（日期、物料、部门、数量），机器人原样转给用户：

1. 这批的流水里有数量为负数的记录（正负号填错）；
2. 入库表里根本没有这批的入库记录（入库漏登记，或出库的证号 / 批号填错）；
3. 有出库早于这批的首次入库日期（出库日期或批次填错）；
4. 有记录疑似属于这批，但因为缺日期 / 证号 / 数量有问题没被算进平衡表；
5. 平衡表的本月入库与入库表对不上（多条入库只计了第一条、漏计、多计）；
6. 平衡表里某部门的本月出库比出库表里的大（平衡表多扣了）；
7. 到月末出库累计超过入库累计——指出从哪一条出库起结存转负；
8. 以上都对不上：按流水算到月末不该是负的，问题在平衡表自己的取数。

只排查、不改动任何数据。只看该月月末之前的流水；查不出明确原因时如实说明，
并给出按流水算出的累计数，供人工核对。
"""

from __future__ import annotations

from calendar import monthrange
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any

from app.modules.warehouse.precursor.balance import (
    BalanceGroup,
    PrecursorReport,
    fmt_qty,
)
from app.modules.warehouse.precursor.records import ISSUE_INVALID_QTY, MovementRecord

# 每条原因里最多列出这么多条流水（多了用户也看不过来）
RECORD_LIMIT = 3


@dataclass(frozen=True)
class BalanceIssue:
    """平衡表里一个出现负数的批次，以及回查入库表 / 出库表后查到的原因。"""

    month: str
    name: str
    cert: str
    batch: str
    unit: str
    negatives: tuple[str, ...]   # 平衡表里是负数的格子，如「本月结余（QC） -0.2吨」
    causes: tuple[str, ...]      # 原因，每条是一句给用户看的话

    @property
    def title(self) -> str:
        """这批在平衡表上怎么认：品名（批号 X / 证号 Y）。"""
        detail = " / ".join(
            part
            for part in (
                f"批号 {self.batch}" if self.batch else "",
                f"证号 {self.cert}" if self.cert else "",
            )
            if part
        )
        return f"{self.name}（{detail}）" if detail else self.name

    def to_dict(self) -> dict[str, Any]:
        """给机器人工具结果用的形态。"""
        return {
            "month": self.month,
            "item": self.title,
            "negative": list(self.negatives),
            "causes": list(self.causes),
        }


def _decimal(text: str | None) -> Decimal | None:
    """表里的数量文本 → 数值；无值（``/``）或非数字 → None。"""
    if text is None:
        return None
    try:
        number = Decimal(text)
    except InvalidOperation:
        return None
    return number if number.is_finite() else None


def _month_end(month: str) -> date:
    """该月最后一天（``month`` 形如 2026-11）。"""
    first = date.fromisoformat(f"{month}-01")
    return date(first.year, first.month, monthrange(first.year, first.month)[1])


def _day(record: MovementRecord) -> date:
    return record.day or date.min


def _dated(
    records: Iterable[MovementRecord], upto: date
) -> list[tuple[date, MovementRecord]]:
    """已填日期、且不晚于 ``upto`` 的流水，连同日期一起返回（之后的比较不用再判空）。"""
    return [
        (record.day, record)
        for record in records
        if record.day is not None and record.day <= upto
    ]


def _problem(record: MovementRecord) -> str:
    """有问题的记录问题在哪（给用户看的几个字）。"""
    problems: list[str] = []
    if not record.cert:
        problems.append("证号缺失或无法识别")
    if record.day is None:
        problems.append("缺日期")
    if ISSUE_INVALID_QTY in record.issues:
        problems.append("数量为空或非法")
    return "、".join(problems)


def _record_line(record: MovementRecord, unit: str) -> str:
    """一条流水在提示里的样子：日期 物料 部门 数量单位；有问题的顺带说明问题。"""
    parts = [record.day.isoformat() if record.day else "未填日期", record.name]
    if record.dept:
        parts.append(record.dept)
    if ISSUE_INVALID_QTY not in record.issues:
        parts.append(f"{fmt_qty(record.qty)}{record.unit or unit}")
    text = " ".join(part for part in parts if part)
    problem = _problem(record)
    return f"{text}（{problem}）" if problem else text


def _listing(label: str, records: Sequence[MovementRecord], unit: str) -> str:
    """「label：流水；流水」最多列 ``RECORD_LIMIT`` 条，多的只报个数。"""
    shown = "；".join(_record_line(record, unit) for record in records[:RECORD_LIMIT])
    hidden = len(records) - RECORD_LIMIT
    return f"{label}：{shown}" + (f"（另有 {hidden} 条）" if hidden > 0 else "")


def negative_cells(group: BalanceGroup) -> tuple[str, ...]:
    """平衡表里是负数的格子（上月转存 / 本月入库 / 各部门的出库数量和本月结余）。

    没有负数返回空元组。比 :class:`BalanceGroup` 的 ``negative`` 标记多算了入库、出库
    数量本身为负的情况——那也是填错的数据。
    """
    unit = group.unit
    cells: list[str] = []
    for label, text in (("上月转存", group.opening), ("本月入库", group.inbound_qty)):
        number = _decimal(text)
        if number is not None and number < 0:
            cells.append(f"{label} {text}{unit}")
    for line in group.lines:
        quantity = _decimal(line.qty)
        if quantity is not None and quantity < 0:
            who = f"{line.dept}的" if line.dept else ""
            cells.append(f"{who}本月出库 {line.qty}{unit}")
        balance = _decimal(line.balance)
        if balance is not None and balance < 0:
            where = f"本月结余（{line.dept}）" if line.dept else "本月结余"
            cells.append(f"{where} {line.balance}{unit}")
    return tuple(dict.fromkeys(cells))


def _suspect(record: MovementRecord, group: BalanceGroup, key: tuple[str, str]) -> bool:
    """一条有问题的记录是不是这批的：证号+批号都对得上，或者批号、物料对得上只是证号有问题。"""
    if not record.issues:
        return False
    same_batch = (
        record.batch == group.batch
        and (not record.cert or record.cert == group.cert)
        and (not record.name or record.name == group.name)
    )
    return record.batch_key == key or same_batch


def diagnose_group(
    group: BalanceGroup,
    inbound: Sequence[MovementRecord],
    outbound: Sequence[MovementRecord],
) -> BalanceIssue:
    """回查一个批次的入库 / 出库流水，解释平衡表上这批为什么会出现负数。"""
    month_start = date.fromisoformat(f"{group.month}-01")
    month_end = _month_end(group.month)
    previous_end = month_start - timedelta(days=1)
    unit = group.unit
    key = (group.cert, group.batch)
    ins = sorted((r for r in inbound if r.batch_key == key), key=_day)
    outs = sorted((r for r in outbound if r.batch_key == key), key=_day)
    in_upto = _dated(ins, month_end)
    out_upto = _dated(outs, month_end)
    in_total = sum((r.qty for _, r in in_upto), Decimal(0))
    out_total = sum((r.qty for _, r in out_upto), Decimal(0))

    causes: list[str] = []

    # 1. 流水里有数量为负数的记录
    negative_qty = [r for _, r in (*in_upto, *out_upto) if r.qty < 0]
    if negative_qty:
        causes.append(
            _listing("这批有数量为负数的流水，正负号可能填错了", negative_qty, unit)
        )

    # 2. 入库表里没有这批；3. 出库早于首次入库
    early: list[MovementRecord] = []
    if not ins:
        text = f"入库表里没有这批（证号 {group.cert} / 批号 {group.batch}）的任何入库记录"
        if out_upto:
            text += f"，出库表到月末却有 {len(out_upto)} 条出库"
        text += "：可能是入库漏登记，或者出库记录的证号 / 批号填错了"
        causes.append(text)
    elif (first_in := ins[0].day) is not None:
        early = [r for day, r in out_upto if day < first_in]
        if early:
            causes.append(
                _listing(
                    f"有出库早于这批的首次入库日期（{first_in}），出库日期或批次可能填错了",
                    early,
                    unit,
                )
            )

    # 4. 疑似属于这批、但有问题的记录没被算进平衡表
    suspects = [r for r in (*inbound, *outbound) if _suspect(r, group, key)]
    if suspects:
        causes.append(
            _listing(
                "有记录疑似属于这批，但因为关键字段有问题，没有被算进平衡表",
                suspects,
                unit,
            )
        )

    # 5. 平衡表的本月入库与入库表对不上
    month_in = [r for day, r in in_upto if day >= month_start]
    table_in = _decimal(group.inbound_qty)
    records_in = sum((r.qty for r in month_in), Decimal(0))
    if month_in and table_in is None:
        causes.append(
            _listing("入库表里本月有这批的入库，平衡表却没有计本月入库", month_in, unit)
        )
    elif table_in is not None and not month_in:
        causes.append(
            f"平衡表计了本月入库 {group.inbound_qty}{unit}，"
            "入库表里本月却没有这批的入库记录"
        )
    elif table_in is not None and month_in and table_in != records_in:
        if len(month_in) > 1 and table_in == month_in[0].qty:
            causes.append(
                _listing(
                    f"本月这批有 {len(month_in)} 条入库，平衡表只计入了第一条"
                    f"（{_record_line(month_in[0], unit)}），其余的没有算",
                    month_in[1:],
                    unit,
                )
            )
        else:
            causes.append(
                _listing(
                    f"平衡表的本月入库是 {group.inbound_qty}{unit}，"
                    f"入库表里本月合计是 {fmt_qty(records_in)}{unit}",
                    month_in,
                    unit,
                )
            )

    # 6. 平衡表里某部门的本月出库比出库表里的大（多扣了）
    month_out: dict[str, Decimal] = defaultdict(Decimal)
    for day, record in out_upto:
        if day >= month_start:
            month_out[record.dept] += record.qty
    for line in group.lines:
        table_qty = _decimal(line.qty)
        if table_qty is None:
            continue
        actual = month_out.get(line.dept, Decimal(0))
        if table_qty > actual:
            who = line.dept or "（未填部门）"
            causes.append(
                f"平衡表里{who}的本月出库是 {line.qty}{unit}，"
                f"出库表里这个部门本月实际是 {fmt_qty(actual)}{unit}，平衡表多扣了"
            )

    # 7. 到月末出库累计超过入库累计：按日期滚结存，找从哪一条出库起转负
    events = sorted(
        [(day, 0, r) for day, r in in_upto] + [(day, 1, r) for day, r in out_upto],
        key=lambda event: (event[0], event[1]),
    )
    running = Decimal(0)
    turning: MovementRecord | None = None
    for _, kind, record in events:
        running += record.qty if kind == 0 else -record.qty
        if kind == 1 and running < 0 and turning is None:
            turning = record
    # （入库表里压根没有这批时上面第 2 条已经说清，不再重复报「出超」）
    if turning is not None and ins and turning not in early:
        causes.append(
            f"到 {month_end} 为止入库累计 {fmt_qty(in_total)}{unit}、"
            f"出库累计 {fmt_qty(out_total)}{unit}，出库比入库多 "
            f"{fmt_qty(out_total - in_total)}{unit}；"
            f"从「{_record_line(turning, unit)}」这条出库起结存转负——"
            "请核对这条出库的数量和日期，以及是否有入库漏登记"
        )

    # 8. 流水没错（按流水滚下来没转负）：是平衡表自己的数和流水对不上
    if turning is None and ins:
        table_opening = _decimal(group.opening)
        table_closing = _decimal(group.closing)
        expected_opening = sum(
            (r.qty for day, r in in_upto if day <= previous_end), Decimal(0)
        ) - sum((r.qty for day, r in out_upto if day <= previous_end), Decimal(0))
        expected_closing = in_total - out_total
        if table_opening is not None and table_opening != expected_opening:
            causes.append(
                f"平衡表的上月转存是 {group.opening}{unit}，"
                f"按入库/出库表算到上月末应是 {fmt_qty(expected_opening)}{unit}："
                "平衡表的期初数和流水对不上"
            )
        elif table_closing is not None and table_closing != expected_closing:
            causes.append(
                f"按入库/出库表算，这批到 {month_end} 应结余 "
                f"{fmt_qty(expected_closing)}{unit}，平衡表里却是 {group.closing}{unit}："
                "请核对平衡表这一行的取数（上月转存 / 本月入库 / 出库数量）"
            )

    if not causes:
        causes.append(
            f"入库/出库表里没查出明确原因：到月末入库累计 {fmt_qty(in_total)}{unit}、"
            f"出库累计 {fmt_qty(out_total)}{unit}，请人工核对平衡表这一行"
        )

    return BalanceIssue(
        month=group.month,
        name=group.display_name or group.name,
        cert=group.cert_display or group.cert,
        batch=group.batch,
        unit=unit,
        negatives=negative_cells(group),
        causes=tuple(causes),
    )


def diagnose_report(
    report: PrecursorReport,
    inbound: Sequence[MovementRecord],
    outbound: Sequence[MovementRecord],
) -> tuple[BalanceIssue, ...]:
    """报表里所有出现负数的批次，逐个回查流水找原因；没有负数返回空元组。"""
    return tuple(
        diagnose_group(group, inbound, outbound)
        for group in report.balance_groups
        if negative_cells(group)
    )
