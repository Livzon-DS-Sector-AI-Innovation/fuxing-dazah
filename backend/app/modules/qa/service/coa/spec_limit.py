"""COA 结果是否超出标准限度（后端版，口径对齐前端 coaSpecLimit.ts）。

出具登记页的越界提醒一直是前端读时现算的纯函数；扫描件校验要在服务端出
结论，同一套规则在后端复刻一份。两边必须同步改：
- 限度：项目的 spec_min / spec_max 优先，都没填时回退解析标准原文。
- 结果：数值直接比；文字结果只认「可选比较符 + 数字 + 可选单位」。
- 边界值算合格；带比较符的结果只知一边，证明不了在限内记「可能超限」。
- 结果自带单位且与项目单位对不上（ppm 对 %）不判，避免按错口径误报。
- 判定词、描述性文字一律不判（返回 None）。
"""

from __future__ import annotations

import math
import re
import unicodedata
from dataclasses import dataclass
from typing import Any

SIDE_ABOVE = "above"
SIDE_BELOW = "below"
CERTAINTY_DEFINITE = "definite"
CERTAINTY_POSSIBLE = "possible"

# 与 docx_parse._UNIT_TAIL 同一张表：数字后面只认这些单位尾缀
_UNIT_TAIL = (
    r"%|ppm|ppb|µg/mg|μg/mg|ug/mg|eu/mg|cfu/g|cfu/ml|eu/ml|"
    r"kg|mg|g|ml|l|cfu|eu|μm|um|nm|℃|°c"
)
_NUMBER = r"[+-]?(?:\d+\.?\d*|\.\d+)(?:e[+-]?\d+)?"
# 「数字 + 可选单位」：捕获组依次是 数字、单位
_NUMBER_GROUP = "(" + _NUMBER + ")(?:(" + _UNIT_TAIL + "))?"
_FLAGS = re.I | re.ASCII
_NUMBER_RE = re.compile(_NUMBER)
# 全角比较符经 NFKC 归一成半角（＜ → <、＝ → =）；≤ ≧ 一类不是兼容字符，原样列出
_RESULT_RE = re.compile("^(<=?|≤|≦|>=?|≥|≧|=)?" + _NUMBER_GROUP + "$", _FLAGS)
_BOUND_RE = re.compile("^" + _NUMBER_GROUP + "$", _FLAGS)
# 标准原文的区间写法：A～B / A—B / A至B；A-B 只在两侧都无符号时才算区间
_RANGE_WORD_RE = re.compile(
    "^" + _NUMBER_GROUP + "[~～至—–]" + _NUMBER_GROUP + "$", _FLAGS
)
# 与 frontend coaSpecLimit.ts 的同名正则同分组：1/3 是两端的数字（带单位时整段），2/4 是单位
_RANGE_DASH_RE = re.compile(
    r"^(\d+(?:\.\d+)?(?:(" + _UNIT_TAIL + r"))?)-"
    r"(\d+(?:\.\d+)?(?:(" + _UNIT_TAIL + r"))?)$",
    _FLAGS,
)


@dataclass(frozen=True)
class SpecLimit:
    """项目可判的数值限度；至少一边有值。"""

    min: float | None
    max: float | None


@dataclass(frozen=True)
class LimitHit:
    """一次越界：越的哪一边、确定还是可能、被越过的限值、结果的显示文字。"""

    side: str
    certainty: str
    bound: float
    display: str


@dataclass(frozen=True)
class ParsedResult:
    op: str | None  # '<' / '>' / None
    value: float
    unit: str | None


def _nfkc(text: str) -> str:
    return unicodedata.normalize("NFKC", text)


def _fmt_number(value: float) -> str:
    """5.0 显示成 5、0.22 显示成 0.22（与前端 String(number) 一致）。"""
    return str(int(value)) if value == int(value) else str(value)


def _to_number(text: str | None) -> float | None:
    if text is None or not _NUMBER_RE.fullmatch(text):
        return None
    value = float(text)
    return value if math.isfinite(value) else None


def _bound_limit(minimum: float | None, maximum: float | None) -> SpecLimit | None:
    if minimum is None and maximum is None:
        return None
    if minimum is not None and maximum is not None and minimum > maximum:
        return None
    return SpecLimit(minimum, maximum)


def parse_spec_text(text: str | None) -> SpecLimit | None:
    """标准原文里的数值限：≤/＜X → 上限，≥/＞X → 下限，A～B → 区间。

    解析不干净（「不得超过3个」「≤Y2 or GY2」）返回 None。
    """
    if not text:
        return None
    s = re.sub(r"\s+", "", _nfkc(text).lower())
    m = re.fullmatch(r"[<≤](.+)", s)
    if m:
        bound = _BOUND_RE.fullmatch(m.group(1))
        return _bound_limit(None, _to_number(bound.group(1)) if bound else None)
    m = re.fullmatch(r"[>≥](.+)", s)
    if m:
        bound = _BOUND_RE.fullmatch(m.group(1))
        return _bound_limit(_to_number(bound.group(1)) if bound else None, None)
    m = _RANGE_WORD_RE.fullmatch(s) or _RANGE_DASH_RE.fullmatch(s)
    if m:
        return _bound_limit(_to_number(m.group(1)), _to_number(m.group(3)))
    return None


