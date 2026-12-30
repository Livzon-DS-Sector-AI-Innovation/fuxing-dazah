"""QA COA HTTP API：产品/客户标准配置、docx 导入预览、出具登记（含复制到其它
模板）、矩阵透视、模板标注与回填、生成留档与验证、扫描件校验报告。

挂在 QA 模块路由下（``/api/v1/qa/coa``）。读取放行模块全域读码
``qa:all:read``、COA 专用读码或 coa 写码（写权限隐含读）；上传文件的验证与
校验走单独的 ``qa:coa:verify``。
"""

from __future__ import annotations

import asyncio
import uuid
from html import escape
from string import Template
from typing import Any, Literal

from fastapi import APIRouter, Depends, File, Form, Query, UploadFile
from fastapi.responses import HTMLResponse, Response, StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.exceptions import AppException
from app.core.response import paginated_response, success_response
from app.modules.qa import file_service
from app.modules.qa.api._deps import coa_issue, coa_manage, coa_read, coa_verify
from app.modules.qa.schemas.coa import (
    CoaCopyReportIn,
    CoaMethodValuesIn,
    CoaMigrateReportsIn,
    CoaProductCreate,
    CoaProductFieldsReplace,
    CoaProductUpdate,
    CoaReportCreate,
    CoaReportUpdate,
    CoaSerialSetIn,
    CoaSpecMethodsSave,
    CoaStandardCreate,
    CoaStandardFieldsReplace,
    CoaStandardItemsReplace,
    CoaStandardUpdate,
    CoaTemplateBindingIn,
)
from app.modules.qa.service import coa as service
from app.platform.identity.models import User

router = APIRouter()


# ───────────────────────── 产品 ─────────────────────────


@router.get("/coa/products", summary="COA 产品列表")
async def list_products(
    user: User = Depends(coa_read),
    db: AsyncSession = Depends(get_db),
    active_only: bool = Query(default=False, description="只看启用产品"),
) -> Any:
    return success_response(
        data=await service.list_products(db, active_only=active_only)
    )


@router.post("/coa/products", summary="新增 COA 产品", status_code=201)
async def create_product(
    payload: CoaProductCreate,
    user: User = Depends(coa_manage),
    db: AsyncSession = Depends(get_db),
) -> Any:
    return success_response(
        data=await service.create_product(db, payload, user), status_code=201
    )


@router.patch("/coa/products/{product_id}", summary="编辑 COA 产品")
async def update_product(
    payload: CoaProductUpdate,
    product_id: uuid.UUID,
    user: User = Depends(coa_manage),
    db: AsyncSession = Depends(get_db),
) -> Any:
    return success_response(
        data=await service.update_product(db, product_id, payload, user)
    )


@router.get(
    "/coa/products/{product_id}/fields", summary="产品批次信息字段配置列表"
)
async def list_product_fields(
    product_id: uuid.UUID,
    user: User = Depends(coa_read),
    db: AsyncSession = Depends(get_db),
) -> Any:
    return success_response(
        data=await service.list_product_fields(db, product_id)
    )


@router.put(
    "/coa/products/{product_id}/fields",
    summary="产品批次信息字段配置全量替换",
)
async def replace_product_fields(
    payload: CoaProductFieldsReplace,
    product_id: uuid.UUID,
    user: User = Depends(coa_manage),
    db: AsyncSession = Depends(get_db),
) -> Any:
    return success_response(
        data=await service.replace_product_fields(db, product_id, payload, user)
    )


# ───────────────────────── 客户标准 ─────────────────────────


@router.get("/coa/standards", summary="客户标准列表")
async def list_standards(
    user: User = Depends(coa_read),
    db: AsyncSession = Depends(get_db),
    product_id: uuid.UUID | None = Query(default=None, description="按产品过滤"),
    active_only: bool = Query(default=False, description="只看启用标准"),
) -> Any:
    return success_response(
        data=await service.list_standards(
            db, product_id=product_id, active_only=active_only
        )
    )


@router.get("/coa/standards/{standard_id}", summary="客户标准详情（含项目）")
async def get_standard(
    standard_id: uuid.UUID,
    user: User = Depends(coa_read),
    db: AsyncSession = Depends(get_db),
) -> Any:
    return success_response(data=await service.get_standard_detail(db, standard_id))


