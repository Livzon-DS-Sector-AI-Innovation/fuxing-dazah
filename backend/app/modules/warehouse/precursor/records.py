"""飞书入库/出库记录归一化（易制毒三表取数层）。

飞书多维表的字段值形态不统一（文本/单选为字符串，公式列返回文本片段数组，
数值列可能回字符串，日期为毫秒时间戳），本模块统一收敛为
:class:`MovementRecord`，并按「月度平衡表实验」表的口径清洗证号/批号：

- 证号优先取公式列「证号」（已剔除非字母数字并校验 ``G+14 位数字``，且遵循
  「指定证号」的人工指定），为空再回退手填的「备案证号」做同样清洗；
- 批号优先取公式列「批号」（已截掉 ``(W)`` 后缀），为空再回退「物料批号」。
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any, Literal

from app.core.time import APP_TZ

Direction = Literal["inbound", "outbound"]

# 字段名以飞书「入库表」「出库表」两张数据表为准（两表同名字段含义一致）。
INBOUND_FIELDS: dict[str, str] = {
    "cert": "证号",
    "cert_fallback": "备案证号",
    "batch": "批号",
    "batch_fallback": "物料批号",
    "name": "物料名称",
    "grade": "级别",
    "qty": "数量",
    "unit": "单位",
    "date": "入库日期",
    "doc_no": "购货单据号",
    "supplier": "供应商",
}
OUTBOUND_FIELDS: dict[str, str] = {
    **INBOUND_FIELDS,
    "date": "出库日期",
    "dept": "领料部门",
}

# 证号形态：与飞书「证号」公式列同一口径（REGEXREPLACE 去非字母数字后 ^G[0-9]{14}$）。
_CERT_PATTERN = re.compile(r"^G\d{14}$")
_CERT_NON_ALNUM = re.compile(r"[^A-Za-z0-9]")
# 飞书公式列用英文逗号拼接多值；中英文逗号/分号都视为「对应多个证号」。
_MULTI_CERT_SEPARATORS = (",", "，", ";", "；")

ISSUE_MISSING_CERT = "missing_cert"
ISSUE_MULTI_CERT = "multi_cert"
ISSUE_INVALID_CERT = "invalid_cert"
ISSUE_MISSING_DATE = "missing_date"
ISSUE_INVALID_QTY = "invalid_qty"


@dataclass(frozen=True)
class MovementRecord:
    """归一化后的一条入库/出库记录。

    ``issues`` 非空表示该记录无法归入某个备案证号批次（缺证号/多证号/缺日期/
    数量非法），三表计算时剔除并在页面上提示条数。
    """

    direction: Direction
    record_id: str
    cert: str
    batch: str
    name: str
    grade: str
    qty: Decimal
    unit: str
    day: date | None
    dept: str
    supplier: str
    doc_no: str
    issues: tuple[str, ...]

    @property
    def batch_key(self) -> tuple[str, str]:
        """批次 = 证号|批号（月度平衡表的分组键）。"""
        return (self.cert, self.batch)


def text_of(value: Any) -> str:
    """飞书字段值 → 去空白文本（文本片段数组按出现顺序拼接）。"""
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, bool):
        return str(value)
    if isinstance(value, int):
        return str(value)
    if isinstance(value, (float, Decimal)):
        return format(value, "f")
    if isinstance(value, dict):
        return text_of(value.get("text") or value.get("name") or value.get("value"))
    if isinstance(value, (list, tuple)):
        return "".join(text_of(item) for item in value)
    return str(value).strip()


def normalize_cert(raw: str) -> tuple[str, str | None]:
    """清洗备案证号 → ``(证号, 问题码)``；合法时问题码为 None。

    合法口径与飞书「证号」公式一致：去掉 ``*``、尾点、空白等非字母数字后须为
    ``G+14 位数字``（字母不区分大小写）。含分隔符视为对应多个证号。
    """
    text = raw.strip()
    if not text:
        return "", ISSUE_MISSING_CERT
    if any(sep in text for sep in _MULTI_CERT_SEPARATORS):
        return "", ISSUE_MULTI_CERT
    cleaned = _CERT_NON_ALNUM.sub("", text).upper()
    if not _CERT_PATTERN.fullmatch(cleaned):
        return "", ISSUE_INVALID_CERT
    return cleaned, None


def normalize_unit(raw: str) -> str:
    """单位去空白、全角字母数字转半角（``Ｌ``→``L``、``ｇ``→``g``），「升」统一为 ``L``。"""
    unit = unicodedata.normalize("NFKC", raw).strip()
    return "L" if unit == "升" else unit


def to_decimal(value: Any) -> Decimal | None:
    """数量 → Decimal；空值/非数值/非有限值返回 None。"""
    text = text_of(value)
    if not text:
        return None
    try:
        number = Decimal(text)
    except InvalidOperation:
        return None
    return number if number.is_finite() else None


def to_datetime(value: Any) -> datetime | None:
    """时间 → 北京时间；支持毫秒/秒时间戳、ISO 字符串、date/datetime，认不出返回 None。"""
    if value is None or value == "" or isinstance(value, bool):
        return None
    if isinstance(value, datetime):
        return (value if value.tzinfo else value.replace(tzinfo=APP_TZ)).astimezone(APP_TZ)
    if isinstance(value, date):
        return datetime(value.year, value.month, value.day, tzinfo=APP_TZ)
    if isinstance(value, (int, float, Decimal)):
        number = float(value)
    else:
        text = str(value).strip()
        if not text.isdigit():
            try:
                parsed = datetime.fromisoformat(text)
            except ValueError:
                return None
            return (parsed if parsed.tzinfo else parsed.replace(tzinfo=APP_TZ)).astimezone(APP_TZ)
        number = float(text)
    if number <= 0:
        return None
    if number < 1e11:  # 10 位 = 秒级时间戳
        number *= 1000
    return datetime.fromtimestamp(number / 1000, tz=UTC).astimezone(APP_TZ)


def to_date(value: Any) -> date | None:
    """日期 → 北京时间日期；支持毫秒/秒时间戳、ISO 字符串、date/datetime。"""
    moment = to_datetime(value)
    return None if moment is None else moment.date()


@dataclass(frozen=True)
class Person:
    """飞书「人员」列里的一个人。

    ``open_id`` 是读表所用应用（仓储机器人）作用域下的，可以直接用它给 TA 发消息；
    手填的文本列没有 id，为空串。
    """

    open_id: str
    name: str


def persons_of(value: Any) -> tuple[Person, ...]:
    """飞书「人员」列 → 人员元组（保持先后、去重）。

    人员列的值是 ``[{"id": "ou_…", "name": "张三", "en_name": …}]``，没有 name 的退用
    en_name / id；手填的文本列（一个字符串）当作一个没有 open_id 的人。空值 → 空元组。

    人员是公式从别的表带出来的时候（平衡表的人员列跟着出入库表走），接口给的是
    ``{"users": [{"id": "ou_…", "name": "张三", "enName": …}]}``：同样读出这些人。
    """
    if isinstance(value, dict):
        value = value.get("users")
    items: tuple[Any, ...] = tuple(value) if isinstance(value, (list, tuple)) else (value,)
    persons: list[Person] = []
    seen: set[str] = set()
    for item in items:
        if isinstance(item, dict):
            open_id = text_of(item.get("id"))
            name = text_of(item.get("name") or item.get("en_name") or item.get("enName")) or open_id
        else:
            open_id, name = "", text_of(item)
        key = open_id or name
        if name and key not in seen:
            seen.add(key)
            persons.append(Person(open_id=open_id, name=name))
    return tuple(persons)


def names_of(value: Any) -> tuple[str, ...]:
    """飞书「人员」列 → 姓名元组（保持先后、去重，见 :func:`persons_of`）。"""
    return tuple(person.name for person in persons_of(value))


def _resolve_cert(fields: dict[str, Any]) -> tuple[str, str | None]:
    """证号取值：公式列优先，回退手填列；两者都不合法时给出问题码。"""
    cert, issue = normalize_cert(text_of(fields.get(INBOUND_FIELDS["cert"])))
    if cert:
        return cert, None
    fallback_cert, fallback_issue = normalize_cert(
        text_of(fields.get(INBOUND_FIELDS["cert_fallback"]))
    )
    if fallback_cert:
        return fallback_cert, None
    return "", fallback_issue if issue == ISSUE_MISSING_CERT else issue


def parse_record(item: dict[str, Any], direction: Direction) -> MovementRecord:
    """飞书记录 ``{"record_id", "fields"}`` → :class:`MovementRecord`。"""
    field_names = INBOUND_FIELDS if direction == "inbound" else OUTBOUND_FIELDS
    fields = item.get("fields") or {}
    issues: list[str] = []

    cert, cert_issue = _resolve_cert(fields)
    if cert_issue:
        issues.append(cert_issue)
    qty = to_decimal(fields.get(field_names["qty"]))
    if qty is None:
        issues.append(ISSUE_INVALID_QTY)
        qty = Decimal(0)
    day = to_date(fields.get(field_names["date"]))
    if day is None:
        issues.append(ISSUE_MISSING_DATE)

    return MovementRecord(
        direction=direction,
        record_id=text_of(item.get("record_id")),
        cert=cert,
        batch=text_of(fields.get(field_names["batch"]))
        or text_of(fields.get(field_names["batch_fallback"])),
        name=text_of(fields.get(field_names["name"])),
        grade=text_of(fields.get(field_names["grade"])),
        qty=qty,
        unit=normalize_unit(text_of(fields.get(field_names["unit"]))),
        day=day,
        dept=text_of(fields.get(field_names.get("dept", ""))),
        supplier=text_of(fields.get(field_names["supplier"])),
        doc_no=text_of(fields.get(field_names["doc_no"])),
        issues=tuple(issues),
    )
