"""飞书「月度平衡表」行 → 平衡表结构（纯函数，无 IO）。

平台不自己算平衡表：月度平衡表在飞书多维表里按月维护，这里把该表的行原样读成
:class:`BalanceGroup` / :class:`BalanceLine`，页面展示与 Excel 导出沿用同一套结构。

- 只取「月份」落在时间段所覆盖的自然月内的行（整月时间段就是一个月份）；
- 同一「批次」（证号|批号）在同一个月的行归为一组，组头取「首行」=1 的那行
  （上月转存、入库数量/时间只在组头显示）；
- 组间按「序」排（品名顺序 + 首次入库日期），组内按「组内序」排（行序 → 部门序 →
  领料部门），都是该表自己的排序键，与手工 Excel 的行序一致；
- 数量、日期取表里的展示列（公式已按 3 位小数取整），「/」表示无值；
- 签名取签名字段右边那列「人员」（仓管员人员 / 使用人人员 / 领料人人员）里的姓名。签名只在
  页面上展示，导出件的签名列仍留空供手签；表里的「…签字时间」列（修改时间类型）平台不读。
  另记下人员列里的 open_id、签字列里有没有签名图片、这一行的 record_id，供生成当月平衡表后
  提醒签字用（卡片上每一处直达要签的那一行）。
"""

from __future__ import annotations

import re
from collections.abc import Collection, Iterable
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any

from app.modules.warehouse.precursor.balance import (
    SLASH,
    BalanceGroup,
    BalanceLine,
    BalanceRead,
    Signoff,
    fmt_qty,
)
from app.modules.warehouse.precursor.records import (
    normalize_unit,
    persons_of,
    text_of,
)

# 字段名以飞书「月度平衡表」数据表为准（展示列都是公式列）。
# 「入库单位」在表里有两列同名，接口只返回取数辅助列（入库表里的单位），正好是要的那个。
BALANCE_FIELDS: dict[str, str] = {
    "month": "月份",
    "seq": "序",
    "line_seq": "组内序",
    "first": "首行",
    "has_inbound": "本月入库",
    "cert": "证号",
    "cert_display": "备案证号",
    "batch": "批号",
    "key": "批次",
    "name": "物料名称",
    "display_name": "品名",
    "grade": "级别",
    "unit": "入库单位",
    "opening": "上月转存",
    "inbound_qty": "入库数量",
    "inbound_date": "入库时间",
    "dept": "领料部门",
    "out_unit": "出库单位",
    "out_qty": "出库数量",
    "out_date": "出库时间",
    "balance": "本月结余",
    # 签名：表里的签字列是手写签名图片，读不出是谁、何时签的 → 取它右边那列「人员」
    "keeper_signers": "仓管员人员",
    "user_signers": "使用人人员",
    "picker_signers": "领料人人员",
    # 签字列本身：只看里面有没有签名图片（提醒签字时跳过已签的）
    "keeper_signature": "入库仓管员签名",
    "user_signature": "使用人签字",
    "picker_signature": "领料人签字",
}
# 表里自带的数据标记列：有值说明这一行与出入库记录对不上
FLAG_FIELDS: tuple[str, ...] = ("重复", "缺行", "多余")

_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_DATE_RANGE = re.compile(r"^(\d{4}-\d{2}-\d{2})(?:-(\d{4}-\d{2}-\d{2}))?$")


def period_months(start_date: date, end_date: date) -> tuple[str, ...]:
    """时间段覆盖的自然月（``YYYY-MM``），按先后排列。"""
    months: list[str] = []
    year, month = start_date.year, start_date.month
    while (year, month) <= (end_date.year, end_date.month):
        months.append(f"{year:04d}-{month:02d}")
        year, month = (year + 1, 1) if month == 12 else (year, month + 1)
    return tuple(months)


def _number(value: Any) -> Decimal | None:
    """数量展示列 → Decimal；「/」、空白、非数字 → None。"""
    text = text_of(value)
    if text in (SLASH, ""):
        return None
    try:
        number = Decimal(text)
    except InvalidOperation:
        return None
    return number if number.is_finite() else None


def _quantity(value: Any) -> tuple[Decimal | None, str | None]:
    """数量展示列 → ``(数值, 展示文本)``；无值时都是 None。数值用来判断结存是否为负。"""
    number = _number(value)
    return number, None if number is None else fmt_qty(number)


