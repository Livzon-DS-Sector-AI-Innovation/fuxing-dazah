"""PQR 段级 Word 年度回顾报告：matplotlib 趋势图 + docxtpl 模板渲染。

口径对齐独立年度回顾工具 qa_year_review（stats.py/charts.py/gen_template.py）：
- 统计值复用 analysis.compute_column_stats（查询时计算，不入库）；
- 文字项/恒值数值项走 t1 常数结论，变值数值项走 t2（均值+极值+趋势图+
  CPK 结论）；模板结论文案保持原样（列内出现 OOS/OOT 也照写，与既有
  手工流程一致，最终由 QA 人工签核把关）；
- 趋势图版式（15×8.5cm/300dpi/线宽/右侧图例按限值排序/无边框/
  批号自适应字号/%列精度+1）源自其「趋势图格式要求」（边框已按需求去除）；
  参考线画哪些由 analysis.resolve_trend_limits 决定（关键工艺参数画标准/
  警戒/行动限、不画 OOT，其余画标准/OOT 限），线色对齐用户提供的样例图；
  英文/数字优先 Times New Roman（服务器用度量兼容的 Liberation Serif），
  中文用宋体族（Songti SC/SimSun，服务器用 assets/qa/apr/fonts 里
  思源宋体 Regular/Bold 静态字重）。
"""

from __future__ import annotations

import asyncio
import io
import tempfile
import uuid
from collections import Counter
from pathlib import Path
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppException
from app.modules.qa.models import AprValueType
from app.modules.qa.repository import apr as repo
from app.modules.qa.service.apr.analysis import (
    _group_items,
    build_series_payload,
    compute_column_stats,
    resolve_trend_limits,
)
from app.modules.qa.service.apr.common import (
    _get_section_or_404,
    _item_precision,
)
from app.modules.qa.service.apr.snapshot import load_section_config

_TEMPLATE_RELPATH = "qa/apr/templates/pqr_report_template.docx"
# 趋势图专用字体：思源宋体 Regular/Bold 静态实例（从 assets/fonts 的可变字体生成）。
# 只注册这个目录，避免把 assets/fonts 里的 Noto Sans SC 带进中文回退链。
_FONT_RELPATH = "qa/apr/fonts"

# 仓库 assets 根候选：report.py 在 backend/app/modules/qa/service/apr/ 下，
# parents[5] 即 backend 根；再兜底 cwd 与上级（从任意目录启动都能找到）
_ASSET_ROOTS = [
    Path(__file__).resolve().parents[5] / "assets",
    Path("assets"),
    Path("../assets"),
]


def _template_path() -> Path:
    """报告模板定位：backend/assets/qa/apr/templates/（随代码打包，不进 app 包）。"""
    for root in _ASSET_ROOTS:
        candidate = root / _TEMPLATE_RELPATH
        if candidate.is_file():
            return candidate
    raise FileNotFoundError(f"未找到 PQR 报告模板 assets/{_TEMPLATE_RELPATH}")

# 趋势图版式常量（对齐 qa_year_review「趋势图格式要求」）
_FIG_SIZE = (15 / 2.54, 8.5 / 2.54)
_DATA_COLOR = "#1F4E79"
_SPEC_COLOR = "red"
# 棕/橙取自用户提供的样例图（两张样例量出的均值），不用 matplotlib 的
# brown(#A52A2A，偏红)/orange(#FFA500，偏亮)。警戒限与标准图上的 OOT 线同为棕。
_WARN_COLOR = "#8B4A1C"
_ACTION_COLOR = "#EE8B47"
_OOT_COLOR = _WARN_COLOR
_AVG_COLOR = "black"
# 线宽沿用既有标准 2 磅、OOT 1.5 磅；行动限按样例线宽比（红:橙:棕≈4.5:3:2.5）取 1.75 磅
_SPEC_LINEWIDTH = 2.0
_WARN_LINEWIDTH = 1.5
_ACTION_LINEWIDTH = 1.75
_LEGEND_FONTSIZE = 9

