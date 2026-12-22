"""峰表切格：只依赖页面上的「词」和「表格线」，把 PDF 里带框线的峰结果表切成二维文本。

不按「同一行文字」定位表头——Empower 导出的表头各格基线不齐（两行格和垂直居中的单行格混排），
所以先用表头里的「保留时间」做锚点找到表，再把锚点所在行到第一条数据行之间的内容当表头。
"""

from __future__ import annotations

import io
import re
import unicodedata
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field, replace
from typing import Any

import pdfplumber

Word = dict[str, Any]
"""pdfplumber extract_words() 的一项：text / x0 / x1 / top / bottom。"""

Edge = dict[str, Any]
"""pdfplumber 页面表格线的一项：orientation（v / h）/ x0 / x1 / top / bottom。"""

Line = dict[str, Any]
"""group_lines() 聚出的一行：yc（竖直中心）+ words（按 x 排序）。"""

Char = dict[str, Any]
"""pdfplumber 页面字符的一项（page.chars）：text / x0 / x1 / top / bottom。"""

SAMPLE_NAME_RE = re.compile(r"^(?:样品名称|样本名称)\s*[:：]?$")
ACQUIRED_RE = re.compile(r"^采集时间\s*[:：]?$")
NUMBER_RE = re.compile(r"^[+-]?(?:\d+(?:,\d{3})*(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?$")
UNIT_RE = re.compile(r"[(（][^()（）]*[)）]")
TOTALS_KEYWORDS = frozenset({"sum", "total", "合计", "总和", "总计"})
SEAM_MARGIN = 0.25  # 两格文字接缝处的间隙，要比词内的字间距至少宽这么多才切开（见 _seam_gap）
INTEGER_RE = re.compile(r"\d+(?:,\d{3})*")
DECIMAL_RE = re.compile(r"\d+(?:,\d{3})*\.\d+")
LEADING_ZERO_RE = re.compile(r"0\d")


class ParseError(Exception):
    """某份 PDF（或其中某张表）解析失败，原因会原样带回给页面。"""


# ─── 文本与数字 ───
def squash(text: str | None) -> str:
    """去掉所有空白，用来比对表头和峰名（「% 面积」=「%面积」）。"""
    return re.sub(r"\s+", "", text or "")


def name_key(name: str) -> str:
    """峰名的比对键：不分大小写、空格和标点，全角半角算同一个字。「Impurity L」「impurity L」「IMPURITY-L」是同一个键。

    只统一写法，不做翻译：中文报告里的「杂质A」和英文报告里的「Impurity A」不是同一个杂质，不能并。
    只有标点的峰名分不出写法，原样返回。
    """
    text = unicodedata.normalize("NFKC", name or "").casefold()
    return "".join(ch for ch in text if ch.isalnum()) or squash(name)


def strip_unit(text: str) -> str:
    """去掉表头里的单位括注：「保留时间(分钟)」→「保留时间」。"""
    return UNIT_RE.sub("", text)


def to_number(text: str) -> float | None:
    """把单元格文本转成数字；空、横线、n/a 之类返回 None。"""
    t = text.strip()
    if not NUMBER_RE.fullmatch(t):
        return None
    return float(t.replace(",", ""))


def decimals_of(text: str) -> int:
    """数字原文带几位小数，用来让 Excel 的显示位数和报告一致。"""
    t = text.strip()
    return len(t.split(".", 1)[1]) if "." in t else 0


def is_peak_no(text: str) -> bool:
    """单元格是不是峰号（纯数字）。"""
    return bool(re.fullmatch(r"\d+", squash(text)))


def is_totals_row(text: str) -> bool:
    """单元格是不是合计行的标记（Sum / Total / 合计）。"""
    return squash(text).lower() in TOTALS_KEYWORDS


# ─── 切格 ───
def group_lines(words: Iterable[Word], tol: float = 3.0) -> list[Line]:
    """按竖直中心把词聚成文本行；每行的词按 x 排序。"""
    lines: list[Line] = []
    for w in sorted(words, key=lambda w: ((float(w["top"]) + float(w["bottom"])) / 2, float(w["x0"]))):
        yc = (float(w["top"]) + float(w["bottom"])) / 2
        if lines and yc - float(lines[-1]["yc"]) <= tol:
            lines[-1]["words"].append(w)
        else:
            lines.append({"yc": yc, "words": [w]})
    for ln in lines:
        ln["words"].sort(key=lambda w: float(w["x0"]))
    return lines