def _date_range(value: Any) -> tuple[str | None, str | None]:
    """出库时间：单日或「起-止」；「/」及其它形态 → ``(None, None)``。"""
    match = _DATE_RANGE.match(text_of(value))
    if match is None:
        return None, None
    return match.group(1), match.group(2) or match.group(1)


@dataclass(frozen=True)
class _Row:
    """飞书平衡表的一行（取好要用的列）。"""

    record_id: str  # 飞书记录 id：提醒卡片的直达链接指向这一行
    month: str
    seq: str
    line_seq: str
    first: bool
    has_inbound: bool
    cert: str
    cert_display: str
    batch: str
    key: str
    name: str
    display_name: str
    grade: str
    unit: str
    opening: Decimal | None
    opening_text: str | None
    inbound_qty: str | None
    inbound_date: str | None
    dept: str
    out_unit: str
    flags: tuple[str, ...]
    qty: str | None
    date_from: str | None
    date_to: str | None
    balance: Decimal | None
    balance_text: str
    keeper: Signoff  # 仓管员签名（入库侧）
    user: Signoff    # 使用人签名
    picker: Signoff  # 领料员签名


def _flags(fields: dict[str, Any]) -> tuple[str, ...]:
    """表里自带的数据标记文字（如「重复」「有出库记录没建行」「多余」），按列顺序。"""
    return tuple(text for name in FLAG_FIELDS if (text := text_of(fields.get(name))))


def _has_signature(value: Any) -> bool:
    """签字列里有没有签名图片：有附件（文件名）就算签了。"""
    return bool(text_of(value))


def _signoff(fields: dict[str, Any], role: str, record_id: str) -> Signoff:
    """一处签名：签名字段右边那列「人员」选的人。

    ``role`` 为 keeper / user / picker；签字列里已经有签名图片的记在 ``has_signature``。
    ``record_id`` 是这一行在飞书表里的记录 id，跟着每个人记进 ``record_ids``。
    """
    persons = persons_of(fields.get(BALANCE_FIELDS[f"{role}_signers"]))
    return Signoff(
        names=tuple(person.name for person in persons),
        open_ids=tuple(person.open_id for person in persons),
        has_signature=_has_signature(fields.get(BALANCE_FIELDS[f"{role}_signature"])),
        record_ids=(record_id,) * len(persons),
    )


def _merge_signoffs(signoffs: Iterable[Signoff]) -> Signoff:
    """多处签名合成一处：同一个人（按 open_id 认，没有 id 按姓名）按先后只留一次；
    任何一处已经签了名图片就算签过。

    每个人记下第一次出现的那一行：先出现的行排在前面，所以调用方要把仓管员该签的
    首行放到最前，这个人的直达链接才指向那一行。
    """
    items = tuple(signoffs)
    # open_id（或姓名）→ (open_id, 姓名, record_id)
    persons: dict[str, tuple[str, str, str]] = {}
    for signoff in items:
        for open_id, name, record_id in zip(
            signoff.open_ids, signoff.names, signoff.record_ids, strict=True
        ):
            persons.setdefault(open_id or name, (open_id, name, record_id))
    return Signoff(
        names=tuple(name for _, name, _ in persons.values()),
        open_ids=tuple(open_id for open_id, _, _ in persons.values()),
        record_ids=tuple(record_id for _, _, record_id in persons.values()),
        has_signature=any(signoff.has_signature for signoff in items),
    )