@router.post("/coa/standards", summary="新建客户标准（含首批项目）", status_code=201)
async def create_standard(
    payload: CoaStandardCreate,
    user: User = Depends(coa_manage),
    db: AsyncSession = Depends(get_db),
) -> Any:
    return success_response(
        data=await service.create_standard(db, payload, user), status_code=201
    )


@router.patch("/coa/standards/{standard_id}", summary="编辑客户标准头")
async def update_standard(
    payload: CoaStandardUpdate,
    standard_id: uuid.UUID,
    user: User = Depends(coa_manage),
    db: AsyncSession = Depends(get_db),
) -> Any:
    return success_response(
        data=await service.update_standard(db, standard_id, payload, user)
    )


@router.delete("/coa/standards/{standard_id}", summary="删除客户标准")
async def delete_standard(
    standard_id: uuid.UUID,
    user: User = Depends(coa_manage),
    db: AsyncSession = Depends(get_db),
) -> Any:
    await service.delete_standard(db, standard_id, user)
    return success_response(data=None)


@router.get("/coa/spec-documents", summary="可选的质量标准台账（启用且已设当前版本）")
async def list_spec_documents(
    user: User = Depends(coa_read),
    db: AsyncSession = Depends(get_db),
) -> Any:
    return success_response(data=await service.list_spec_documents(db))


@router.get(
    "/coa/standards/{standard_id}/spec-methods",
    summary="客户标准各项目已保存的检验方法 SOP 号，以及依据的质量标准现状",
)
async def get_standard_spec_methods(
    standard_id: uuid.UUID,
    user: User = Depends(coa_read),
    db: AsyncSession = Depends(get_db),
) -> Any:
    return success_response(data=await service.get_spec_methods(db, standard_id))


@router.post(
    "/coa/standards/{standard_id}/spec-methods/align",
    summary="按质量标准给各项目找检验方法（先按名字对，其余交给 AI；提案不落库，人工确认后保存）",
)
async def align_standard_spec_methods(
    standard_id: uuid.UUID,
    user: User = Depends(coa_manage),
    db: AsyncSession = Depends(get_db),
) -> Any:
    return success_response(data=await service.align_spec_methods(db, standard_id))


@router.put(
    "/coa/standards/{standard_id}/spec-methods",
    summary="保存各项目的检验方法 SOP 号（对齐结果或手工填写）",
)
async def save_standard_spec_methods(
    payload: CoaSpecMethodsSave,
    standard_id: uuid.UUID,
    user: User = Depends(coa_manage),
    db: AsyncSession = Depends(get_db),
) -> Any:
    data = await service.save_spec_methods(
        db,
        standard_id,
        items=[(item.item_id, item.method_codes) for item in payload.items],
        spec_version_id=payload.spec_version_id,
        user=user,
    )
    return success_response(data=data)


@router.put(
    "/coa/standards/{standard_id}/fields",
    summary="标准批次信息字段覆盖全量替换（与产品默认解耦）",
)
async def replace_standard_fields(
    payload: CoaStandardFieldsReplace,
    standard_id: uuid.UUID,
    user: User = Depends(coa_manage),
    db: AsyncSession = Depends(get_db),
) -> Any:
    return success_response(
        data=await service.replace_standard_fields(db, standard_id, payload, user)
    )


@router.delete(
    "/coa/standards/{standard_id}/fields",
    summary="恢复产品默认批次信息字段（删标准覆盖）",
)
async def restore_standard_fields(
    standard_id: uuid.UUID,
    user: User = Depends(coa_manage),
    db: AsyncSession = Depends(get_db),
) -> Any:
    return success_response(data=await service.restore_standard_fields(db, standard_id))


@router.put("/coa/standards/{standard_id}/items", summary="标准项目全量替换")
async def replace_items(
    payload: CoaStandardItemsReplace,
    standard_id: uuid.UUID,
    user: User = Depends(coa_manage),
    db: AsyncSession = Depends(get_db),
) -> Any:
    return success_response(
        data=await service.replace_items(db, standard_id, payload, user)
    )