def field_value(line: Line, label_re: re.Pattern[str]) -> str | None:
    """取「字段: 值」的值：字段名之后、下一个「xxx:」之前的词。"""
    words: list[Word] = line["words"]
    for i, w in enumerate(words):
        if not label_re.match(str(w["text"]).strip()):
            continue
        j = i + 1
        if j < len(words) and str(words[j]["text"]).strip() in (":", "："):
            j += 1
        values = []
        while j < len(words) and not re.search(r"[:：]$", str(words[j]["text"]).strip()):
            values.append(str(words[j]["text"]).strip())
            j += 1
        return " ".join(values) or None
    return None


def cell_text(words: Iterable[Word]) -> str:
    """把一个格子里的词拼成文本：同一行用空格连，多行直接接上。"""
    rows: list[list[Any]] = []
    for w in sorted(words, key=lambda w: (float(w["top"]), float(w["x0"]))):
        if rows and abs(float(w["top"]) - float(rows[-1][0])) <= 2.5:
            rows[-1][1].append(w)
        else:
            rows.append([w["top"], [w]])
    return "".join(
        " ".join(str(x["text"]) for x in sorted(pieces, key=lambda x: float(x["x0"])))
        for _, pieces in rows
    ).strip()


def home_cell(word: Word, xs: Sequence[float]) -> int:
    """词大部分落在哪一列：和格子重叠最宽的那一列。"""
    x0, x1 = float(word["x0"]), float(word["x1"])
    return max(range(len(xs) - 1), key=lambda i: min(x1, xs[i + 1]) - max(x0, xs[i]))


def assign_cells(row_words: Iterable[Word], xs: Sequence[float]) -> list[str]:
    """按词与各列的重叠宽度把词放进格子（峰名溢出格子也不会被切碎）。"""
    cells: list[list[Word]] = [[] for _ in range(len(xs) - 1)]
    for w in row_words:
        cells[home_cell(w, xs)].append(w)
    return [cell_text(c) for c in cells]


def word_chars(word: Word, chars: Sequence[Char]) -> list[Char] | None:
    """pdfplumber 的一个词在页面上对应的字符（按 x 排序）；拼起来和词文对不上就返回 None。"""
    eps = 0.6
    x0, x1 = float(word["x0"]), float(word["x1"])
    top, bottom = float(word["top"]), float(word["bottom"])
    got = sorted(
        (
            c for c in chars
            if not str(c["text"]).isspace() and float(c["x0"]) >= x0 - eps and float(c["x1"]) <= x1 + eps
            and float(c["top"]) >= top - eps and float(c["bottom"]) <= bottom + eps
        ),
        key=lambda c: float(c["x0"]),
    )
    return got if "".join(str(c["text"]) for c in got) == str(word["text"]) else None


def _seam_gap(cs: Sequence[Char], start: int, end: int) -> float | None:
    """cs[end] 和 cs[end+1] 之间是不是两段文字的接缝；是就返回这个间隙，不是返回 None。

    词内部的字间距是均匀的；接缝处两段文字各自的排版起点不同，间隙通常更宽。拿 cs[start..end] 内部最宽的
    字间距做参照（这部分只有一个字符时，拿右边部分头两个字符的间距），间隙比参照宽出 SEAM_MARGIN 以上才算接缝。
    两边都只有一个字符时没有参照，不算——没有证据说明它是两段文字。
    """
    gap = float(cs[end + 1]["x0"]) - float(cs[end]["x1"])
    reference = max((float(cs[i + 1]["x0"]) - float(cs[i]["x1"]) for i in range(start, end)), default=None)
    if reference is None:
        if end + 2 >= len(cs):
            return None
        reference = float(cs[end + 2]["x0"]) - float(cs[end + 1]["x1"])
    return gap if gap > reference + SEAM_MARGIN else None


def _text(cs: Sequence[Char]) -> str:
    """一串字符拼成的文本。"""
    return "".join(str(c["text"]) for c in cs)


def _two_numbers(left: str, right: str) -> bool:
    """粘连处两边是不是「左边的数 + 带小数点的数」：面积列印整数、% 面积列印两位小数，这两列粘住时就是这个形态。

    两个数各带小数点也认（一个数不会有两个小数点）。右边以 0 开头的写法不算——报告里的数不带前导零，
    这是把 7269604100.00 切成 72696041 和 00.00 的切法。左边带小数点、右边是整数的也不算：那更像一个
    太长的小数溢到了邻格，被从小数点后面劈开。
    """
    left_ok = bool(INTEGER_RE.fullmatch(left) or DECIMAL_RE.fullmatch(left))
    return left_ok and bool(DECIMAL_RE.fullmatch(right)) and not LEADING_ZERO_RE.match(right)