def _row(item: dict[str, Any]) -> _Row | None:
    """飞书记录 → :class:`_Row`；缺「月份」或「批次」的行归不进任何批次组，丢弃。"""
    fields = item.get("fields") or {}
    record_id = text_of(item.get("record_id"))

    def text(name: str) -> str:
        return text_of(fields.get(BALANCE_FIELDS[name]))

    month, key = text("month"), text("key")
    if not month or not key:
        return None
    has_inbound = text("has_inbound") == "1"
    opening, opening_text = _quantity(fields.get(BALANCE_FIELDS["opening"]))
    _, inbound_qty = _quantity(fields.get(BALANCE_FIELDS["inbound_qty"]))
    _, qty = _quantity(fields.get(BALANCE_FIELDS["out_qty"]))
    balance, balance_text = _quantity(fields.get(BALANCE_FIELDS["balance"]))
    date_from, date_to = _date_range(fields.get(BALANCE_FIELDS["out_date"]))
    inbound_date = text("inbound_date")
    return _Row(
        record_id=record_id,
        month=month,
        seq=text("seq"),
        line_seq=text("line_seq"),
        first=text("first") == "1",
        has_inbound=has_inbound,
        cert=text("cert"),
        cert_display=text("cert_display"),
        batch=text("batch"),
        key=key,
        name=text("name"),
        display_name=text("display_name"),
        grade=text("grade"),
        unit=normalize_unit(text("unit")),
        opening=opening,
        opening_text=opening_text,
        inbound_qty=inbound_qty if has_inbound else None,
        inbound_date=inbound_date if has_inbound and _DATE.match(inbound_date) else None,
        dept=text("dept"),
        out_unit=normalize_unit(text("out_unit")),
        flags=_flags(fields),
        qty=qty,
        date_from=date_from,
        date_to=date_to,
        balance=balance,
        balance_text=balance_text or "0",
        keeper=_signoff(fields, "keeper", record_id),
        user=_signoff(fields, "user", record_id),
        picker=_signoff(fields, "picker", record_id),
    )


def _group(month: str, members: list[_Row]) -> BalanceGroup:
    """同批次同月份的行 → 一个批次组；组头信息取「首行」，组内按「组内序」排。"""
    members.sort(key=lambda row: (row.line_seq == "", row.line_seq))
    head = next((row for row in members if row.first), members[0])
    lines = tuple(
        BalanceLine(
            dept=row.dept,
            qty=row.qty,
            date_from=row.date_from,
            date_to=row.date_to,
            balance=row.balance_text,
            user_sign=row.user,
            picker_sign=row.picker,
        )
        for row in members
    )
    unit = head.unit
    if unit in (SLASH, ""):
        # 入库表里找不到这批：退用第一条有出库的行的出库单位
        unit = next((row.out_unit for row in members if row.qty is not None), "")
    return BalanceGroup(
        month=month,
        cert=head.cert,
        cert_display=head.cert_display,
        batch=head.batch,
        name=head.name,
        display_name=head.display_name,
        grade=head.grade,
        unit=unit,
        has_inbound=head.has_inbound,
        inbound_qty=head.inbound_qty,
        inbound_date=head.inbound_date,
        opening=head.opening_text,
        lines=lines,
        closing=lines[-1].balance,
        negative=(head.opening is not None and head.opening < 0)
        or any(row.balance is not None and row.balance < 0 for row in members),
        # 仓管员签名是整批入库签一次：组内各行选的仓管员合并。首行排在最前——仓管员在
        # 首行也被选了时，TA 的直达链接指向首行（带入库信息的那行）
        keeper_sign=_merge_signoffs(
            [head.keeper, *(row.keeper for row in members if row is not head)]
        ),
    )


def read_balance(
    items: Iterable[dict[str, Any]],
    start_date: date,
    end_date: date,
    materials: Collection[str],
) -> BalanceRead:
    """飞书月度平衡表的全部记录 → 时间段对应月份的批次组。

    ``materials`` 为易制毒物料清单（以飞书「物料名称」列为准），清单外的不取。
    表里自带数据标记（重复 / 缺行 / 多余）的行照常读入，逐条记进 ``flagged`` 供页面提示。
    """
    months = period_months(start_date, end_date)
    wanted = set(months)
    rows = [
        row
        for row in map(_row, items)
        if row is not None and row.month in wanted and (not materials or row.name in materials)
    ]
    grouped: dict[tuple[str, str], list[_Row]] = {}
    for row in rows:
        grouped.setdefault((row.month, row.key), []).append(row)

    flagged: list[str] = []
    ordered: list[tuple[tuple[str, bool, str], BalanceGroup]] = []
    for (month, _key), members in grouped.items():
        flagged.extend(
            f"{month} {row.name} {row.key} {row.dept or '∅'}：{flag}"
            for row in members
            for flag in row.flags
        )
        # 「序」是按批次算的，同组各行相同；空「序」排在最后
        seq = members[0].seq
        ordered.append(((month, seq == "", seq), _group(month, members)))
    # 稳定排序：「序」相同的批次保持表里的先后
    ordered.sort(key=lambda entry: entry[0])
    return BalanceRead(
        months=months,
        groups=tuple(group for _, group in ordered),
        flagged=tuple(flagged),
    )