def spec_limit_of(item: Any) -> SpecLimit | None:
    """项目的标准限度：下限/上限字段优先；两者都没填时回退解析标准原文。"""
    minimum, maximum = item.spec_min, item.spec_max
    if minimum is not None or maximum is not None:
        return _bound_limit(minimum, maximum)
    return parse_spec_text(item.spec_text)


def parse_result(num: float | None, text: str | None) -> ParsedResult | None:
    """结果 → 数值。数值结果直接取；文字结果只认「可选比较符 + 数字 + 可选单位」。"""
    if num is not None:
        return ParsedResult(None, num, None)
    if not text or not text.strip():
        return None
    m = _RESULT_RE.fullmatch(_nfkc(text.strip()))
    value = _to_number(m.group(2)) if m else None
    if not m or value is None:
        return None
    # ≤ ≦ 与 ＜ 都算「不大于」，＞ ≥ ≧ 都算「不小于」：边界值本就按合格算
    op = None
    if m.group(1) and m.group(1) != "=":
        op = "<" if m.group(1)[0] in "<≤≦" else ">"
    return ParsedResult(op, value, m.group(3))


def _unit_key(unit: str | None) -> str | None:
    """单位的比对键（只用于比较，不用于显示）：µ/μ → u、% 记作 pct、去掉符号。"""
    if not unit:
        return None
    key = _nfkc(unit).lower().replace("μ", "u").replace("%", "pct")
    key = re.sub(r"[^a-z0-9]", "", key)
    return key or None


def same_unit(left: str | None, right: str | None) -> bool:
    """两个单位是否同口径；任一方没有单位时视为可比（不因缺单位而拒判）。"""
    a, b = _unit_key(left), _unit_key(right)
    return not (a and b) or a == b


def with_unit(number: str, unit: str | None) -> str:
    if not unit:
        return number
    return f"{number}%" if unit == "%" else f"{number} {unit}"


def check_spec_limit(
    limit: SpecLimit, num: float | None, text: str | None, unit: str | None = None
) -> LimitHit | None:
    """结果是否超出限度；没超或判不了返回 None。

    带比较符的结果只知一边：实际值 < X 时，X 不超过上限就在限内，X 超过上限
    只能记「可能超限」（证明不了在限内），X 不高于下限则一定低于下限。＞X 对称。
    """
    parsed = parse_result(num, text)
    if parsed is None:
        return None
    if not same_unit(parsed.unit, unit):
        return None
    display = _with_number_or_text(num, text, unit)
    minimum, maximum = limit.min, limit.max
    op, v = parsed.op, parsed.value

    def hit(side: str, certainty: str, bound: float) -> LimitHit:
        return LimitHit(side, certainty, bound, display)

    if op == "<":
        if minimum is not None and v <= minimum:
            return hit(SIDE_BELOW, CERTAINTY_DEFINITE, minimum)
        if maximum is not None and v > maximum:
            return hit(SIDE_ABOVE, CERTAINTY_POSSIBLE, maximum)
        if minimum is not None:
            return hit(SIDE_BELOW, CERTAINTY_POSSIBLE, minimum)
        return None
    if op == ">":
        if maximum is not None and v >= maximum:
            return hit(SIDE_ABOVE, CERTAINTY_DEFINITE, maximum)
        if minimum is not None and v < minimum:
            return hit(SIDE_BELOW, CERTAINTY_POSSIBLE, minimum)
        if maximum is not None:
            return hit(SIDE_ABOVE, CERTAINTY_POSSIBLE, maximum)
        return None
    if maximum is not None and v > maximum:
        return hit(SIDE_ABOVE, CERTAINTY_DEFINITE, maximum)
    if minimum is not None and v < minimum:
        return hit(SIDE_BELOW, CERTAINTY_DEFINITE, minimum)
    return None


def _with_number_or_text(num: float | None, text: str | None, unit: str | None) -> str:
    """结果的显示文字：数值结果补项目单位，带比较符/单位的结果保留原文。"""
    if num is not None:
        return with_unit(_fmt_number(num), unit)
    return (text or "").strip()


def format_bound(bound: float, spec_text: str | None, unit: str | None) -> str:
    """限值的显示：优先沿用标准原文里的写法（3.0 而不是 3），再补项目单位。"""
    literal = None
    if spec_text:
        literal = next(
            (
                text
                for text in re.findall(r"\d+(?:\.\d+)?", _nfkc(spec_text))
                if float(text) == bound
            ),
            None,
        )
    return with_unit(literal if literal is not None else _fmt_number(bound), unit)


def limit_hit_message(
    hit: LimitHit,
    *,
    display: str | None = None,
    spec_text: str | None = None,
    unit: str | None = None,
) -> str:
    """越界的说明文字：「结果 3.5%，高于上限 3.0%（标准 ≤3.0%）」。

    display 缺省用判定时的显示文字；调用方有结果原文时传原文（扫描件上印的
    就是「0.22%」）。可能超限的再补一句为什么不下结论。
    """
    toward = "高于" if hit.side == SIDE_ABOVE else "低于"
    edge = "上限" if hit.side == SIDE_ABOVE else "下限"
    spec = f"（标准 {spec_text}）" if spec_text else ""
    message = (
        f"结果 {display if display is not None else hit.display}，"
        f"{toward}{edge} {format_bound(hit.bound, spec_text, unit)}{spec}"
    )
    if hit.certainty == CERTAINTY_POSSIBLE:
        return f"{message}；结果带比较符，无法确认在限度内"
    return message