CENTRE_TOLERANCE = 0.75  # 表头文字在自己格子里左右留白相差不超过这么多，就认为它是居中的


def _cut_at(cs: Sequence[Char], last: int, x: float, cell_left: float, header: bool) -> int | None:
    """词越过竖线 x 时该在哪个字符边界切开（返回最后一个属于左边的字符下标）；看不出是两段文字返回 None。

    只看 last 之后的字符（start 之后是这个词还没切过的部分）。竖线右边得有字符起头才算——只是末尾一个字
    压在线上的，是一个太长的词溢到了空的邻格，不是两段文字。
    表头：Empower 的表头文字在自己的格子里居中（cell_left 是左边线），切完后左边这部分左右留白正好相等的切点
    最可信。没有这样的切点（标签比格子宽、「理论塔板数」微微出头）再取离竖线最近的：两格文字粘住时接缝
    可能落在线的任意一侧。左边标签短、留白比半个字宽还多时，离线最近的其实是右边标签里的某个字边界，
    所以候选一直看到词头，不能只在竖线旁边找。
    数据行：只看竖线两侧一个字宽以内的字符边界，离线近的先看，是不是接缝由内容判断（见 _seam_gap、_two_numbers）。
    """
    start = last + 1
    if not any(float(c["x0"]) >= x for c in cs[start + 1 :]):
        return None
    bounds = [(k, float(cs[k]["x1"])) for k in range(start, len(cs) - 1)]
    char_w = (float(cs[-1]["x1"]) - float(cs[0]["x0"])) / len(cs)
    if header and start == 0:
        centred = sorted(
            (abs(end - x), k) for k, end in bounds
            if end - x <= char_w and abs((float(cs[0]["x0"]) - cell_left) - (x - end)) <= CENTRE_TOLERANCE
        )
        if centred:
            return centred[0][1]
    near = sorted((abs(end - x), k) for k, end in bounds if abs(end - x) <= char_w)
    for _, k in near:
        if header or _seam_gap(cs, start, k) is not None or _two_numbers(_text(cs[start : k + 1]), _text(cs[k + 1 :])):
            return k
    return None


def split_glued(
    row_words: Iterable[Word], xs: Sequence[float], chars: Sequence[Char], keep: int | None = None,
    header: bool = False,
) -> list[Word]:
    """把和邻格文字粘成一个词的词按字符切开。

    相邻两格的文字有时首尾相接（表头「拖尾因子」「分离度」、合计行的面积和 % 面积），pdfplumber 把它们连成了一个词
    （7269604 和 100.00 连成 7269604100.00）；整词只能落进一格（重叠更宽的那格），另一格就成了空的。两种方向都要会切：
    - 词在自己格内起头、越过右边的竖线：在右竖线附近切（切点怎么定见 _cut_at）；
    - 词从左边的格子起头、大部分却落在本格（HAF25 报告表头「%面积」的「面积」和右边的「分离度」首尾相接、
      整词落进「分离度」格就是这种）：在本格左竖线附近切。线左边要先放得下一个整字——只是字头压线的
      （标签比格子宽、往左溢了一点）不是一个左标签粘在这里，不切。
    是不是两段文字，表头和数据行分开判断：
    - 表头（header）的词都是在自己格里的短标签，越过线就是和邻格粘住了；
    - 数据行要么接缝处的间隙明显比词内字距宽（见 _seam_gap），要么切出来是「整数 + 小数」两个数（见 _two_numbers）；
      纯整数越过线是数字太长、溢到了空的邻格（78997218 被劈成 7899721 和 8，主峰面积会少一位），不切。
    落在峰名列（keep）里的词不切，起头在峰名列、身子落到右邻格的也不切：峰名太长溢出格子的是一个整词，
    切了反而读不出名字。
    chars 是这一页的字符；合成数据没有字符，词原样返回。
    """
    out: list[Word] = []
    for w in row_words:
        parts: list[Word] = [w]
        if chars:
            home = home_cell(w, xs)
            begin = max((i for i in range(len(xs) - 1) if xs[i] <= float(w["x0"])), default=0)  # 词起头所在的格
            if home != keep and begin != keep:
                if begin == home:
                    crossable = float(w["x0"]) >= xs[home] + 1.0
                    cell_left, lines = xs[home], xs[home + 1 : -1]
                else:
                    char_w = (float(w["x1"]) - float(w["x0"])) / max(len(w["text"]), 1)
                    crossable = (float(w["x0"]) >= xs[begin] + 1.0
                                 and xs[begin + 1] - float(w["x0"]) >= char_w)
                    cell_left, lines = xs[begin], xs[begin + 1 : -1]
                if crossable:
                    cs = word_chars(w, chars) or []
                    cuts: list[int] = []
                    last = -1
                    for x in lines:  # 词起头之后遇到的第一条竖线以及更右的竖线
                        k = _cut_at(cs, last, x, cell_left, header)
                        if k is None:
                            break  # 没越过这条竖线，或者看不出是两段文字
                        cuts.append(k)
                        last = k
                    if cuts:
                        parts, a = [], 0
                        for k in cuts + [len(cs) - 1]:
                            part = cs[a : k + 1]
                            parts.append({
                                "text": _text(part),
                                "x0": part[0]["x0"], "x1": part[-1]["x1"],
                                "top": w["top"], "bottom": w["bottom"],
                            })
                            a = k + 1
        out.extend(parts)
    return out


