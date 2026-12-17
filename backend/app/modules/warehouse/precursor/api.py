"""易制毒三表 HTTP 路由（/api/v1/warehouse/precursor/*）。

按需求不设专门权限码：登录即可用（同 superagent/api.py 的 RequireUser 口径）。
只做入参、依赖注入、调用 service、返回统一响应/文件。入库表 / 出库表按流水列出，
月度平衡表直接读飞书「月度平衡表」的数据。导出有两种：实时读飞书生成（GET），
或按前端保存的报表数据排版（POST，不读飞书）。生成的是当月平衡表时，响应发出后
在后台提醒各签名人去飞书表里签字。
"""

from __future__ import annotations

from datetime import date
from typing import Literal
from urllib.parse import quote

from fastapi import APIRouter, BackgroundTasks, HTTPException, Query
from fastapi.responses import JSONResponse, Response

from app.core.response import success_response
from app.modules.warehouse.precursor import service
from app.modules.warehouse.precursor.errors import (
    PrecursorConfigError,
    PrecursorFeishuError,
)
from app.modules.warehouse.precursor.feishu_reader import resolve_config
from app.modules.warehouse.precursor.schemas import (
    PrecursorConfigResponse,
    PrecursorReportResponse,
)
from app.modules.warehouse.precursor.service import (
    PrecursorPayloadError,
    PrecursorPeriodError,
    validate_period,
)
from app.platform.permission.deps import RequireUser

router = APIRouter(prefix="/precursor", tags=["warehouse-precursor"])

ExportSheet = Literal["inbound", "outbound", "balance", "stock", "all"]
_XLSX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _period(start_date: date, end_date: date) -> None:
    """时间段校验失败 → 422。"""
    try:
        validate_period(start_date, end_date)
    except PrecursorPeriodError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def _sheets(sheet: ExportSheet) -> tuple[str, ...]:
    """``all`` = 入库表 + 出库表 + 平衡表 + 现存量。"""
    return () if sheet == "all" else (sheet,)


def _xlsx(content: bytes, filename: str) -> Response:
    return Response(
        content=content,
        media_type=_XLSX_MEDIA_TYPE,
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}"},
    )


@router.get("/config", summary="易制毒三表配置状态")
async def get_config(*, _user: RequireUser) -> JSONResponse:
    view = resolve_config()
    return success_response(
        PrecursorConfigResponse(
            configured=view.configured,
            missing=list(view.missing),
            base_token_masked=view.base_token_masked,
            inbound_table_id=view.inbound.table_id if view.inbound else None,
            outbound_table_id=view.outbound.table_id if view.outbound else None,
            balance_table_id=view.balance.table_id if view.balance else None,
            material_names=list(view.material_names),
        ).model_dump(mode="json")
    )


@router.get("/reports", summary="按时间段生成易制毒入库表/出库表/平衡表（平衡表读飞书月度平衡表）")
async def get_report(
    start_date: date = Query(..., description="开始日期"),
    end_date: date = Query(..., description="结束日期（含）"),
    *,
    background: BackgroundTasks,
    _user: RequireUser,
) -> JSONResponse:
    _period(start_date, end_date)
    try:
        report = await service.generate_report(start_date, end_date)
    except PrecursorConfigError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except PrecursorFeishuError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    payload = PrecursorReportResponse.model_validate(report)
    # 生成的是当月平衡表：响应之后由仓储机器人提醒各签名人，不让人等到消息发完才出表
    if (plan := service.plan_sign_reminders(report)) is not None:
        background.add_task(service.send_sign_reminders, plan, user_id=_user.id)
        payload.sign_reminder = service.sign_reminder_summary(plan)
    return success_response(payload.model_dump(mode="json"))


@router.get("/reports/export", summary="实时读飞书生成并导出易制毒三表 Excel")
async def export_report(
    start_date: date = Query(..., description="开始日期"),
    end_date: date = Query(..., description="结束日期（含）"),
    sheet: ExportSheet = Query("all", description="导出哪张表；all = 入库表+出库表+平衡表+现存量"),
    *,
    _user: RequireUser,
) -> Response:
    _period(start_date, end_date)
    try:
        content, filename = await service.export_report(start_date, end_date, _sheets(sheet))
    except PrecursorConfigError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except PrecursorFeishuError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return _xlsx(content, filename)


@router.post("/reports/export", summary="按前端已保存的报表数据导出易制毒三表 Excel（不读飞书）")
async def export_saved_report(
    payload: PrecursorReportResponse,
    sheet: ExportSheet = Query("all", description="导出哪张表；all = 入库表+出库表+平衡表+现存量"),
    *,
    _user: RequireUser,
) -> Response:
    """请求体是 ``GET /reports`` 返回过、由前端保存在本地的报表数据：导出件与页面所见一致。"""
    _period(payload.start_date, payload.end_date)
    try:
        content, filename = service.export_saved_report(payload, _sheets(sheet))
    except PrecursorPayloadError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return _xlsx(content, filename)
