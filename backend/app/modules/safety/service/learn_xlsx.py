"""safety 模块的 Excel 导出工具（L4-05）：跨模块不 import hr 的实现，照写一份。

openpyxl 已在依赖里；文件名中文化的响应头写法与 hr/xlsx_utils.py 一致。
"""

from __future__ import annotations

from io import BytesIO
from typing import Any
from urllib.parse import quote

from fastapi.responses import StreamingResponse

XLSX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def xlsx_response(wb: Any, filename: str) -> StreamingResponse:
    """openpyxl 工作簿 → xlsx 下载响应（统一保存/媒体类型/文件名头）。"""
    buf = BytesIO()
    wb.save(buf)
    buf.seek(0)
    ascii_fallback = filename.encode("ascii", "ignore").decode() or "export.xlsx"
    return StreamingResponse(
        buf,
        media_type=XLSX_MEDIA_TYPE,
        headers={
            "Content-Disposition": (
                f'attachment; filename="{ascii_fallback}"; filename*=utf-8\'\'{quote(filename)}'
            )
        },
    )


def write_sheet(ws: Any, headers: list[str], rows: list[list[Any]]) -> None:
    """写表头（加粗居中）与数据行；None → ""，其余 str() 落格。"""
    from openpyxl.styles import Alignment, Font  # noqa: PLC0415

    for col_idx, header in enumerate(headers, 1):
        cell = ws.cell(row=1, column=col_idx, value=header)
        cell.font = Font(bold=True)
        cell.alignment = Alignment(horizontal="center")
    for row_idx, row in enumerate(rows, 2):
        for col_idx, val in enumerate(row, 1):
            ws.cell(row=row_idx, column=col_idx, value="" if val is None else str(val))