def row_positions(edges: Iterable[Edge], top: float, bottom: float, left: float, right: float) -> list[float]:
    """表格横线的 y 位置：只认贯穿整张表的线（被竖线切成几段也算）。"""
    groups: dict[float, list[tuple[float, float]]] = {}
    for e in edges:
        if e["orientation"] != "h":
            continue
        y = float(e["top"])
        if not top - 1.5 <= y <= bottom + 1.5 or float(e["x1"]) <= left or float(e["x0"]) >= right:
            continue
        key = next((k for k in groups if abs(k - y) <= 1.5), y)
        groups.setdefault(key, []).append((max(float(e["x0"]), left), min(float(e["x1"]), right)))
    out = []
    for y, segs in groups.items():
        covered, cur = 0.0, left
        for a, b in sorted(segs):
            if b > cur:
                covered += b - max(a, cur)
                cur = b
        if covered >= 0.85 * (right - left):
            out.append(y)
    return sorted(out)


def column_role(label: str, idx: int) -> str:
    """按表头文字判断一列是什么（不看列的位置）；认不出的列原样带「col:」前缀。"""
    base = strip_unit(squash(label))
    up = base.upper()
    if "%" in base and ("面积" in base or "AREA" in up):
        return "pct"
    if "面积" in base or "AREA" in up:
        return "area"
    if up == "RRT" or "相对保留时间" in base:
        return "col:" + base
    if "保留时间" in base or "RETENTIONTIME" in up or up == "RT":
        return "rt"
    if "名称" in base or up.endswith("NAME"):
        return "name"
    if idx == 0 and (base == "" or re.fullmatch(r"峰号|#|NO\.?|PEAK|SEQ", up)):
        return "no"
    return "col:" + base


@dataclass
class Fragment:
    """一页上的一张峰表；跨页的长表会被拆成多段。"""

    page: int
    order: tuple[int, float]
    labels: list[str] = field(default_factory=list)
    rows: list[list[str]] = field(default_factory=list)
    context_id: int = 0
    label: str | None = None
    collected_at: str | None = None
    pages: list[int] = field(default_factory=list)
    bbox: tuple[float, float, float, float] | None = None  # 表格在页面上的位置 (左, 上, 右, 下)
    columns: tuple[float, ...] = ()  # 各列竖线的位置：续页的表头切出来和首页不完全一样时，靠它认出是同一张表
    unjoined: list[int] = field(default_factory=list)  # 行接着这段、却因为列对不上没并上来的峰表所在的页

    @property
    def layout(self) -> tuple[str, ...]:
        """各列的角色，用来判断两段表的列是否相同。"""
        return tuple(column_role(x, i) for i, x in enumerate(self.labels))

    @property
    def has_totals(self) -> bool:
        """这段表里有没有合计行。"""
        return any(is_totals_row(r[0]) for r in self.rows if r)


