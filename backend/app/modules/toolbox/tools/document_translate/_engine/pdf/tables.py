"""PDF 表格结构：多列表抓取、单列有框表补回、跨页拼接、按实测坐标重建列网格。

PyMuPDF 的 find_tables() 能认出多列有框表，但有几处缺口：

  1. 只有 1 列的表格被它直接丢弃。法规文件里 Conditions / Documentation 清单就是整行
     合并的单列表，跨页后下一页顶部整段是单列续表。
  2. 逐页识别。跨页的表被切成互不相干的片段，被页边切断的行前后两半分落两页。
  3. 文字底下的白色底纹矩形、个别行里的多余竖线被当成表格线：拆出只有几磅宽的假列，
     或者把一格文字竖着切成几行、在同一格里套出一个重复的格子。
  4. 单元格文字按文字块的存放顺序拼接，清单编号这种独立文字块会混进句子中间。

这里只用 get_drawings() / get_text("words") 这类多年稳定的接口补这几处，不依赖 PyMuPDF
的内部实现。坐标一律是页面坐标（pt）。
"""
from __future__ import annotations

import re
from dataclasses import dataclass

# ── 几何容差（pt）──────────────────────────────────────────────────────────
_LINE_THICK = 3.0      # 线宽上限：更宽的是色块/图片框，不是表格线
_LINE_MIN = 3.0        # 更短的线段是线段交点处的补丁/杂点
_CLUSTER_TOL = 2.0     # 同一条线被拆成多段时端点的抖动
_JOIN_GAP = 4.0        # 共线线段的断口不超过此值视为同一条线（虚线、交接处）
_EDGE_TOL = 3.5        # "竖线落在横线端点上"的横向容差；上下两行"相接"的允许缝隙
_MIN_ROW_GAP = 3.0
_MAX_ROW_GAP = 400.0   # 更高的"行"里隔的是别的内容
_MIN_BOX_WIDTH = 100.0
_GRID_TOL = 2.5        # 单元格边界聚类容差
STITCH_TOL = 4.0       # 跨页拼接 / 单行框接回时左右外边界的允许偏差

_SENTENCE_END = ".;:?!。；：？！"
# 条目编号开头："5." "(1)" "2)" "c)" "(iv)" 以及各种项目符号
_LIST_START = re.compile(r"^(?:\(?\d{1,3}[.)]|\(?[a-z]{1,5}\)|[-–—•·▪‣])\s")


@dataclass
class Cell:
    x0: float
    x1: float
    text: str


@dataclass
class Row:
    y0: float
    y1: float
    cells: list[Cell]   # 按 x 排序
    page: int = 0       # 所在页（0-based）；跨页拼接后的表各行的页不同


@dataclass
class Table:
    """一页内的表格片段。跨页拼接后 rows 是整张表，page/y0/y1 指向最后一个片段。"""

    page: int           # 0-based 页号
    y0: float
    y1: float
    x0: float
    x1: float
    rows: list[Row]
    source: str = "grid"   # grid = PyMuPDF 认出的多列表；box = 线条几何补回的单列表


# ── 线段 ───────────────────────────────────────────────────────────────────


def axis_segments(page) -> tuple[list[tuple], list[tuple]]:
    """页内矢量图形 → 可见的轴对齐线段：横线 (y, x0, x1)、竖线 (x, y0, y1)，同一条线已合并成一段。

    细长的填充矩形是 Word 导出表格线的常态；描边的矩形是一个方框的四条边。又大又是纯
    填充的矩形是底纹，不产生线——否则逐行加底纹的正文段落会被当成一列有框表。白色填充的
    矩形（文字底下的高亮底色）整段忽略：它画出来看不见，PyMuPDF 却会把它的边当成表格线。
    """
    h, v = [], []
    for d in page.get_drawings():
        if _invisible(d.get("fill"), d.get("color")):
            continue
        stroked = d["type"] in ("s", "fs")
        for it in d["items"]:
            if it[0] in ("re", "qu"):
                q = it[1] if it[0] == "re" else it[1].rect
            elif it[0] == "l":
                _add_segment(it[1], it[2], h, v)
                continue
            elif it[0] == "c":     # 轴对齐的直线段有时以贝塞尔曲线存储，四个控制点共线
                _add_segment(it[1], it[4], h, v)
                continue
            else:
                continue
            if q.height <= _LINE_THICK and q.width >= _LINE_MIN:
                h.append(((q.y0 + q.y1) / 2, q.x0, q.x1))
            elif q.width <= _LINE_THICK and q.height >= _LINE_MIN:
                v.append(((q.x0 + q.x1) / 2, q.y0, q.y1))
            elif stroked and q.width >= _LINE_MIN and q.height >= _LINE_MIN:
                h += [(q.y0, q.x0, q.x1), (q.y1, q.x0, q.x1)]
                v += [(q.x0, q.y0, q.y1), (q.x1, q.y0, q.y1)]
    return _merge_collinear(h), _merge_collinear(v)


