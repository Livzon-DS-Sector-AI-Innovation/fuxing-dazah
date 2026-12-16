"""一张切好的峰表 → 一个样品：按表头认列、逐行取数、定主峰、算 RRT，并做完整性校验。

校验发现问题只记备注、不打断汇总，但必须带回页面和导出的汇总表下面，不能静默通过。
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import PurePosixPath

from app.modules.quality.service.peak_results._extract import (
    Fragment,
    ParseError,
    column_role,
    decimals_of,
    is_peak_no,
    is_totals_row,
    name_key,
    to_number,
)

DEFAULT_MAIN = "万古霉素B, Vancomycin B"  # 可以填多个名字；报告里的峰名和其中任何一个一致就算主峰
DEFAULT_RRT_DIGITS = 2
MAIN_NAME_SEPARATORS = re.compile(r"[,，;；、]")


@dataclass
class Peak:
    """一个峰：保留时间、RRT 照报告 / 计算结果；报告里为空的面积、% 面积保持为空。"""

    no: int | None
    name: str
    rt: float
    area: float | None
    pct_area: float | None
    rrt: float | None = None


@dataclass
class Sample:
    """一个样品的一张完整峰表。"""

    label: str
    filename: str
    pages: list[int]
    peaks: list[Peak]
    main: Peak
    main_name: str
    rrt_digits: int
    collected_raw: str | None = None
    collected_at: datetime | None = None
    report_total_area: float | None = None
    rt_decimals: int = 3
    pct_decimals: int = 2
    notes: list[tuple[str, str]] = field(default_factory=list)  # (级别, 说明)，级别 warn / info
    column: str = ""  # 在汇总表里的列名（批号），重名时带序号；页面预览和导出时才定

    @property
    def area_sum(self) -> float | None:
        """有面积的峰相加（报告里被剔除的峰面积为空，不计入）。"""
        areas = [p.area for p in self.peaks if p.area is not None]
        return float(sum(areas)) if areas else None

    @property
    def area_blanks(self) -> int:
        """面积为空的峰数。"""
        return sum(p.area is None for p in self.peaks)

    @property
    def pct_sum(self) -> float | None:
        """% 面积相加（保留两位）。"""
        pcts = [p.pct_area for p in self.peaks if p.pct_area is not None]
        return round(sum(pcts), 2) if pcts else None

    @property
    def pct_blanks(self) -> int:
        """% 面积为空的峰数。"""
        return sum(p.pct_area is None for p in self.peaks)

    @property
    def peak_range(self) -> str:
        """峰号范围，例如「1-52」。"""
        nos = [p.no for p in self.peaks if p.no is not None]
        return f"{min(nos)}-{max(nos)}" if nos else "-"

    @property
    def status(self) -> str:
        """有警告级备注就是「警告」，否则「OK」。"""
        return "警告" if any(level == "warn" for level, _ in self.notes) else "OK"

    @property
    def page_text(self) -> str:
        """峰表所在的页码，拼成一句话用。"""
        return "、".join(str(p) for p in self.pages)


def peak_category(peak: Peak, sample: Sample) -> str:
    """峰的类别：主峰 / 已命名峰 / 未命名峰。"""
    if peak is sample.main:
        return "主峰"
    return "已命名峰" if peak.name else "未命名峰"


def main_name_list(main_name: str) -> list[str]:
    """主峰名称设置里填的各个名字：可以填多个（逗号、分号或顿号隔开），空白项不算。"""
    names = [part.strip() for part in MAIN_NAME_SEPARATORS.split(main_name or "")]
    return [name for name in names if name]


def main_names_text(names: Sequence[str]) -> str:
    """写进提示文字里的主峰：一个名字是「A」，多个是「A」或「B」。"""
    return "「" + "」或「".join(names) + "」"


def parse_datetime(text: str | None) -> datetime | None:
    """「2026/11/18 22:43:18 CST」→ datetime；认不出返回 None（原文照样保留）。"""
    m = re.search(r"(\d{4})[/.-](\d{1,2})[/.-](\d{1,2})\s+(\d{1,2}):(\d{2})(?::(\d{2}))?", text or "")
    if not m:
        return None
    y, mo, d, h, mi, s = (int(x) for x in m.groups("0"))
    try:
        return datetime(y, mo, d, h, mi, s)
    except ValueError:
        return None


def fmt_amount(v: float) -> str:
    """备注里的数字写法：整数不带小数点、不用科学计数。"""
    return str(int(v)) if float(v).is_integer() else f"{v:.3f}".rstrip("0").rstrip(".")


def area_tolerance(count: int) -> float:
    """报告里每个面积都取整显示、合计行却用未取整的值，允许「峰数 x 0.5」的舍入差。"""
    return 0.5 * max(count, 1)


def check_sample(sample: Sample) -> None:
    """完整性校验：峰号是否连续、面积合计对不对得上报告合计行、% 面积合计、主峰是不是面积最大的峰。"""
    peaks = sample.peaks
    nos = [p.no for p in peaks if p.no is not None]
    if nos and nos != list(range(nos[0], nos[0] + len(nos))):
        sample.notes.append(("warn", f"峰号不连续（{sample.peak_range}），可能有行没读到"))
    area_sum, total = sample.area_sum, sample.report_total_area
    if area_sum is not None and total is not None:
        diff = area_sum - total
        if abs(diff) > area_tolerance(len(peaks) - sample.area_blanks):
            sample.notes.append(
                ("warn", f"各峰面积相加为 {fmt_amount(area_sum)}，和报告合计行的 {fmt_amount(total)} 对不上"
                 f"（差 {fmt_amount(diff)}）")
            )
    pct_sum = sample.pct_sum
    if pct_sum is not None and abs(pct_sum - 100) > 0.5:
        sample.notes.append(("warn", f"% 面积合计为 {pct_sum:.2f}，偏离 100"))
    biggest = max(
        (p for p in peaks if p.area is not None), key=lambda p: p.area if p.area is not None else 0.0, default=None
    )
    if biggest is not None and biggest is not sample.main:
        who = biggest.name or f"第 {biggest.no} 峰"
        sample.notes.append(
            ("warn", f"面积最大的峰是「{who}」而不是主峰「{sample.main_name}」，请确认主峰选得对")
        )
    blanks = [p.name or f"第 {p.no} 峰" for p in peaks if p.pct_area is None]
    if blanks:
        sample.notes.append(("info", "这些峰在报告里 % 面积本来就是空的，已原样留空: " + "、".join(blanks)))


def _label_of(filename: str) -> str:
    """报告里没写样品名称时，用文件名（去扩展名）当样品名。"""
    return PurePosixPath(filename.replace("\\", "/")).stem or filename


def sample_from_table(table: Fragment, filename: str, main_name: str, digits: int) -> Sample:
    """把拼好的峰表转成样品：按表头认列、逐行取数、定主峰、算 RRT。"""
    tags = [column_role(x, i) for i, x in enumerate(table.labels)]
    col: dict[str, int] = {}
    for i, tag in enumerate(tags):
        if not tag.startswith("col:") and tag not in col:
            col[tag] = i
    missing = [k for k in ("rt", "pct") if k not in col]
    if missing:
        shown = "」「".join({"rt": "保留时间", "pct": "%面积"}[k] for k in missing)
        raise ParseError(f"峰表里没有「{shown}」列；识别到的表头: {table.labels}")

    def get(cells: Sequence[str], key: str) -> str:
        i = col.get(key)
        return cells[i] if i is not None and i < len(cells) else ""

    notes: list[tuple[str, str]] = []
    peaks: list[Peak] = []
    skipped: list[list[str]] = []
    total_area: float | None = None
    rt_dec = pct_dec = 0
    for cells in table.rows:
        if is_totals_row(get(cells, "no")) or ("no" not in col and any(is_totals_row(c) for c in cells)):
            total_area = to_number(get(cells, "area"))
            continue
        if "no" in col and not is_peak_no(get(cells, "no")):
            if any(c.strip() for c in cells):
                skipped.append(cells)
            continue
        rt = to_number(get(cells, "rt"))
        if rt is None:
            skipped.append(cells)
            continue
        area = to_number(get(cells, "area"))
        if area is not None and area.is_integer():
            area = int(area)
        rt_text, pct_text = get(cells, "rt"), get(cells, "pct")
        rt_dec = max(rt_dec, decimals_of(rt_text))
        pct_dec = max(pct_dec, decimals_of(pct_text))
        peaks.append(Peak(
            no=int(get(cells, "no")) if "no" in col else len(peaks) + 1,
            name=re.sub(r"\s+", " ", get(cells, "name")).strip(),
            rt=rt,
            area=area,
            pct_area=to_number(pct_text),
        ))
    if not peaks:
        raise ParseError("峰表里没有可用的峰行（每个峰都要有保留时间）")
    if "name" not in col:
        notes.append(("info", "报告里没有「名称」列，所有峰按未命名处理"))
    if "no" not in col:
        notes.append(("info", "报告里没有峰号列，峰号按出现顺序编号"))
    for cells in skipped:
        shown = " | ".join(c for c in cells if c.strip())
        notes.append(("warn", f"跳过了一行（没有保留时间，或峰号位置不是数字）: {shown}"))
    if table.unjoined:
        pages = "、".join(str(p) for p in table.unjoined)
        notes.append(("warn", f"第 {pages} 页的峰表没有接到这张表上（列或表头对不上），这里可能缺后面的峰"))

    names = main_name_list(main_name)
    if not names:
        raise ParseError("没有指定主峰名称（主峰名称不能是空白）")
    keys = {name_key(n) for n in names}
    mains = [p for p in peaks if name_key(p.name) in keys]
    if not mains:
        named = "、".join(sorted({p.name for p in peaks if p.name}))
        raise ParseError(
            f"没有找到主峰{main_names_text(names)}" + (f"；表里的已命名峰: {named}" if named else "；表里没有任何已命名峰")
        )
    main = max(mains, key=lambda p: (p.area if p.area is not None else -1.0, p.rt))
    if len(mains) > 1:
        called = "、".join(sorted({p.name for p in mains}))
        notes.append(("warn", f"有 {len(mains)} 个峰叫「{called}」，取面积最大的（峰号 {main.no}）作主峰"))
    if main.rt == 0:
        raise ParseError("主峰保留时间是 0，算不了 RRT")
    for p in peaks:
        p.rrt = round(p.rt / main.rt, digits)

    sample = Sample(
        label=table.label or _label_of(filename),
        filename=filename,
        pages=table.pages,
        peaks=peaks,
        main=main,
        main_name=main.name,
        rrt_digits=digits,
        collected_raw=table.collected_at,
        collected_at=parse_datetime(table.collected_at),
        report_total_area=total_area,
        rt_decimals=rt_dec,
        pct_decimals=pct_dec,
        notes=notes,
    )
    check_sample(sample)
    return sample