_MATPLOTLIB_READY = False


def _setup_matplotlib() -> None:
    """Agg 后端 + 字体回退链（英文数字 Times New Roman → 中文宋体族）。

    直接赋 font.family 才能触发逐字回退。系统有 Times New Roman/Songti SC
    时优先用它们；服务器没有，则西文用度量兼容的 Liberation Serif，中文用
    仓库 assets/qa/apr/fonts 里的思源宋体 Regular/Bold 静态字重兜底。
    matplotlib 不解析可变字重轴，所以不能用 assets/fonts 的 NotoSerifSC.ttf。
    """
    global _MATPLOTLIB_READY
    import logging

    import matplotlib

    matplotlib.use("Agg")
    if _MATPLOTLIB_READY:
        return
    # 回退链按逐字尝试各字体，缺失字体名每次渲染都会打 findfont 警告，压掉
    logging.getLogger("matplotlib.font_manager").setLevel(logging.ERROR)
    from matplotlib import font_manager

    for fonts_dir in (root / _FONT_RELPATH for root in _ASSET_ROOTS):
        if not fonts_dir.is_dir():
            continue
        for font_file in sorted(fonts_dir.iterdir()):
            if font_file.suffix.lower() not in {".ttf", ".otf"}:
                continue
            try:
                font_manager.fontManager.addfont(str(font_file))
            except Exception:
                continue  # 损坏字体不阻断报告，回退链里少一个名字而已
        break
    chain = [
        "Times New Roman",
        "Liberation Serif",
        "Songti SC",
        "SimSun",
        "NSimSun",
        "STSong",
        "Noto Serif SC",
        "DejaVu Serif",
        "DejaVu Sans",
    ]
    matplotlib.rcParams["font.family"] = chain
    matplotlib.rcParams["axes.unicode_minus"] = False
    _MATPLOTLIB_READY = True


def _fmt(value: float, prec: int, unit: str) -> str:
    return f"{value:.{prec}f}{unit}"


def _range_text(item: dict[str, Any], prec: int, unit: str) -> str:
    """由标准限推导范围文案：≤ / ≥ / 区间；无限回退标准原文。"""
    spec_min, spec_max = item.get("spec_min"), item.get("spec_max")
    if spec_min is not None and spec_max is not None:
        return (
            f"{spec_min:.{prec}f}{unit}~{spec_max:.{prec}f}{unit}"
        )
    if spec_max is not None:
        return f"≤{spec_max:.{prec}f}{unit}"
    if spec_min is not None:
        return f"≥{spec_min:.{prec}f}{unit}"
    return str(item.get("spec_text") or "—")