def _add_segment(p1, p2, h: list, v: list) -> None:
    """两端点近似水平/垂直、足够长的线段，记为横线 (y, x0, x1) 或竖线 (x, y0, y1)。"""
    if abs(p1.y - p2.y) <= _LINE_THICK and abs(p1.x - p2.x) >= _LINE_MIN:
        h.append(((p1.y + p2.y) / 2, min(p1.x, p2.x), max(p1.x, p2.x)))
    elif abs(p1.x - p2.x) <= _LINE_THICK and abs(p1.y - p2.y) >= _LINE_MIN:
        v.append(((p1.x + p2.x) / 2, min(p1.y, p2.y), max(p1.y, p2.y)))


def _invisible(fill, color) -> bool:
    """既没有可见描边、也没有可见填充（全是白）的图形。"""
    def white(rgb) -> bool:
        try:
            return rgb is not None and min(rgb) >= 0.95
        except TypeError:  # 非数值的颜色表示，按可见处理
            return False
    return (fill is None or white(fill)) and (color is None or white(color))


def _merge_collinear(segs: list[tuple]) -> list[tuple]:
    """同一条线被拆成多段（交点补丁、虚线）：按垂直坐标聚类，再合并共线区间。"""
    clusters: list[list] = []
    for s in sorted(segs):
        if clusters and s[0] - clusters[-1][0] <= _CLUSTER_TOL:
            clusters[-1][1].append(s)
        else:
            clusters.append([s[0], [s]])
    out = []
    for pos, group in clusters:
        spans: list[list] = []
        for a, b in sorted((s[1], s[2]) for s in group):
            if spans and a - spans[-1][1] <= _JOIN_GAP:
                spans[-1][1] = max(spans[-1][1], b)   # 断口很小：接上
            else:
                spans.append([a, b])
        out += [(pos, a, b) for a, b in spans]
    return out


def _has_border(v_lines: list[tuple], x: float, y0: float, y1: float) -> bool:
    """x 处是否有一根竖线把 y0~y1 这一行从上边线连到下边线（两端各留一点交接缝隙）。"""
    slack = min((y1 - y0) * 0.25, 6.0)
    return any(abs(vx - x) <= _EDGE_TOL and vy0 <= y0 + slack and vy1 >= y1 - slack
               for vx, vy0, vy1 in v_lines)


def _line_between(lines: list[tuple], lo: float, hi: float, a0: float, a1: float,
                  min_share: float = 0.0) -> bool:
    """lo~hi 之间是否有可见线段经过 a0~a1 这一段（至少盖住它的 min_share）。

    lo、hi 是相邻两条边界的位置：线段只要落在这两者之间就算数，不按固定容差去和某条边界
    对位——PyMuPDF 报的格子边界与线的真实位置能差出 2 磅。lines 每项是 (位置, 起点, 终点)。
    """
    margin = min(1.0, (hi - lo) / 4)   # 两头各让开一点：相邻边界自己的线不算进来
    return any(lo + margin < pos < hi - margin and s0 < a1 and s1 > a0
               and min(s1, a1) - max(s0, a0) >= min_share * (a1 - a0)
               for pos, s0, s1 in lines)


# ── 表格片段 ───────────────────────────────────────────────────────────────


