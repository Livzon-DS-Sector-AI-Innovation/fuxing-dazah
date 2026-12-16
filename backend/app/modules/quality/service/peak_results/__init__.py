"""峰结果汇总：Empower 导出 PDF 的「峰结果」表 → RRT + % 面积 → Excel。

与图谱解析（service/chromatogram.py：截图走 MinerU 视觉模型、只做预填）互补——
这里的 PDF 自带文字层和表格线，按线切格确定性读取，数值与报告一致，也不依赖外部服务。
只解析、不落库：页面预览和导出 Excel 用的是同一份解析结果、同一张汇总表。
"""

from __future__ import annotations

from collections.abc import Sequence

from app.modules.quality.service.peak_results._extract import (
    ParseError,
    extract_tables,
    name_key,
)
from app.modules.quality.service.peak_results._sample import (
    DEFAULT_MAIN,
    DEFAULT_RRT_DIGITS,
    Peak,
    Sample,
    main_name_list,
    peak_category,
    sample_from_table,
)
from app.modules.quality.service.peak_results._workbook import (
    BLANK,
    CORNER,
    DEFAULT_RRT_TOLERANCE,
    MAX_RRT_TOLERANCE,
    SummaryRow,
    assign_columns,
    build_workbook,
    build_workbook_bytes,
    pct_decimals,
    summary_table,
)


def _reason(exc: Exception) -> str:
    """失败原因：ParseError 本身就是说给用户听的话；其它异常带上类型名，方便对着日志查。"""
    return str(exc) if isinstance(exc, ParseError) else f"{type(exc).__name__}: {exc}"


def summarize(
    uploads: Sequence[tuple[str, bytes]],
    main_name: str = DEFAULT_MAIN,
    rrt_digits: int = DEFAULT_RRT_DIGITS,
) -> tuple[list[Sample], list[tuple[str, str]]]:
    """逐份解析上传的 PDF，返回 (样品列表, 失败列表)；失败项是 (文件名, 原因)。

    一份 PDF 里有几张峰表（几个样品）就出几个样品；单份文件、单个样品出错都不拖累其余，
    原因原样带回页面。
    """
    samples: list[Sample] = []
    failures: list[tuple[str, str]] = []
    for filename, data in uploads:
        try:
            tables = extract_tables(data)
        except Exception as exc:  # 坏文件、加密、扫描件等：记下原因，继续处理下一份
            failures.append((filename, _reason(exc)))
            continue
        for table in tables:
            try:
                samples.append(sample_from_table(table, filename, main_name, rrt_digits))
            except Exception as exc:
                where = f"样品「{table.label}」" if table.label else f"第 {table.page} 页的峰表"
                failures.append((filename, f"{where}：{_reason(exc)}"))
    return samples, failures


def summary_rows(
    samples: Sequence[Sample], rrt_digits: int, rrt_tolerance: float = DEFAULT_RRT_TOLERANCE
) -> list[SummaryRow]:
    """汇总表（峰 x 批号）的各行：页面上显示的和导出的 Excel 是同一张表。

    同时给每个样品定下在表里的列名（Sample.column），格子的顺序和样品顺序一致。
    rrt_tolerance 是未命名峰并行的 RRT 容差（见 _workbook.unnamed_rows）。
    """
    assign_columns(samples)
    return summary_table(samples, rrt_digits, pct_decimals(samples), rrt_tolerance)


__all__ = [
    "BLANK",
    "CORNER",
    "DEFAULT_MAIN",
    "DEFAULT_RRT_DIGITS",
    "DEFAULT_RRT_TOLERANCE",
    "MAX_RRT_TOLERANCE",
    "ParseError",
    "Peak",
    "Sample",
    "SummaryRow",
    "build_workbook",
    "build_workbook_bytes",
    "main_name_list",
    "name_key",
    "peak_category",
    "pct_decimals",
    "sample_from_table",
    "summarize",
    "summary_rows",
]