@router.post(
    "/coa/standards/import-preview",
    summary="docx 导入预览：客户标准草稿（不落库）",
)
async def import_standard_preview(
    user: User = Depends(coa_manage),
    db: AsyncSession = Depends(get_db),
    file: UploadFile = File(description="COA docx 报告文件"),
) -> Any:
    data = await file.read()
    return success_response(
        data=await service.import_standard_preview(
            db, data, filename=file.filename or "coa.docx"
        )
    )


# ───────────────────────── 模板标注 ─────────────────────────


@router.put(
    "/coa/standards/{standard_id}/template",
    summary="上传/替换 COA 模板 docx（换文件后原标注作废）",
)
async def upload_template(
    standard_id: uuid.UUID,
    user: User = Depends(coa_manage),
    db: AsyncSession = Depends(get_db),
    file: UploadFile = File(description="COA 模板 docx"),
) -> Any:
    data = await file.read()
    return success_response(
        data=await service.upload_template(
            db,
            standard_id,
            data,
            filename=file.filename,
            content_type=file.content_type,
            user=user,
        )
    )


@router.get(
    "/coa/standards/{standard_id}/template",
    summary="COA 模板状态、网格与已确认的标注",
)
async def get_template(
    standard_id: uuid.UUID,
    user: User = Depends(coa_read),
    db: AsyncSession = Depends(get_db),
) -> Any:
    return success_response(data=await service.get_template(db, standard_id))


@router.get(
    "/coa/standards/{standard_id}/template/file",
    summary="下载 COA 模板原件（上传时的 docx）",
)
async def download_template_file(
    standard_id: uuid.UUID,
    user: User = Depends(coa_read),
    db: AsyncSession = Depends(get_db),
) -> Any:
    data, filename = await service.download_template(db, standard_id)
    return StreamingResponse(
        iter([data]),
        media_type=service.COA_DOCX_MIME,
        headers={
            "Content-Disposition": file_service.content_disposition("attachment", filename)
        },
    )


@router.post(
    "/coa/standards/{standard_id}/template/annotate",
    summary="AI 标注模板数据位（提案，不落库；保存前须人工确认）",
)
async def annotate_template(
    standard_id: uuid.UUID,
    user: User = Depends(coa_manage),
    db: AsyncSession = Depends(get_db),
) -> Any:
    return success_response(data=await service.annotate_template(db, standard_id))


@router.put(
    "/coa/standards/{standard_id}/template/binding",
    summary="保存人工确认后的模板标注",
)
async def save_template_binding(
    payload: CoaTemplateBindingIn,
    standard_id: uuid.UUID,
    user: User = Depends(coa_manage),
    db: AsyncSession = Depends(get_db),
) -> Any:
    return success_response(
        data=await service.save_template_binding(db, standard_id, payload, user)
    )


# ───────────────────────── 出具登记 ─────────────────────────


@router.get("/coa/reports", summary="出具登记列表（按产品）")
async def list_reports(
    user: User = Depends(coa_read),
    db: AsyncSession = Depends(get_db),
    product_id: uuid.UUID = Query(description="产品 id"),
) -> Any:
    return success_response(data=await service.list_reports(db, product_id))


@router.get("/coa/reports/matrix", summary="产品维度矩阵（所有 COA × 所有项目）")
async def report_matrix(
    user: User = Depends(coa_read),
    db: AsyncSession = Depends(get_db),
    product_id: uuid.UUID = Query(description="产品 id"),
    standard_id: list[uuid.UUID] | None = Query(
        default=None, description="按标准筛列（可多个）"
    ),
) -> Any:
    return success_response(
        data=await service.matrix(db, product_id, standard_ids=standard_id)
    )


@router.get(
    "/coa/reports/search",
    summary="按批号/流水号检索出具记录（跨产品、跨模板）",
)
async def search_reports(
    user: User = Depends(coa_read),
    db: AsyncSession = Depends(get_db),
    q: str = Query(
        ...,
        min_length=1,
        max_length=64,
        description="批号或流水号；批号返回该批次全部模板记录，流水号全产品共用、通常只回一条",
    ),
    limit: int = Query(
        default=50, ge=1, le=200, description="相似匹配最多返回条数"
    ),
) -> Any:
    return success_response(data=await service.search_reports(db, q, limit=limit))