def grid_tables(page, pno: int, h_lines: list[tuple], words: list) -> list[Table]:
    """PyMuPDF 认出的多列有框表 → 表格片段，保留每个单元格的实测坐标。

    单元格文字按位置从页面文字层取（先按视觉行、行内从左到右），不取 PyMuPDF 的拼接结果。
    上下两行之间没有可见横线时并成一行：那条"行线"是白底纹矩形的横边，把一格文字
    竖着切成了几行。h_lines 是本页可见的横线。
    """
    try:
        found = page.find_tables().tables
    except Exception:  # noqa: BLE001 —— 单页表格识别失败不阻断整体
        return []
    out = []
    for t in found:
        if t.col_count < 2:
            continue  # PyMuPDF 只返回多列表；单列"表格"多为误检
        rows: list[Row] = []
        for k, tr in enumerate(t.rows):
            got = sorted((Cell(c[0], c[2], "") for c in tr.cells if c is not None), key=lambda c: (c.x0, c.x1))
            if not got:
                continue
            # 行底边取下一行的顶边：被假行线切开的格里，tr.bbox 的底边取到整个外框底
            bottom = t.rows[k + 1].bbox[1] if k + 1 < len(t.rows) else tr.bbox[3]
            row = Row(tr.bbox[1], bottom, got, pno)
            if rows and _unlined(rows[-1], row, h_lines):
                rows[-1] = _fuse_rows(rows[-1], row, words)
                continue
            _fill_text(row, words)
            rows.append(row)
        if rows:
            out.append(Table(pno, t.bbox[1], t.bbox[3], t.bbox[0], t.bbox[2], rows))
    return out


def _unlined(a: Row, b: Row, h_lines: list[tuple]) -> bool:
    """上下相接的两行之间是否没有可见的横线——行线看不见，说明两行其实是一格被竖着切开了。"""
    if abs(a.y1 - b.y0) > _EDGE_TOL:
        return False
    cells = a.cells + b.cells
    x0, x1 = min(c.x0 for c in cells), max(c.x1 for c in cells)
    # 行线要盖住行宽的一成：格子里的下划线、个别格子自带的边框不算
    return not _line_between(h_lines, a.y0, b.y1, x0, x1, min_share=0.1)


def _fuse_rows(a: Row, b: Row, words: list) -> Row:
    """上下两行并成一行：左右边对得上的格子归为同一格，文字按位置重新取。"""
    cells: list[Cell] = []
    for c in sorted(a.cells + b.cells, key=lambda c: (c.x0, c.x1)):
        if not any(abs(c.x0 - o.x0) <= _GRID_TOL and abs(c.x1 - o.x1) <= _GRID_TOL for o in cells):
            cells.append(Cell(c.x0, c.x1, ""))
    row = Row(a.y0, b.y1, cells, a.page)
    _fill_text(row, words)
    return row


def _fill_text(row: Row, words: list) -> None:
    """按各格子自己的坐标范围从页面文字层取字。"""
    for c in row.cells:
        c.text = _text_in(words, c.x0, row.y0, c.x1, row.y1)


def single_column_boxes(segments, words, pno: int, taken: list[tuple]) -> list[Table]:
    """线条几何补回单列有框表：上下等宽横线、左右竖线封闭、行内没有竖线的行，首尾相接串成框。

    每个行只配离它最近的一条等宽横线——往更远处找会把下面多列表的行吞进来。taken 是已被
    多列表占据的区域，与之重叠的行不算（PyMuPDF 已经拿到）。
    """
    h_lines, v_lines = segments
    rows = []
    for i, (ya, xa0, xa1) in enumerate(h_lines):
        if xa1 - xa0 < _MIN_BOX_WIDTH:
            continue
        yb = next((y for y, b0, b1 in h_lines[i + 1:]
                   if _MIN_ROW_GAP <= y - ya <= _MAX_ROW_GAP
                   and abs(b0 - xa0) <= _EDGE_TOL and abs(b1 - xa1) <= _EDGE_TOL), None)
        if yb is None or not all(_has_border(v_lines, x, ya, yb) for x in (xa0, xa1)):
            continue
        if any(_has_border(v_lines, vx, ya, yb) for vx, _, _ in v_lines
               if xa0 + _EDGE_TOL < vx < xa1 - _EDGE_TOL):
            continue  # 行内还有竖线：是多列表的行，交给 PyMuPDF
        rows.append(Row(ya, yb, [Cell(xa0, xa1, "")], pno))

    boxes: list[Table] = []
    for r in sorted(rows, key=lambda r: r.y0):
        cell = r.cells[0]
        if any(min(r.y1, y1) - max(r.y0, y0) > (r.y1 - r.y0) * 0.5 and min(cell.x1, x1) > max(cell.x0, x0)
               for x0, y0, x1, y1 in taken):
            continue
        cell.text = _text_in(words, cell.x0, r.y0, cell.x1, r.y1)
        if (boxes and abs(boxes[-1].y1 - r.y0) <= _EDGE_TOL
                and abs(boxes[-1].x0 - cell.x0) <= _EDGE_TOL and abs(boxes[-1].x1 - cell.x1) <= _EDGE_TOL):
            boxes[-1].rows.append(r)
            boxes[-1].y1 = r.y1
        else:
            boxes.append(Table(pno, r.y0, r.y1, cell.x0, cell.x1, [r], "box"))
    return boxes