def line_extent(segments: Iterable[Edge], yc: float, gap: float = 1.5) -> tuple[float, float] | None:
    """一串共线的竖直线段里，从盖住 yc 的那几段出发，把首尾相接的段串成一条线，返回 (上端, 下端)。

    有些导出方式逐格描边，一条竖线被切成一行一段；不串起来就只能看到表头那一行。
    """
    spans = sorted((float(e["top"]), float(e["bottom"])) for e in segments)
    hit = [(a, b) for a, b in spans if a <= yc <= b]
    if not hit:
        return None
    lo, hi = min(a for a, _ in hit), max(b for _, b in hit)
    grew = True
    while grew:
        grew = False
        for a, b in spans:
            if (a >= lo and b <= hi) or a > hi + gap or b < lo - gap:
                continue  # 已包含在内，或者离当前范围还有空隙
            lo, hi = min(lo, a), max(hi, b)
            grew = True
    return lo, hi


def build_fragment(
    yc: float, words: Sequence[Word], edges: Sequence[Edge], page: int, chars: Sequence[Char] = ()
) -> Fragment:
    """按表格线切出 yc 所在的那张表。可能只是跨页表的一段。

    表头各格的基线经常不齐（两行格 vs 垂直居中的单行格），所以不按「同一行」找表头：
    先定位到锚点词所在的行带，再把它到第一条带数字的行之间的内容都当表头。
    chars 是这一页的字符，用来把和邻格文字粘连的词切开（见 split_glued）。
    """
    v = [e for e in edges if e["orientation"] == "v" and float(e["top"]) <= yc <= float(e["bottom"])]
    xs: list[float] = []
    for e in sorted(v, key=lambda e: float(e["x0"])):
        x = float(e["x0"])
        if not xs or x - xs[-1] > 1.5:
            xs.append(x)
    if len(xs) < 3:
        raise ParseError(f"第 {page} 页的峰表只有 {len(xs)} 条竖线，切不出列")
    upright = [e for e in edges if e["orientation"] == "v"]
    spans = [
        span
        for x in xs
        if (span := line_extent([e for e in upright if abs(float(e["x0"]) - x) <= 1.5], yc)) is not None
    ]
    if not spans:
        raise ParseError(f"第 {page} 页的峰表找不到贯穿表格的竖线")
    longest = max(b - a for a, b in spans)
    tall = [(a, b) for a, b in spans if b - a >= 0.5 * longest]
    top, bottom = min(a for a, _ in tall), max(b for _, b in tall)
    left, right = xs[0], xs[-1]
    ys = row_positions(edges, top, bottom, left, right)
    if len(ys) < 2:
        raise ParseError(f"第 {page} 页的峰表找不到贯穿表格的横线，切不出行")

    def center(w: Word) -> float:
        return (float(w["top"]) + float(w["bottom"])) / 2

    def middle(w: Word) -> float:
        return (float(w["x0"]) + float(w["x1"])) / 2

    inside = [w for w in words if top <= center(w) <= bottom and left <= middle(w) <= right]
    bands = list(zip(ys, ys[1:], strict=False))
    band_words = [[w for w in inside if y0 <= center(w) <= y1] for y0, y1 in bands]
    grid = [assign_cells(row, xs) for row in band_words]
    head = next((i for i, (y0, y1) in enumerate(bands) if y0 <= yc <= y1), None)
    if head is None:
        raise ParseError(f"第 {page} 页的峰表定位不到表头所在的行")
    first = next((i for i in range(head + 1, len(grid)) if any(to_number(c) is not None for c in grid[i])), None)
    if first is None:
        raise ParseError(f"第 {page} 页的峰表表头下没有数据行")
    labels = ["".join(grid[r][c] for r in range(head, first)) for c in range(len(xs) - 1)]
    if chars:
        # 先按没切开时的表头认出峰名列，再把粘连的词切开重新切格（峰名列的词不切）
        tags = [column_role(x, i) for i, x in enumerate(labels)]
        keep = tags.index("name") if "name" in tags else None
        grid = [
            assign_cells(split_glued(row, xs, chars, keep, header=i < first), xs) for i, row in enumerate(band_words)
        ]
        labels = ["".join(grid[r][c] for r in range(head, first)) for c in range(len(xs) - 1)]
    return Fragment(
        page=page,
        order=(page, yc),
        labels=labels,
        rows=grid[first:],
        bbox=(left, top, right, bottom),
        columns=tuple(xs),
    )


def rows_follow(prev: Fragment, frag: Fragment) -> bool:
    """frag 的行是不是接着 prev 往下排：峰号接着上一段；报告没有峰号时，上一段没有合计行才算。"""
    before = [int(r[0]) for r in prev.rows if r and is_peak_no(r[0])]
    after = [int(r[0]) for r in frag.rows if r and is_peak_no(r[0])]
    if before and after:
        return after[0] == before[-1] + 1
    return not prev.has_totals