@router.get(
    "/coa/reports/method-items",
    summary="按批号定位要填的项目（该批次所有登记记录里的格；给了检验方法就只认挂这个方法的）",
)
async def method_items(
    user: User = Depends(coa_read),
    db: AsyncSession = Depends(get_db),
    q: str = Query(..., min_length=1, max_length=64, description="批号"),
    method: str | None = Query(
        default=None,
        max_length=32,
        description="检验方法 SOP 号，如 5246 或 SOP.03.5246；不传=该批次的全部项目",
    ),
) -> Any:
    return success_response(data=await service.method_items(db, q, method))


@router.post(
    "/coa/reports/method-values",
    summary="提交一批结果，写进该批次所有含这些项目的登记记录（给了检验方法就只认挂这个方法的）",
)
async def submit_method_values(
    payload: CoaMethodValuesIn,
    user: User = Depends(coa_issue),
    db: AsyncSession = Depends(get_db),
) -> Any:
    return success_response(data=await service.submit_method_values(db, payload, user))


@router.get(
    "/coa/reports/{report_id}/logs",
    summary="一份 COA 登记的登记/编辑/作废记录（出具与重开看生成留档）",
)
async def list_report_logs(
    report_id: uuid.UUID,
    user: User = Depends(coa_read),
    db: AsyncSession = Depends(get_db),
) -> Any:
    return success_response(data=await service.list_report_changes(db, report_id))


@router.get("/coa/reports/{report_id}", summary="COA 报告详情（含结果值）")
async def get_report(
    report_id: uuid.UUID,
    user: User = Depends(coa_read),
    db: AsyncSession = Depends(get_db),
) -> Any:
    return success_response(data=await service.get_report_detail(db, report_id))


@router.post(
    "/coa/reports",
    summary="出具登记（手工/导入统一落库；业务键=产品+模板+批号，batch_data=模板动态批次字段）",
    status_code=201,
)
async def create_report(
    payload: CoaReportCreate,
    user: User = Depends(coa_issue),
    db: AsyncSession = Depends(get_db),
) -> Any:
    return success_response(
        data=await service.create_report(db, payload, user), status_code=201
    )


@router.patch("/coa/reports/{report_id}", summary="编辑 COA 报告")
async def update_report(
    payload: CoaReportUpdate,
    report_id: uuid.UUID,
    user: User = Depends(coa_issue),
    db: AsyncSession = Depends(get_db),
) -> Any:
    return success_response(
        data=await service.update_report(db, report_id, payload, user)
    )


@router.delete("/coa/reports/{report_id}", summary="作废 COA 报告")
async def delete_report(
    report_id: uuid.UUID,
    user: User = Depends(coa_issue),
    db: AsyncSession = Depends(get_db),
) -> Any:
    await service.delete_report(db, report_id, user)
    return success_response(data=None)


@router.post(
    "/coa/reports/{report_id}/copy",
    summary="复制到其它模板：把若干格登记到同产品另一模板的同批号记录"
    "（没有就新建、流水号选填；已有只覆盖这些格）",
)
async def copy_report(
    payload: CoaCopyReportIn,
    report_id: uuid.UUID,
    user: User = Depends(coa_issue),
    db: AsyncSession = Depends(get_db),
) -> Any:
    return success_response(data=await service.copy_report(db, report_id, payload, user))


@router.post(
    "/coa/standards/{standard_id}/migrate-reports",
    summary="更新版本迁入：把这个标准接替的旧版本里未出报的登记移过来"
    "（字段对应由调用方给，对不上的格不迁；旧记录作废）",
)
async def migrate_reports(
    payload: CoaMigrateReportsIn,
    standard_id: uuid.UUID,
    user: User = Depends(coa_manage),
    db: AsyncSession = Depends(get_db),
) -> Any:
    return success_response(
        data=await service.migrate_predecessor_reports(db, standard_id, payload, user)
    )