def _text_in(words, x0: float, y0: float, x1: float, y1: float) -> str:
    """落在矩形内的词，按视觉行（从上到下）、行内从左到右拼成一段文字。"""
    inside = sorted((w for w in words
                     if x0 <= (w[0] + w[2]) / 2 <= x1 and y0 <= (w[1] + w[3]) / 2 <= y1),
                    key=lambda w: (w[1], w[0]))
    lines: list[list] = [[]]
    for w in inside:
        if lines[-1] and w[1] - lines[-1][0][1] > max(2.5, (w[3] - w[1]) * 0.6):
            lines.append([])   # 行顶错开超过字高的一半：换到了下一视觉行
        lines[-1].append(w)
    return " ".join(" ".join(w[4] for w in sorted(ln, key=lambda w: w[0])) for ln in lines if ln)


# ── 跨页拼接 ───────────────────────────────────────────────────────────────


def stitch(a: Table, b: Table, first_row_bold: bool) -> tuple[bool, bool]:
    """把下一页顶部的片段 b 接到上一页页底的片段 a 上，返回 (是否接上, 是否接回了被切断的行)。

    b 的首行是表头样式（多格且全粗体）时：文字与本表表头相同说明是 Word 的"重复标题行"，
    去掉后照常接；不同则是另起的一张表，不接。
    """
    if not a.rows or not b.rows or any(abs(p - q) > STITCH_TOL for p, q in ((a.x0, b.x0), (a.x1, b.x1))):
        return False, False
    filled = [c.text.strip() for c in b.rows[0].cells if c.text.strip()]
    if len(filled) >= 2 and first_row_bold:
        if filled != [c.text.strip() for c in a.rows[0].cells if c.text.strip()]:
            return False, False
        b.rows.pop(0)

    joined = False
    if a.rows and b.rows:
        target = _cut_row_target(a.rows[-1], b.rows[0])
        if target is not None:
            head, tail = target.text.strip(), _only_text(b.rows[0])
            target.text = head[:-1] + tail if head.endswith("-") else f"{head} {tail}"
            b.rows.pop(0)
            joined = True
    a.rows.extend(b.rows)
    a.page, a.y0, a.y1 = b.page, b.y0, b.y1
    return True, joined


def _only_text(row: Row) -> str:
    return next(c.text.strip() for c in row.cells if c.text.strip())


def _cut_row_target(head: Row, tail: Row):
    """tail（下页首行）是 head（上页末行）被页边切断的后半截时，返回该接上去的那一格，否则 None。

    线索来自文字：下页首行只有一格有字，这一格和上页末行的同一列左右边对得上，上页那格
    的文字没有句末标点，下页这格以小写字母开头且不是条目编号（"5." / "c)" 开头的是新的
    一行，哪怕上一行恰好没有句号）。
    """
    filled = [c for c in tail.cells if c.text.strip()]
    if len(filled) != 1:
        return None
    rest = filled[0].text.strip()
    if _LIST_START.match(rest) or not rest[0].islower():
        return None
    return next((c for c in head.cells
                 if c.text.strip() and c.text.strip()[-1] not in _SENTENCE_END
                 and abs(c.x0 - filled[0].x0) <= STITCH_TOL and abs(c.x1 - filled[0].x1) <= STITCH_TOL),
                None)


