"""峰结果汇总 API 路由：Empower 导出 PDF 的峰表 → RRT / % 面积（解析预览 + 导出 Excel，不落库）。

与图谱解析（_chromatograms.py，截图走 MinerU、结果预填进任务）不同，这里不碰检验任务，
只是把多份 PDF 的峰表汇成一张表；不保存任何记录，导出时按当前设置重新解析同一批文件。
"""

import asyncio
from datetime import datetime
from io import BytesIO
from urllib.parse import quote

from fastapi import Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import JSONResponse, StreamingResponse

from app.core.response import success_response
from app.modules.quality.api._common import router
from app.modules.quality.schemas import (
    PeakResultFailureOut,
    PeakResultNoteOut,
    PeakResultPeakOut,
    PeakResultSampleOut,
    PeakResultsOut,
    PeakSummaryRowOut,
)
from app.modules.quality.service.peak_results import (
    DEFAULT_MAIN,
    DEFAULT_RRT_DIGITS,
    DEFAULT_RRT_TOLERANCE,
    MAX_RRT_TOLERANCE,
    Sample,
    SummaryRow,
    build_workbook_bytes,
    main_name_list,
    pct_decimals,
    peak_category,
    summarize,
    summary_rows,
)
from app.platform.identity.models import User
from app.platform.permission.deps import require_permission

MAX_FILES = 50
MAX_UPLOAD_BYTES = 20 * 1024 * 1024
XLSX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
TOLERANCE_DESCRIPTION = "未命名峰的 RRT 相差不超过多少算同一个峰、并在汇总表的同一行（0 = 要 RRT 完全相同）"


def _settings(main_name: str, rrt_digits: int, rrt_tolerance: float) -> tuple[str, int, float]:
    """校验并整理计算设置：主峰名称至少要有一个名字（可以填多个，逗号隔开）；小数位和容差的范围交给 FastAPI 按参数约束校验。"""
    name = main_name.strip()
    if not main_name_list(name):
        raise HTTPException(status_code=422, detail="主峰名称不能为空")
    return name, rrt_digits, rrt_tolerance


async def _collect(files: list[UploadFile]) -> tuple[list[tuple[str, bytes]], list[tuple[str, str]]]:
    """读出上传内容，分成「可解析」与「失败」两堆；单份不合格不拖累其余。

    只读进内存、不写磁盘：服务器上不落任何用户文件。
    """
    if not files:
        raise HTTPException(status_code=422, detail="请至少选择一份 PDF")
    if len(files) > MAX_FILES:
        raise HTTPException(status_code=413, detail=f"一次最多处理 {MAX_FILES} 份 PDF")
    uploads: list[tuple[str, bytes]] = []
    failures: list[tuple[str, str]] = []
    for f in files:
        name = f.filename or "未命名.pdf"
        if not name.lower().endswith(".pdf"):
            failures.append((name, "仅支持 PDF 文件"))
            continue
        data = await f.read()
        if not data:
            failures.append((name, "文件内容为空"))
        elif len(data) > MAX_UPLOAD_BYTES:
            failures.append((name, f"文件超过 {MAX_UPLOAD_BYTES // (1024 * 1024)}MB"))
        else:
            uploads.append((name, data))
    return uploads, failures


def _sample_out(s: Sample) -> PeakResultSampleOut:
    """样品 → 响应模型；峰的类别在这里定（主峰 / 已命名峰 / 未命名峰）。"""
    return PeakResultSampleOut(
        label=s.label,
        column=s.column,
        filename=s.filename,
        pages=s.pages,
        collected_at=s.collected_at,
        collected_raw=s.collected_raw,
        main_name=s.main_name,
        main_rt=s.main.rt,
        rrt_digits=s.rrt_digits,
        rt_decimals=s.rt_decimals,
        pct_decimals=s.pct_decimals,
        peak_count=len(s.peaks),
        peak_range=s.peak_range,
        area_sum=s.area_sum,
        report_total_area=s.report_total_area,
        pct_sum=s.pct_sum,
        status=s.status,
        notes=[PeakResultNoteOut(level=level, text=text) for level, text in s.notes],
        peaks=[
            PeakResultPeakOut(
                no=p.no, name=p.name, category=peak_category(p, s), rt=p.rt, rrt=p.rrt,
                pct_area=p.pct_area, area=p.area,
            )
            for p in s.peaks
        ],
    )