@router.post(
    "/coa/reports/import-preview",
    summary="docx 导入预览：标准匹配 + 项目对齐 + 值预填（不落库）",
)
async def import_report_preview(
    user: User = Depends(coa_issue),
    db: AsyncSession = Depends(get_db),
    file: UploadFile = File(description="COA docx 报告文件"),
    standard_id: uuid.UUID | None = Query(
        default=None, description="显式指定标准（缺省按报告编号自动匹配）"
    ),
) -> Any:
    data = await file.read()
    return success_response(
        data=await service.import_report_preview(
            db, data, standard_id=standard_id, filename=file.filename or "coa.docx"
        )
    )


@router.get(
    "/coa/serial/current",
    summary="当前流水号：全产品共用的当日流水号进度（今天已用到的号、下一份将拿到的号）",
)
async def get_serial_current(
    user: User = Depends(coa_read), db: AsyncSession = Depends(get_db)
) -> Any:
    return success_response(data=await service.current_serial_status(db))


@router.put(
    "/coa/serial/current",
    summary="手动设置当前流水号：今天的号、不低于今天已用到的号；下一份出具拿它的下一个号",
)
async def set_serial_current(
    payload: CoaSerialSetIn,
    user: User = Depends(coa_issue),
    db: AsyncSession = Depends(get_db),
) -> Any:
    return success_response(data=await service.set_current_serial(db, payload.serial_no, user))


@router.post(
    "/coa/reports/{report_id}/serial",
    summary="生成流水号：系统按「当天日期 + 全产品当日序号」编号并写回报告（出具前的独立一步）",
)
async def generate_report_serial(
    report_id: uuid.UUID,
    user: User = Depends(coa_issue),
    db: AsyncSession = Depends(get_db),
    reissue: bool = Query(default=False, description="true=重开：已有流水号也换新号"),
) -> Any:
    return success_response(
        data={"serial_no": await service.generate_report_serial(db, report_id, user, reissue=reissue)}
    )


@router.post(
    "/coa/reports/{report_id}/render",
    summary="出具 COA：按模板标注生成 docx（dry_run=true 只预检）；出文件即留档；用记录上现有的流水号；结论按登记结果自动判定",
)
async def render_report(
    report_id: uuid.UUID,
    user: User = Depends(coa_issue),
    db: AsyncSession = Depends(get_db),
    dry_run: bool = Query(default=False, description="true=只返回预检结果，不生成文件"),
    conclusion: Literal["positive", "negative"] | None = Query(
        default=None, description="人工指定结论；不传按系统判定（判不符合时不能指定 positive）"
    ),
) -> Any:
    if dry_run:
        return success_response(data=await service.check_report_render(db, report_id, conclusion))
    data, filename, _check = await service.render_report_docx(db, report_id, user, conclusion)
    return StreamingResponse(
        iter([data]),
        media_type=service.COA_DOCX_MIME,
        headers={
            "Content-Disposition": file_service.content_disposition("attachment", filename)
        },
    )


@router.get(
    "/coa/reports/{report_id}/print",
    summary="COA 快速打印：生成 PDF 供浏览器直接打开打印（转换结果有缓存；出文件即留档）",
)
async def print_report(
    report_id: uuid.UUID,
    user: User = Depends(coa_issue),
    db: AsyncSession = Depends(get_db),
    conclusion: Literal["positive", "negative"] | None = Query(
        default=None, description="人工指定结论；不传按系统判定"
    ),
) -> Response:
    try:
        data, filename = await service.render_report_pdf(db, report_id, user, conclusion)
    except AppException as exc:
        # 这个地址是在新标签页里直接打开的：给人一页看得懂的提示，而不是一段 JSON
        return _print_error_page(exc)
    return Response(
        content=data,
        media_type=service.COA_PDF_MIME,
        headers={
            # 同一个地址在数据改过之后必须拿到新的：不让浏览器缓存
            "Cache-Control": "no-store",
            "Content-Disposition": file_service.content_disposition("inline", filename),
            "X-Content-Type-Options": "nosniff",
        },
    )