# ── 列网格 ─────────────────────────────────────────────────────────────────


def rebuild_grid(rows: list[Row], v_lines: dict[int, list[tuple]],
                 words_by_page: dict[int, list]) -> tuple[list[float], list[list[str]], list[list[int]]]:
    """单元格实测坐标 → (列边界 x, 每行各列文本, 每行各列跨列数)。

    列边界取自全部单元格的左右边（_GRID_TOL 内视为同一条），但必须有可见的竖线为证才算真的
    列边界——PyMuPDF 是靠矢量图形切格子的，没有可见竖线的边界只能是白底纹矩形的边这类
    杂线，丢弃之后两侧的格子并成一格。有可见竖线、却从没分开过两段文字的边界，要么是
    整列为空的网格线（保留），要么是被别的格子跨过去的杂线（丢弃）。
    并成一格时文字按位置从页面文字层重新取，而不是把碎片拼起来：碎片是"左边几行 + 右边
    几行"，拼起来会把行错开；套在大格里面的重复格子还会把整段文字重复一遍。
    v_lines 是各页的可见竖线，words_by_page 是各页的词，键都是页号。
    """
    xs = sorted({c.x0 for r in rows for c in r.cells} | {c.x1 for r in rows for c in r.cells})
    bounds = [xs[0]]
    for x in xs[1:]:
        if x - bounds[-1] > _GRID_TOL:
            bounds.append(x)
    bounds[-1] = xs[-1]

    def index(x: float) -> int:
        return max(i for i, b in enumerate(bounds) if b <= x + _GRID_TOL)

    last = len(bounds) - 1
    raw = [[(index(c.x0), index(c.x1), c.text) for c in r.cells] for r in rows]
    crossed, text_separating = set(), set()
    for cells in raw:
        for p, q in zip(cells, cells[1:]):
            if p[1] == q[0] and p[2].strip() and q[2].strip():
                text_separating.add(p[1])
        if len(cells) == 1 and cells[0][0] == 0 and cells[0][1] == last:
            continue  # 整行合并的格子天然跨过所有列边界，不算证据
        for s, e, _t in cells:
            crossed.update(range(s + 1, e))

    keep = [0]
    for k in range(1, last):
        lined = any(_line_between(v_lines.get(r.page, []), bounds[k - 1], bounds[k + 1], r.y0, r.y1) for r in rows)
        if lined and (k in text_separating or k not in crossed):
            keep.append(k)          # 有可见竖线为证；被格子跨过又从没分开过两段文字的，是挨着空格子的杂线
    keep.append(last)

    def col_start(s: int) -> int:   # 左边的边界被丢弃：格子向左扩到保留的列边界
        return max(i for i, k in enumerate(keep) if k <= s)

    def col_end(e: int) -> int:     # 右边的边界被丢弃：格子向右扩到保留的列边界
        return min(i for i, k in enumerate(keep) if k >= e)

    n = len(keep) - 1
    grid, spans = [], []
    for r, cells in zip(rows, raw):
        placed: list[list] = []     # [起列, 止列(不含), 左边界 x, 右边界 x, 文字]；列区间互不重叠
        for c, (s, e, t) in zip(r.cells, cells):
            # 最后一个列边界会吸收它右侧 2.5pt 内的坐标（杂线切出的假末列）：这种格子的
            # 左边落在最后一个边界上，夹到最后一列，免得下面 row[start] 越界
            start, end = min(col_start(s), n - 1), col_end(e)
            if placed and start < placed[-1][1]:
                # 落进了前一格的范围：杂线两侧的碎片，或套在大格里面的重复格子。
                # 并成一格、不让合并区互相交叉，文字按位置从文字层重新取（保持阅读顺序）
                p = placed[-1]
                p[1], p[2], p[3] = max(p[1], end), min(p[2], c.x0), max(p[3], c.x1)
                p[4] = _text_in(words_by_page.get(r.page, []), p[2], r.y0, p[3], r.y1)
                continue
            placed.append([start, end, c.x0, c.x1, t.strip()])
        row, span = [""] * n, [0] * n
        for start, end, _x0, _x1, t in placed:
            row[start], span[start] = t, end - start
        grid.append(row)
        spans.append(span)
    return [bounds[k] for k in keep], grid, spans