def _iter_series_points(series: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """把 N 个取值的点摊平成一维（均值/未检出统计用）。"""
    return [
        point
        for entry in series
        for point in (entry.get("points") or [])
        if point is not None
    ]


def _series_points(item: dict[str, Any]) -> list[dict[str, Any]]:
    """把 payload 的 series（多值）或 points（文字/旧单值）摊平成点列表。"""
    return _iter_series_points(item.get("series") or [])


def chart_limit_specs(
    item: dict[str, Any], stats: dict[str, Any]
) -> list[tuple[str, float, str, float]]:
    """趋势图该画的限值线：(图例文案, y 值, 颜色, 线宽)；纯函数，不碰 matplotlib。

    画哪些线由 analysis.resolve_trend_limits 决定（关键工艺参数画标准/警戒/
    行动限、不画 OOT，其余画标准/OOT 限），这里只负责配色与文案；均值线由
    _render_trend_chart 另画。
    """
    limits = resolve_trend_limits(item, stats)
    prec = _item_precision(item)
    unit = str(item.get("unit") or "")
    specs: list[tuple[str, float, str, float]] = []
    for key, label, color, linewidth in (
        ("spec_max", "标准上限", _SPEC_COLOR, _SPEC_LINEWIDTH),
        ("spec_min", "标准下限", _SPEC_COLOR, _SPEC_LINEWIDTH),
        ("oot_max", "OOT上限", _OOT_COLOR, _WARN_LINEWIDTH),
        ("oot_min", "OOT下限", _OOT_COLOR, _WARN_LINEWIDTH),
        ("action_max", "行动上限", _ACTION_COLOR, _ACTION_LINEWIDTH),
        ("action_min", "行动下限", _ACTION_COLOR, _ACTION_LINEWIDTH),
        ("warn_max", "警戒上限", _WARN_COLOR, _WARN_LINEWIDTH),
        ("warn_min", "警戒下限", _WARN_COLOR, _WARN_LINEWIDTH),
    ):
        value = limits[key]
        if value is None:
            continue
        specs.append((f"{label}={value:.{prec}f}{unit}", value, color, linewidth))
    return specs


def _zero_floor_needed(
    spec_min: float | None, limits: dict[str, float | None]
) -> bool:
    """y 轴是否强行从 0 起：只有上限时按杂质类列惯例从 0 起。

    关键工艺参数图不画 OOT 线，但口径仍看标准限；画了下侧警戒/行动线时由它
    兜住轴底，不再从 0 起（否则 pH 这类参数会被压成贴顶的一条线）。
    """
    if spec_min is not None:
        return False
    return limits.get("warn_min") is None and limits.get("action_min") is None


def build_report_rows(
    items: list[dict[str, Any]], *, product: str
) -> list[dict[str, Any]]:
    """把段内各字段的年度数据点分类成模板渲染行（纯函数，图与 docx 无关）。

    items 每项：{id, code, name_cn, value_type, unit, spec_text, spec_min,
    spec_max, stat_precision, series?: [{label, points}], points?: [(标签, 值)],
    stats?}。多值字段的 series 已按 x 轴对齐，stats 是合并样本的统计；没有
    stats 时用 series 点现算（测试/旧调用）。多值字段即使恒值也走 t2，
    保证 Word 里始终有 N 条曲线；单值恒值仍走 t1。
    """
    rows: list[dict[str, Any]] = []
    for item in items:
        name = str(item["name_cn"])
        prec = _item_precision(item)
        unit = str(item.get("unit") or "")
        series = item.get("series") or []
        if series:
            points = _series_points(item)
            values = [float(point["value"]) for point in points]
            nd_texts = [
                str(point["text"])
                for point in points
                if point.get("nd") and point.get("text")
            ]
            stats = item.get("stats") or compute_column_stats(
                values,
                spec_min=item.get("spec_min"),
                spec_max=item.get("spec_max"),
            )
        else:
            points = item.get("points") or []
            values = [
                float(v) if not isinstance(v, str) else 0.0 for _, v in points
            ]
            nd_texts = [str(v) for _, v in points if isinstance(v, str)]
            if not points:
                continue
            stats = item.get("stats") or compute_column_stats(
                values,
                spec_min=item.get("spec_min"),
                spec_max=item.get("spec_max"),
            )
        if not points:
            continue
        if not values and not nd_texts:
            continue

        if item.get("value_type") != "number":
            # 文字项只可能是单值；结论句写最常出现的文字结果。
            const = Counter(v for _, v in points).most_common(1)[0][0]
            rows.append(
                {
                    "id": item["id"],
                    "tpl": "t1",
                    "product": product,
                    "test_name": name,
                    "const": str(const),
                    "range": str(item.get("spec_text") or "—"),
                }
            )
            continue

        range_ = _range_text(item, prec, unit)
        is_multi = bool(item.get("series_group_id")) or len(series) > 1
        if stats.get("max") == stats.get("min") and not is_multi:
            # 恒值数值项：免图，结论句直接写结果值；全列未检出（按 0 计）时
            # 写原文（如 未检出），与下面 t2 最小值的处理同口径。
            const = (
                str(nd_texts[0])
                if nd_texts and stats["max"] == 0.0
                else _fmt(stats["max"], prec, unit)
            )
            rows.append(
                {
                    "id": item["id"],
                    "tpl": "t1",
                    "product": product,
                    "test_name": name,
                    "const": const,
                    "range": range_,
                }
            )
            continue
        if nd_texts and stats["min"] == 0.0:
            min_text: str = nd_texts[0]
        else:
            min_text = _fmt(stats["min"], prec, unit)
        cpk = stats.get("cpk")
        rows.append(
            {
                "id": item["id"],
                "tpl": "t2",
                "product": product,
                "test_name": name,
                "range": range_,
                "avg": _fmt(stats["mean"], prec, unit),
                "max": _fmt(stats["max"], prec, unit),
                "min": min_text,
                "cpk": round(cpk, 2) if cpk is not None else "N/A",
                "cpk_level": stats.get("cpk_level", "N/A"),
            }
        )
    return rows


def _render_trend_chart(png_path: Path, *, item: dict[str, Any]) -> None:
    """字段趋势图：多值字段画 N 条曲线，参考线按类别（见 chart_limit_specs）。"""
    import matplotlib.pyplot as plt
    from matplotlib.ticker import FuncFormatter

    name = str(item["name_cn"])
    prec = _item_precision(item)
    unit = str(item.get("unit") or "")
    categories = item.get("categories") or []
    series = item.get("series") or []
    labels = [
        (
            f"{category['batch_no']}·{category['row_seq']}"
            if category.get("row_seq", 1) > 1
            else str(category.get("batch_no") or "")
        )
        for category in categories
    ]
    x_axis = list(range(len(labels)))
    stats = item.get("stats") or {}
    avg = stats.get("mean")
    if avg is None:
        all_values = [
            float(point["value"]) for point in _iter_series_points(series)
        ]
        avg = sum(all_values) / len(all_values) if all_values else 0.0
    nd_texts = [
        str(point["text"])
        for point in _iter_series_points(series)
        if point.get("nd") and point.get("text")
    ]
    limits = resolve_trend_limits(item, stats)
    limit_specs = chart_limit_specs(item, stats)

    fig, ax = plt.subplots(figsize=_FIG_SIZE, constrained_layout=True)
    for entry in series:
        points = entry.get("points") or []
        values = [
            float(point["value"]) if point is not None else None
            for point in points
        ]
        ax.plot(
            x_axis,
            # matplotlib 支持 None 表示断点，但类型存根只收 float。
            values,  # type: ignore[arg-type]
            marker="o",
            markersize=3,
            linewidth=1,
            color=_DATA_COLOR,
        )

    limit_entries: list[tuple[float, Any, str]] = []
    # 平均值线：黑 0.25 磅；均值恰为 0 且列有未检出文字时按文字展示
    avg_s = _fmt(avg, prec, unit) if avg != 0 or not nd_texts else nd_texts[0]
    avg_line = ax.axhline(y=avg, color=_AVG_COLOR, linewidth=0.25)
    limit_entries.append((avg, avg_line, f"平均值={avg_s}"))
    # 限值线：标准限红、OOT/警戒棕、行动橙（关键工艺参数不画 OOT 线）
    for label, y, color, linewidth in limit_specs:
        line = ax.axhline(y=y, color=color, linewidth=linewidth)
        limit_entries.append((y, line, label))
    # 只有上限时 y 轴从 0 起（杂质类列惯例）
    if _zero_floor_needed(item.get("spec_min"), limits):
        ax.set_ylim(bottom=0)

    ax.set_title(f"{name}趋势图", fontsize=18, fontweight="bold")
    ax.set_xlabel("批号", fontsize=11, fontweight="bold")
    # 单位跟在 Y 轴标签后（如「培养温度℃」），刻度只留数字，避免每个刻度重复单位。
    ax.set_ylabel(f"{name}{unit}" if unit else name, fontsize=11, fontweight="bold")
    ax.tick_params(axis="y", labelsize=10)
    ax.tick_params(axis="x", labelsize=9)
    # 刻度只显示数值；% 列加一位精度是既有约定，单位已放到 Y 轴标签上。
    decimals = prec + 1 if unit == "%" else prec
    ax.yaxis.set_major_formatter(
        FuncFormatter(lambda x, _p: f"{x:.{decimals}f}")
    )
    ax.set_xticks(x_axis)
    # ha=center 让竖排批号中线正对刻度（ha=right 会整体左偏约一个字高）
    ax.set_xticklabels(labels, rotation=90, ha="center")

    # 图例：右侧外置，只列限值/均值；多值的数据线不列「最低/最高」等取值名。
    legend_entries = sorted(
        limit_entries, key=lambda entry: entry[0], reverse=True
    )
    legend = fig.legend(
        [entry[1] for entry in legend_entries],
        [entry[2] for entry in legend_entries],
        loc="outside right center",
        fontsize=_LEGEND_FONTSIZE,
        frameon=False,
        handlelength=1.2,
        handletextpad=0.4,
        labelspacing=0.3,
    )
    from matplotlib.lines import Line2D

    for handle, text in zip(legend.legend_handles, legend.get_texts()):
        # 图例句柄静态类型是 Artist：这里全是线，收窄后取颜色
        if isinstance(handle, Line2D):
            text.set_color(handle.get_color())

    # 批号宋体 9 号；批次数多到重叠时按绘图区宽度自适应缩小
    fig.canvas.draw()
    per_label_pt = ax.get_window_extent().width / fig.dpi * 72 / len(labels)
    xt_size = min(9, max(4.5, round(0.85 * per_label_pt, 1)))
    ax.tick_params(axis="x", labelsize=xt_size)

    fig.savefig(png_path, dpi=300)
    plt.close(fig)


def _render_report_sync(
    payload_items: list[dict[str, Any]], product_name: str
) -> bytes:
    """同步渲染（在线程池执行）：趋势图 → docxtpl 模板 → docx 字节。"""
    rows = build_report_rows(payload_items, product=product_name)
    if not rows:
        raise AppException(
            status_code=422, message="该年度没有可生成报告的检测数据。"
        )
    _setup_matplotlib()
    from docx.shared import Mm
    from docxtpl import DocxTemplate, InlineImage  # type: ignore[import-untyped]

    tpl = DocxTemplate(str(_template_path()))
    items_by_id = {str(i["id"]): i for i in payload_items}
    with tempfile.TemporaryDirectory() as tmpdir:
        for row in rows:
            if row["tpl"] != "t2":
                continue
            png_path = Path(tmpdir) / f"{row['id']}.png"
            _render_trend_chart(png_path, item=items_by_id[row["id"]])
            # InlineImage 需要 tpl 实例：图画完立即挂到行上
            row["photo"] = InlineImage(tpl, str(png_path), width=Mm(150))
        # autoescape：产品名/项目名/标准原文/结果都可能含 <、&；docxtpl 默认
        # 不转义，recover 解析会静默丢字。InlineImage 有 __html__，图片不受影响。
        tpl.render({"data": rows}, autoescape=True)
        buf = io.BytesIO()
        tpl.save(buf)
        return buf.getvalue()


async def build_section_report(
    db: AsyncSession,
    section_id: uuid.UUID,
    *,
    year: int,
    include_inactive: bool = False,
) -> tuple[bytes, str]:
    """段级年度回顾 Word 报告：返回 (docx 字节, 下载文件名)。

    图表与 docx 渲染是同步 CPU 工作（单段十几列毫秒~秒级），放线程池
    避免阻塞事件循环；统计仍查询时计算。配置按年度是否锁定取快照或实时
    模板，锁定年度的报告与当时定稿的列名/限度/口径一致；``include_inactive``
    把停用列及其历史值一并写进报告（默认只含启用列）。
    """
    section_row = await _get_section_or_404(db, section_id)
    review = await repo.get_annual_review(db, section_row.product_id, year)
    product, section = await load_section_config(
        db, section_id, review, include_inactive=include_inactive
    )
    items: list[dict[str, Any]] = section["items"]
    batches = await repo.list_batches_of_section(db, section_id, year=year)
    if not batches:
        raise AppException(
            status_code=422,
            message=(
                f"模板段「{section['name']}」在 {year} 年度还没有登记批次，"
                "无法生成报告。"
            ),
        )
    # 数值列点集与页面趋势同一条管线（load_numeric_series + build_trend_points）：
    # 同查询同排序同 ND 口径，图内数据与页面趋势图恒一致。
    # 文字列只收结论文字，走段级取值查询。
    text_items = [
        item for item in items if item["value_type"] != AprValueType.NUMBER.value
    ]
    text_item_ids = [uuid.UUID(item["id"]) for item in text_items]
    raw_values = (
        await repo.load_section_values(
            db, section_id, year=year, item_ids=text_item_ids
        )
        if text_items
        else []
    )
    batch_no_by_id = {b.id: b.batch_no for b in batches}
    # item_id -> {(批次号, 行号): 文字/数值}
    text_cells: dict[uuid.UUID, dict[tuple[str, int], float | str]] = {}
    for batch_id, item_id, row_seq, value_num, value_text, _row_label in raw_values:
        batch_no = batch_no_by_id.get(batch_id)
        if batch_no is None:
            continue
        value: float | str | None = (
            value_text if value_text is not None else value_num
        )
        if value is not None:
            text_cells.setdefault(item_id, {})[(batch_no, row_seq)] = value

    payload_items: list[dict[str, Any]] = []
    # 多值字段按字段组装一个 payload：一张图 N 条曲线、一套合并统计；
    # 文字列只可能是单值，仍走原来的 points。
    for group in _group_items(items):
        anchor = group[0]
        item_id = uuid.UUID(anchor["id"])
        payload: dict[str, Any] = {
            "id": anchor["id"],
            "code": anchor["code"],
            "series_group_id": anchor.get("series_group_id"),
            # 类别决定趋势图画哪套参考线（关键工艺参数画警戒/行动限）
            "category": anchor["category"],
            "name_cn": (
                f"{anchor['name_cn']}（停用）"
                if not anchor["is_active"]
                else anchor["name_cn"]
            ),
            "value_type": anchor["value_type"],
            "unit": anchor["unit"],
            "spec_text": anchor["spec_text"],
            "spec_min": anchor["spec_min"],
            "spec_max": anchor["spec_max"],
            "oot_min": anchor["oot_min"],
            "oot_max": anchor["oot_max"],
            # 老锁定快照没有这四个键：.get() 取 None 即回退统计值
            "warn_min": anchor.get("warn_min"),
            "warn_max": anchor.get("warn_max"),
            "action_min": anchor.get("action_min"),
            "action_max": anchor.get("action_max"),
            "stat_precision": anchor["stat_precision"],
        }
        if anchor["value_type"] == AprValueType.NUMBER.value:
            categories, series, stats = await build_series_payload(
                db, group, year=year
            )
            payload["categories"] = categories
            payload["series"] = series
            payload["stats"] = stats
        else:
            cells = text_cells.get(item_id, {})
            payload["points"] = [
                (label, value) for (label, _rs), value in sorted(cells.items())
            ]
        payload_items.append(payload)
    content = await asyncio.to_thread(
        _render_report_sync, payload_items, product["name"]
    )
    filename = f"{product['name']}{section['name']}{year}年度回顾报告.docx"
    return content, filename