# 新标签页里直接打开的地址，出错时给一页看得懂的提示。不引任何外部资源，内网离线也能显示。
_PRINT_ERROR_PAGE = Template(
    """<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<title>COA 打印版没有生成</title>
<style>
  body { margin: 0; background: #f5f6f8; color: #1f2329;
         font-family: -apple-system, "PingFang SC", "Microsoft YaHei", sans-serif; }
  main { max-width: 560px; margin: 12vh auto; padding: 32px 36px; background: #fff;
         border-radius: 8px; box-shadow: 0 1px 3px rgba(0, 0, 0, 0.08); }
  h1 { margin: 0 0 12px; font-size: 18px; }
  p { margin: 0; line-height: 1.7; color: #4a4f55; }
  ul { margin: 10px 0 0; padding-left: 20px; line-height: 1.8; color: #646a73; }
  .hint { margin-top: 18px; font-size: 13px; color: #8f959e; }
</style>
</head>
<body>
<main>
  <h1>COA 打印版没有生成</h1>
  <p>${message}</p>
  ${details}
  <p class="hint">请回到出具登记页处理后重试，或改用「下载 COA」用 Word / WPS 打开后打印。本页可以直接关闭。</p>
</main>
</body>
</html>
"""
)


def _print_error_page(exc: AppException) -> HTMLResponse:
    lines = service.print_failure_lines(exc)
    listing = "".join(f"<li>{escape(line)}</li>" for line in lines)
    details = f"<ul>{listing}</ul>" if lines else ""
    page = _PRINT_ERROR_PAGE.substitute(message=escape(str(exc.message)), details=details)
    return HTMLResponse(
        status_code=exc.status_code,
        content=page,
        headers={"Cache-Control": "no-store"},
    )


# ───────────────────────── 生成留档、验证与校验报告 ─────────────────────────


@router.get("/coa/renders", summary="COA 生成留档列表（每次生成一条，新的在前）")
async def list_renders(
    user: User = Depends(coa_read),
    db: AsyncSession = Depends(get_db),
    product_id: uuid.UUID | None = Query(default=None, description="按产品筛"),
    report_id: uuid.UUID | None = Query(default=None, description="按报告筛"),
    batch_no: str | None = Query(default=None, description="批号模糊匹配"),
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=200),
) -> Any:
    items, total = await service.list_renders(
        db,
        product_id=product_id,
        report_id=report_id,
        batch_no=batch_no,
        page=page,
        page_size=page_size,
    )
    return paginated_response(items, page, page_size, total)


@router.get("/coa/renders/{record_id}/file", summary="下载留档的系统原件")
async def download_render_file(
    record_id: uuid.UUID,
    user: User = Depends(coa_read),
    db: AsyncSession = Depends(get_db),
) -> Any:
    record = await service.get_render_record_or_404(db, record_id)
    data = await asyncio.to_thread(service.read_render_file, record)
    if data is None:
        raise AppException(status_code=409, message="留档原件已不在存储里")
    return StreamingResponse(
        iter([data]),
        media_type=service.COA_DOCX_MIME,
        headers={
            "Content-Disposition": file_service.content_disposition(
                "attachment", record.filename
            )
        },
    )


@router.post("/coa/renders/verify", summary="COA 验证：上传一份 docx，比对系统留档")
async def verify_render(
    user: User = Depends(coa_verify),
    db: AsyncSession = Depends(get_db),
    file: UploadFile = File(description="待验证的 COA docx"),
    report_id: uuid.UUID | None = Form(
        default=None, description="指定报告时只跟它的留档比；不指定按文件里的批号找"
    ),
) -> Any:
    data = await file.read()
    return success_response(
        data=await service.verify_docx(
            db, data, filename=file.filename, report_id=report_id
        )
    )


@router.post(
    "/coa/scans/verify",
    summary="校验报告：上传盖章签字后的 COA 扫描件 PDF，对照客户标准校验（不落库）",
)
async def verify_scans(
    user: User = Depends(coa_verify),
    db: AsyncSession = Depends(get_db),
    files: list[UploadFile] = File(description="COA 扫描件 PDF，可多份"),
    standard_id: uuid.UUID | None = Form(
        default=None,
        description="指定客户标准（缺省按报告编号自动匹配）；只允许单份文件",
    ),
) -> Any:
    if standard_id is not None and len(files) != 1:
        raise AppException(status_code=400, message="指定客户标准时一次只能校验一份文件")
    batch: list[tuple[str, bytes]] = []
    for upload in files:
        batch.append((upload.filename or "scan.pdf", await upload.read()))
    return success_response(
        data=await service.verify_scans(db, batch, standard_id=standard_id)
    )