def same_columns(prev: Fragment, frag: Fragment) -> bool:
    """两段表的列是不是相同的：表头各列的角色逐一相同。

    列线的位置相同、认得出的列（峰号 / 名称 / 保留时间 / 面积 / % 面积）也相同时同样算——续页的表头
    偶尔和邻格文字粘在一起，切出来和首页不完全一样；其余只报得出「col:」的列（拖尾因子之类，不取数）可以不同。
    并上来以后用的是首页的表头。
    """
    if prev.layout == frag.layout:
        return True
    if len(prev.columns) != len(frag.columns) or len(prev.columns) < 2:
        return False
    if any(abs(a - b) > 1.5 for a, b in zip(prev.columns, frag.columns, strict=True)):
        return False

    def known(roles: tuple[str, ...]) -> list[str | None]:
        return [None if role.startswith("col:") else role for role in roles]

    return known(prev.layout) == known(frag.layout)


def continues_table(prev: Fragment, frag: Fragment) -> bool:
    """判断 frag 是不是 prev 的跨页续表。

    同一个样品、同样的列，且峰号接着上一段（或报告没有峰号、上一段没有合计行）才算续表；
    峰号从 1 重新开始说明是另一张表（比如第二个通道）。
    """
    return frag.context_id == prev.context_id and same_columns(prev, frag) and rows_follow(prev, frag)


def merge_fragments(frags: Sequence[Fragment]) -> list[Fragment]:
    """把跨页的表段拼回整表（不改动传入的表段）。"""
    tables: list[Fragment] = []
    for frag in frags:
        if tables and continues_table(tables[-1], frag):
            tables[-1].rows.extend(frag.rows)
            tables[-1].pages.append(frag.page)
            continue
        if tables and frag.context_id == tables[-1].context_id and rows_follow(tables[-1], frag):
            # 行是接着上一张表的、列却对不上：记在上一张表上，它很可能缺了后面的峰
            tables[-1].unjoined.append(frag.page)
        tables.append(replace(frag, rows=[list(r) for r in frag.rows], pages=[frag.page], unjoined=[]))
    return tables


def extract_tables(data: bytes) -> list[Fragment]:
    """找出一份 PDF 里的全部峰表（跨页的表段已拼回整表，保留原始单元格文本）。

    峰表的锚点是表头里的「保留时间」，且表头里必须有「名称」列才算峰表。
    每张表记住它前面最近一段样品信息里的样品名称和采集时间。
    """
    frags: list[Fragment] = []
    ctx_id = 0
    ctx_label: str | None = None
    ctx_time: str | None = None
    with pdfplumber.open(io.BytesIO(data)) as pdf:
        for pno, page in enumerate(pdf.pages, 1):
            words = page.extract_words()
            events: list[tuple[float, str, str | None]] = []  # (竖直位置, 类型, 值)
            for ln in group_lines(words):
                yc = float(ln["yc"])
                label = field_value(ln, SAMPLE_NAME_RE)
                if label is not None:
                    events.append((yc, "label", label))
                when = field_value(ln, ACQUIRED_RE)
                if when is not None:
                    events.append((yc, "time", when))
                for w in ln["words"]:  # 表头各格基线不齐，所以逐词找锚点而不是按行找
                    t = squash(str(w["text"]))
                    if "保留时间" in t or t.upper() == "RT":
                        events.append(((float(w["top"]) + float(w["bottom"])) / 2, "header", None))
            for yc, kind, value in sorted(events, key=lambda e: e[0]):
                if kind == "label":
                    ctx_id += 1
                    ctx_label = value
                    ctx_time = None
                    continue
                if kind == "time":
                    ctx_time = value
                    continue
                try:
                    frag = build_fragment(yc, words, list(page.edges), pno, list(page.chars))
                except ParseError:
                    continue  # 这个「保留时间」不在带表格线的表里，不是峰表
                if not any(column_role(x, i) == "name" for i, x in enumerate(frag.labels)):
                    continue  # 峰表都有「名称」列；别的不带名称列的表不算
                if any(f.page == frag.page and f.bbox == frag.bbox for f in frags):
                    continue  # 同一张表有多个锚点词（比如还有一列「相对保留时间」）
                frag.context_id, frag.label, frag.collected_at = ctx_id, ctx_label, ctx_time
                frags.append(frag)
    tables = merge_fragments(frags)
    if not tables:
        raise ParseError("没有找到峰结果表（需要同时有「名称」「保留时间」表头和表格线）")
    return tables