def _summary_out(row: SummaryRow) -> PeakSummaryRowOut:
    """汇总表的一行 → 响应模型（带别名：同一个峰在报告里的其它写法）。"""
    return PeakSummaryRowOut(label=row.label, name=row.name, cells=row.cells, is_main=row.is_main, aliases=row.aliases)


@router.post("/lc/peak-results/parse", summary="峰结果汇总：上传 Empower 导出的 PDF，解析峰表并计算 RRT（仅预览，不落库）")
async def parse_peak_results(
    files: list[UploadFile] = File(..., description="Empower 导出的峰结果 PDF，可多选"),
    main_name: str = Form(
        default=DEFAULT_MAIN, min_length=1, max_length=100,
        description="主峰名称，可填多个（逗号隔开，报告里的峰名和其中任何一个一致就算，不分大小写和标点）",
    ),
    rrt_digits: int = Form(default=DEFAULT_RRT_DIGITS, ge=0, le=6, description="RRT 保留几位小数"),
    rrt_tolerance: float = Form(
        default=DEFAULT_RRT_TOLERANCE, ge=0, le=MAX_RRT_TOLERANCE, description=TOLERANCE_DESCRIPTION
    ),
    _user: User = Depends(require_permission("quality:lc:upload")),
) -> JSONResponse:
    name, digits, tolerance = _settings(main_name, rrt_digits, rrt_tolerance)
    uploads, failures = await _collect(files)
    # 解析是同步的 CPU 活（pdfplumber 读字、切格），放线程里跑，免得卡住事件循环
    samples, parse_failures = await asyncio.to_thread(summarize, uploads, name, digits)
    # 先算汇总表：样品在表里的列名（批号）也是在这一步定下的，下面的样品和汇总表要用的同一套
    rows = summary_rows(samples, digits, tolerance)
    out = PeakResultsOut(
        main_name=name,
        rrt_digits=digits,
        rrt_tolerance=tolerance,
        pct_decimals=pct_decimals(samples),
        samples=[_sample_out(s) for s in samples],
        summary=[_summary_out(r) for r in rows],
        failures=[PeakResultFailureOut(filename=f, reason=r) for f, r in failures + parse_failures],
    )
    return success_response(data=out.model_dump(mode="json"))


@router.post("/lc/peak-results/export", summary="峰结果汇总：按当前设置导出 Excel（重新解析上传的 PDF，不落库）")
async def export_peak_results(
    files: list[UploadFile] = File(..., description="同解析接口：Empower 导出的峰结果 PDF，可多选"),
    main_name: str = Form(
        default=DEFAULT_MAIN, min_length=1, max_length=100,
        description="主峰名称，可填多个（逗号隔开，报告里的峰名和其中任何一个一致就算，不分大小写和标点）",
    ),
    rrt_digits: int = Form(default=DEFAULT_RRT_DIGITS, ge=0, le=6, description="RRT 保留几位小数"),
    rrt_tolerance: float = Form(
        default=DEFAULT_RRT_TOLERANCE, ge=0, le=MAX_RRT_TOLERANCE, description=TOLERANCE_DESCRIPTION
    ),
    _user: User = Depends(require_permission("quality:lc:upload")),
) -> StreamingResponse:
    name, digits, tolerance = _settings(main_name, rrt_digits, rrt_tolerance)
    uploads, failures = await _collect(files)
    samples, parse_failures = await asyncio.to_thread(summarize, uploads, name, digits)
    if not samples:
        detail = "没有解析出任何样品，无法导出"
        if failures or parse_failures:
            detail += f"：{(failures + parse_failures)[0][1]}"
        raise HTTPException(status_code=422, detail=detail)
    content = await asyncio.to_thread(
        build_workbook_bytes, samples, failures + parse_failures, name, digits, tolerance
    )
    # 中文文件名用 RFC 5987 filename* 编码（latin-1 头编不了中文）
    filename = quote(f"液相峰结果汇总_{datetime.now():%Y%m%d_%H%M%S}.xlsx")
    return StreamingResponse(
        BytesIO(content),
        media_type=XLSX_MEDIA_TYPE,
        headers={"Content-Disposition": f"attachment; filename=\"peak-results.xlsx\"; filename*=UTF-8''{filename}"},
    )
