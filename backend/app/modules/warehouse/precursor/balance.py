"""易制毒入库表 / 出库表与现存量汇总（纯函数，无 IO）。

- 入库表 / 出库表：按时间段列流水。入库表按物品顺序、日期排序；出库表同一物品内相同领料部门
  排在一起（部门按固定顺序），部门内按日期排序；
- 月度平衡表不在平台计算：直接读飞书「月度平衡表」的数据（见 ``balance_records.py``），
  这里只把它装进报表，并按入库/出库流水给出源数据提示；
- 现存量汇总 = 各物品在各月末的结存之和，按物品 × 月份列成表
  （与手工 Excel「现存量」sheet 同一口径：有结存但当月没有任何出入库的批次不计入）。
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Collection, Iterable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal

from app.core.time import now
from app.modules.warehouse.precursor.records import (
    ISSUE_INVALID_CERT,
    ISSUE_INVALID_QTY,
    ISSUE_MISSING_CERT,
    ISSUE_MISSING_DATE,
    ISSUE_MULTI_CERT,
    MovementRecord,
)

# 无值单元格的占位（与 Excel 手工表一致）
SLASH = "/"
# 品名排序权重：丙酮 → 三氯甲烷 → 盐酸（工业级/试剂）→ 硫酸（试剂/工业级）→ 其他
_RANK_ACETONE = 10
_RANK_CHLOROFORM = 20
_RANK_HCL = 30
_RANK_HCL_REAGENT = 31
_RANK_H2SO4_REAGENT = 40
_RANK_H2SO4 = 41
_RANK_OTHER = 50
# 领料部门固定顺序（同「月度平衡表」的「部门序」公式）；不在表内的排其后，未填排最后
DEPT_ORDER: tuple[str, ...] = (
    "精制工程一部",
    "提炼工程二部",
    "提炼工程六部",
    "提炼工程五部",
    "提炼工程一部",
    "环保工程中心",
    "QC",
    "检测中心",
    "提炼工程四部",
    "发酵工程中心",
    "精制工程部",
)
_DEPT_RANK_UNKNOWN = 900
_DEPT_RANK_BLANK = 999
# 现存量汇总最多回看的月份数（防止时间段异常时列数失控）
_STOCK_MAX_MONTHS = 36
# 数量统一保留 3 位小数（同飞书表的 ROUND(…,3)）
_QTY_EXP = Decimal("0.001")

_ISSUE_LABELS: dict[str, str] = {
    ISSUE_MISSING_CERT: "缺备案证号",
    ISSUE_MULTI_CERT: "对应多个证号",
    ISSUE_INVALID_CERT: "证号无法识别",
    ISSUE_MISSING_DATE: "缺日期",
    ISSUE_INVALID_QTY: "数量为空或非法",
}


# ── 输出结构 ──


@dataclass(frozen=True)
class InboundRow:
    """入库表一行（列同 Excel：备案证号/品名/数量/单位/时间/购货单据号/供货商）。"""

    cert: str
    cert_display: str
    name: str
    qty: str
    unit: str
    date: str
    doc_no: str
    supplier: str
    batch: str
    grade: str


@dataclass(frozen=True)
class OutboundRow:
    """出库表一行（列同 Excel：备案证号/品名/数量/单位/时间/购货单据号/领料部门）。"""

    cert: str
    cert_display: str
    name: str
    qty: str
    unit: str
    date: str
    doc_no: str
    dept: str
    batch: str
    grade: str


@dataclass(frozen=True)
class Signoff:
    """一处签名（只在平台展示，不进 Excel：导出件签名列留空供手签）。

    飞书「月度平衡表」的签字列存的是手写签名图片，接口里读不出是谁签的；所以签名旁
    各配一列「人员」记签的人。签字时间在飞书表里另用「修改时间」列记录，平台不读。
    """

    names: tuple[str, ...] = ()   # 签名人；没人选 = 未签
    # 与 names 一一对应的 open_id（仓储机器人应用域，没取到的为空串）：只用于提醒签字，
    # 不进 API 契约与导出件
    open_ids: tuple[str, ...] = ()
    # 签字列（手写签名图片）里已经有签名：提醒签字时不用再提醒
    has_signature: bool = False
    # 与 names 一一对应的行 record_id（这个人在飞书平衡表上要签的那一行）：提醒卡片
    # 据此拼直达链接，不进 API 契约与导出件。不参与相等比较——是不是同一处签名只看人
    # 和是否已签，与记在哪一行无关
    record_ids: tuple[str, ...] = field(default=(), compare=False)

    def __post_init__(self) -> None:
        open_ids = tuple(self.open_ids[: len(self.names)])
        object.__setattr__(
            self, "open_ids", (*open_ids, *[""] * (len(self.names) - len(open_ids)))
        )
        record_ids = tuple(self.record_ids[: len(self.names)])
        object.__setattr__(
            self,
            "record_ids",
            (*record_ids, *[""] * (len(self.names) - len(record_ids))),
        )

    @property
    def signed(self) -> bool:
        return bool(self.names)


@dataclass(frozen=True)
class BalanceLine:
    """平衡表一行：某批次 × 某领料部门的出库汇总及滚动结余。"""

    dept: str                     # 领料部门；该批次本期无出库时为空
    qty: str | None               # 出库数量；无出库为 None（显示 "/"）
    date_from: str | None         # 最早出库日期
    date_to: str | None           # 最晚出库日期
    balance: str                  # 本月节余（组内滚动）
    user_sign: Signoff = field(default_factory=Signoff)    # 使用人签名
    picker_sign: Signoff = field(default_factory=Signoff)  # 领料员签名

    @property
    def date_text(self) -> str | None:
        """出库时间：同一天显示单日，否则「最早-最晚」（同手工 Excel 写法）。"""
        if self.date_from is None or self.date_to is None:
            return None
        if self.date_from == self.date_to:
            return self.date_from
        return f"{self.date_from}-{self.date_to}"


@dataclass(frozen=True)
class BalanceGroup:
    """平衡表一个批次组（证号|批号），对应表内纵向合并的若干行。"""

    cert: str
    cert_display: str
    batch: str
    name: str                     # 物料名称（原始）
    display_name: str             # 平衡表上的品名
    grade: str
    unit: str
    has_inbound: bool             # 本期有入库（= 飞书表的「本月入库」）
    inbound_qty: str | None       # 本期入库数量；无入库为 None
    inbound_date: str | None      # 本期入库日期
    opening: str | None           # 上月转存；None = 显示 "/"
    lines: tuple[BalanceLine, ...]
    closing: str                  # 本月最终节余（组内最后一行）
    negative: bool                # 期初或期末结存为负（数据异常提示）
    month: str = ""               # 所属月份 YYYY-MM（平衡表按月维护）
    # 仓管员签名（入库侧）：整批一处，组内各行选的仓管员合并
    keeper_sign: Signoff = field(default_factory=Signoff)


@dataclass(frozen=True)
class BalanceRead:
    """从飞书月度平衡表读到的结果。"""

    months: tuple[str, ...]             # 时间段覆盖的月份（YYYY-MM）
    groups: tuple[BalanceGroup, ...]    # 这些月份里的批次组，已排好序
    flagged: tuple[str, ...] = ()       # 表里自带数据标记（重复 / 缺行 / 多余）的样例


@dataclass(frozen=True)
class StockItem:
    """现存量汇总一行：某物品在各月末的现存量。"""

    name: str
    unit: str
    values: dict[str, str | None]  # 月份 YYYY-MM → 现存量；None = 当月没有有出入库的批次


@dataclass(frozen=True)
class ReportWarning:
    """生成过程中的数据异常提示（按类型聚合，附样例）。"""

    code: str
    message: str
    count: int
    samples: tuple[str, ...]


@dataclass(frozen=True)
class PrecursorReport:
    """一个时间段的生成结果。"""

    start_date: date
    end_date: date
    inbound_rows: tuple[InboundRow, ...]
    outbound_rows: tuple[OutboundRow, ...]
    balance_groups: tuple[BalanceGroup, ...]
    stock_months: tuple[str, ...]
    stock_items: tuple[StockItem, ...]
    warnings: tuple[ReportWarning, ...]
    source_inbound_count: int
    source_outbound_count: int
    generated_at: datetime
    balance_months: tuple[str, ...] = ()  # 平衡表读取的月份（时间段覆盖的自然月）

    @property
    def is_whole_month(self) -> bool:
        """时间段是否恰为一个自然月。"""
        return (
            self.start_date.day == 1
            and self.start_date.year == self.end_date.year
            and self.start_date.month == self.end_date.month
        )

    @property
    def period_label(self) -> str:
        """文件名用的时间段标签：整月为 ``YYYY-MM``，否则 ``YYYYMMDD-YYYYMMDD``。"""
        if self.is_whole_month:
            return f"{self.start_date:%Y-%m}"
        return f"{self.start_date:%Y%m%d}-{self.end_date:%Y%m%d}"


# ── 基础规则 ──


def fmt_qty(value: Decimal) -> str:
    """数量展示：保留 3 位小数并去掉多余的 0（6.080→6.08，100→100，0.000→0）。"""
    rounded = value.quantize(_QTY_EXP)
    if rounded == 0:
        return "0"
    return format(rounded.normalize(), "f")


def item_rank(name: str, grade: str) -> int:
    """物品排序权重（丙酮/三氯甲烷/盐酸/硫酸固定顺序，其余在后）。"""
    if name == "丙酮":
        return _RANK_ACETONE
    if name == "三氯甲烷":
        return _RANK_CHLOROFORM
    if name == "盐酸":
        return _RANK_HCL if grade == "工业级" else _RANK_HCL_REAGENT
    if name == "硫酸":
        return _RANK_H2SO4 if grade == "工业级" else _RANK_H2SO4_REAGENT
    return _RANK_OTHER


def display_name(name: str, grade: str) -> str:
    """现存量汇总的物品名：试剂级（非工业级）盐酸/硫酸加后缀，括号全/半角沿用手工表的写法。"""
    if name not in ("盐酸", "硫酸") or grade == "工业级":
        return name
    return "盐酸（试剂）" if name == "盐酸" else "硫酸(试剂)"


def dept_rank(dept: str) -> tuple[int, str]:
    """领料部门排序键：固定顺序内的按下标，其余按名称排其后，未填排最后。"""
    if not dept:
        return (_DEPT_RANK_BLANK, "")
    try:
        return (DEPT_ORDER.index(dept), "")
    except ValueError:
        return (_DEPT_RANK_UNKNOWN, dept)


def _in_period(day: date | None, start: date, end: date) -> bool:
    return day is not None and start <= day <= end


def _sum_upto(movements: Iterable[tuple[date, Decimal]], boundary: date) -> Decimal:
    return sum((qty for day, qty in movements if day <= boundary), Decimal(0))


def _month_starts(first: date, last: date) -> list[tuple[date, date]]:
    """[(月初, 月末)]，从 first 所在月到 last 所在月，最多回看 ``_STOCK_MAX_MONTHS`` 个月。"""
    months: list[tuple[date, date]] = []
    cursor = date(first.year, first.month, 1)
    last_start = date(last.year, last.month, 1)
    while cursor <= last_start:
        if cursor.month == 12:
            next_start = date(cursor.year + 1, 1, 1)
        else:
            next_start = date(cursor.year, cursor.month + 1, 1)
        months.append((cursor, next_start - timedelta(days=1)))
        cursor = next_start
    return months[-_STOCK_MAX_MONTHS:]


# ── 中间结构 ──


@dataclass
class _Batch:
    """一个批次（证号|批号）的全量流水与本期流水。"""

    cert: str
    batch: str
    name: str = ""
    grade: str = ""
    unit: str = ""
    in_all: list[tuple[date, Decimal]] = field(default_factory=list)
    out_all: list[tuple[date, Decimal]] = field(default_factory=list)
    in_period: list[MovementRecord] = field(default_factory=list)
    out_period: list[MovementRecord] = field(default_factory=list)
    first_in: date | None = None


class _Warnings:
    """按类型聚合的异常收集器。"""

    def __init__(self) -> None:
        self._items: dict[str, tuple[str, list[str]]] = {}

    def add(self, code: str, message: str, sample: str) -> None:
        _, samples = self._items.setdefault(code, (message, []))
        samples.append(sample)

    def build(self) -> tuple[ReportWarning, ...]:
        return tuple(
            ReportWarning(
                code=code, message=message, count=len(samples), samples=tuple(samples[:5])
            )
            for code, (message, samples) in self._items.items()
        )


# ── 计算入口 ──


def build_report(
    inbounds: Collection[MovementRecord],
    outbounds: Collection[MovementRecord],
    start_date: date,
    end_date: date,
    materials: Collection[str],
    balance: BalanceRead | None = None,
) -> PrecursorReport:
    """按时间段生成入库表、出库表与现存量汇总，并装入手头这份月度平衡表。

    ``materials`` 为易制毒物料清单；清单内但无法归入备案证号批次（缺证号/多证号/
    缺日期/数量非法）的记录不进表，按类型计入 warnings。
    ``balance`` 是从飞书月度平衡表读来的结果（见 ``balance_records.read_balance``）；
    缺省为空表。
    """
    balance = balance or BalanceRead(months=(), groups=())
    warnings = _Warnings()
    selected_in = [r for r in inbounds if r.name in materials]
    selected_out = [r for r in outbounds if r.name in materials]
    usable_in = _split_usable(selected_in, start_date, end_date, "入库", warnings)
    usable_out = _split_usable(selected_out, start_date, end_date, "出库", warnings)

    batches = _build_batches(usable_in, usable_out, start_date, end_date)
    inbound_rows = tuple(
        _inbound_row(r)
        for r in sorted(
            (r for r in usable_in if _in_period(r.day, start_date, end_date)),
            key=_inbound_sort_key,
        )
    )
    outbound_rows = sort_outbound_rows(
        _outbound_row(r, batches.get(r.batch_key))
        for r in usable_out
        if _in_period(r.day, start_date, end_date)
    )
    _source_warnings(batches, usable_out, start_date, end_date, warnings)
    _balance_warnings(balance, warnings)
    stock_months, stock_items = _stock_summary(batches, end_date)

    return PrecursorReport(
        start_date=start_date,
        end_date=end_date,
        inbound_rows=inbound_rows,
        outbound_rows=outbound_rows,
        balance_groups=balance.groups,
        stock_months=stock_months,
        stock_items=stock_items,
        warnings=warnings.build(),
        source_inbound_count=len(inbounds),
        source_outbound_count=len(outbounds),
        generated_at=now(),
        balance_months=balance.months,
    )


def _sample(r: MovementRecord) -> str:
    parts = [r.day.isoformat() if r.day else "未填日期", r.name]
    if r.dept:
        parts.append(r.dept)
    if ISSUE_INVALID_QTY not in r.issues:
        parts.append(f"{fmt_qty(r.qty)}{r.unit}")
    return " ".join(part for part in parts if part)


def _split_usable(
    records: Iterable[MovementRecord],
    start_date: date,
    end_date: date,
    label: str,
    warnings: _Warnings,
) -> list[MovementRecord]:
    """挑出可归入批次的记录；时间段内有问题的记录按类型计入提示。"""
    usable: list[MovementRecord] = []
    for r in records:
        if not r.issues:
            usable.append(r)
            continue
        if r.day is None or start_date <= r.day <= end_date:
            for code in r.issues:
                warnings.add(code, f"{label}记录{_ISSUE_LABELS[code]}", _sample(r))
    return usable


def _build_batches(
    usable_in: Iterable[MovementRecord],
    usable_out: Iterable[MovementRecord],
    start_date: date,
    end_date: date,
) -> dict[tuple[str, str], _Batch]:
    """把全部可用流水挂到 批次（证号|批号）上；批次属性取自入库记录。"""
    batches: dict[tuple[str, str], _Batch] = {}
    for r in usable_in:
        batch = batches.setdefault(r.batch_key, _Batch(r.cert, r.batch))
        if not batch.name:
            batch.name, batch.grade, batch.unit = r.name, r.grade, r.unit
        if r.day is None:
            continue
        batch.in_all.append((r.day, r.qty))
        batch.first_in = r.day if batch.first_in is None else min(batch.first_in, r.day)
        if _in_period(r.day, start_date, end_date):
            batch.in_period.append(r)
    for r in usable_out:
        batch = batches.setdefault(r.batch_key, _Batch(r.cert, r.batch))
        if not batch.name:
            batch.name, batch.grade, batch.unit = r.name, r.grade, r.unit
        if r.day is None:
            continue
        batch.out_all.append((r.day, r.qty))
        if _in_period(r.day, start_date, end_date):
            batch.out_period.append(r)
    return batches


def _source_warnings(
    batches: dict[tuple[str, str], _Batch],
    usable_out: Iterable[MovementRecord],
    start_date: date,
    end_date: date,
    warnings: _Warnings,
) -> None:
    """入库/出库流水的数据提示（平衡表读飞书，这些是源流水里仍能发现的问题）。"""
    for r in usable_out:
        if not r.dept and _in_period(r.day, start_date, end_date):
            warnings.add("missing_dept", "出库记录未填领料部门", _sample(r))
    for (cert, batch), b in batches.items():
        if not (b.in_period or b.out_period):
            continue
        tag = f"{b.name} {cert}/{batch}"
        if not b.in_all:
            warnings.add("batch_not_found", "出库批次在入库表中找不到", tag)
        if len(b.in_period) > 1:
            warnings.add(
                "merged_inbound",
                "同一批次在时间段内有多条入库记录（飞书平衡表只取第一条，请核对）",
                tag,
            )


def _balance_warnings(balance: BalanceRead, warnings: _Warnings) -> None:
    """平衡表本身的两类提示：结存为负、飞书表自带的数据标记。"""
    for group in balance.groups:
        if group.negative:
            warnings.add(
                "negative_balance",
                "批次结存为负（请核对飞书平衡表与入库/出库记录）",
                f"{group.month} {group.name} {group.cert}/{group.batch}："
                f"{group.closing} {group.unit}",
            )
    for sample in balance.flagged:
        warnings.add(
            "balance_flag", "飞书月度平衡表自带数据标记（重复 / 缺行 / 多余）", sample
        )


def _inbound_sort_key(r: MovementRecord) -> tuple[int, date, str, str, str]:
    return (item_rank(r.name, r.grade), r.day or date.min, r.cert, r.batch, r.record_id)


def _outbound_sort_key(row: OutboundRow) -> tuple[int, tuple[int, str], str, str, str]:
    """出库行排序键：物品 → 领料部门（固定顺序）→ 日期 → 证号 → 批号。"""
    return (item_rank(row.name, row.grade), dept_rank(row.dept), row.date, row.cert, row.batch)


def sort_outbound_rows(rows: Iterable[OutboundRow]) -> tuple[OutboundRow, ...]:
    """出库表行序：同一物品内相同领料部门排在一起，部门内才按日期排序。

    同一物品里部门按 :data:`DEPT_ORDER` 的固定顺序，不在表内的排其后，未填的排最后。
    """
    return tuple(sorted(rows, key=_outbound_sort_key))


def _inbound_row(r: MovementRecord) -> InboundRow:
    return InboundRow(
        cert=r.cert,
        # 入库表每行都是本期购买：证号一律带 *（同飞书「纸面证号」对入库表的口径）
        cert_display=f"*{r.cert}",
        name=r.name,
        qty=fmt_qty(r.qty),
        unit=r.unit,
        date=r.day.isoformat() if r.day else "",
        doc_no=r.doc_no,
        supplier=r.supplier,
        batch=r.batch,
        grade=r.grade,
    )


def _outbound_row(r: MovementRecord, batch: _Batch | None) -> OutboundRow:
    # 当月购买当月使用 → 证号带 *（同飞书出库表「纸面证号」公式）
    same_month = (
        batch is not None
        and batch.first_in is not None
        and r.day is not None
        and (batch.first_in.year, batch.first_in.month) == (r.day.year, r.day.month)
    )
    return OutboundRow(
        cert=r.cert,
        cert_display=f"*{r.cert}" if same_month else r.cert,
        name=r.name,
        qty=fmt_qty(r.qty),
        unit=r.unit,
        date=r.day.isoformat() if r.day else "",
        doc_no=r.doc_no,
        dept=r.dept,
        batch=r.batch,
        grade=r.grade,
    )


def _stock_summary(
    batches: dict[tuple[str, str], _Batch],
    end_date: date,
) -> tuple[tuple[str, ...], tuple[StockItem, ...]]:
    """各物品月末现存量 = 当月有出入库的批次在该月末的结存之和。"""
    all_days = [day for b in batches.values() for day, _ in b.in_all + b.out_all]
    if not all_days:
        return (), ()
    months = _month_starts(min(all_days), date(end_date.year, end_date.month, 1))

    month_labels = [month.isoformat()[:7] for month, _ in months]
    # 键：(品名, 单位, 排序权重)；值为 月份 → 现存量合计
    totals: dict[tuple[str, str, int], dict[str, Decimal]] = defaultdict(
        lambda: defaultdict(Decimal)
    )
    for batch in batches.values():
        movements = batch.in_all + batch.out_all
        item = (
            display_name(batch.name, batch.grade),
            batch.unit,
            item_rank(batch.name, batch.grade),
        )
        for (month_start, month_end), label in zip(months, month_labels, strict=True):
            if not any(month_start <= day <= month_end for day, _ in movements):
                continue
            closing = _sum_upto(batch.in_all, month_end) - _sum_upto(
                batch.out_all, month_end
            )
            totals[item][label] += closing

    ordered = sorted(totals.items(), key=lambda entry: (entry[0][2], entry[0][0], entry[0][1]))
    items = tuple(
        StockItem(
            name=name,
            unit=unit,
            values={
                label: None if label not in values else fmt_qty(values[label])
                for label in month_labels
            },
        )
        for (name, unit, _rank), values in ordered
    )
    # 全月都是空/0 的物品不列出（如已用完的零星试剂），避免现存量表被噪声行淹没
    visible = tuple(
        item
        for item in items
        if any(value not in (None, "0") for value in item.values.values())
    )
    return tuple(month_labels), visible
