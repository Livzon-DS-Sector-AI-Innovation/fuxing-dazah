"""员工电子证件资料库接口：台账 / 员工视图 / 上传换证 / 原件调阅 / 应交配置 / 调阅记录。"""

from datetime import date
from typing import Any
from uuid import UUID

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Query,
    Response,
    UploadFile,
)
from fastapi.responses import JSONResponse, StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.response import paginated_response, success_response
from app.modules.hr.deps import HrAccessContext, get_hr_scope
from app.modules.hr.schemas.employee_certificate import (
    CertificateUpdatePayload,
    RequirementPayload,
)
from app.modules.hr.service import certificate_batch_import as batch_import
from app.modules.hr.service import employee_certificate as cert_service

router = APIRouter(tags=["HR-员工证件"])


async def _read_upload(file: UploadFile) -> tuple[bytes, str | None]:
    data = await file.read()
    if not data:
        raise HTTPException(422, "证件扫描件不能为空")
    return data, file.filename


# ── 台账 / 缺件清单 ──


@router.get("/certificates", summary="证件台账（当前版本；按部门/类别/姓名检索）")
async def list_certificates(
    department: str | None = Query(None),
    category: str | None = Query(None),
    keyword: str | None = Query(None, description="姓名/工号模糊匹配"),
    current_only: bool = Query(True, description="false 时含历史版本"),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    items, total = await cert_service.list_certificates(
        session, hr_scope,
        department=department, category=category, keyword=keyword,
        current_only=current_only, page=page, page_size=page_size,
    )
    return paginated_response(items, page, page_size, total)


@router.get("/certificates/missing", summary="缺件清单（应交未交，HR 催收视图）")
async def list_missing_certificates(
    department: str | None = Query(None),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    rows = await cert_service.list_missing(session, hr_scope, department=department)
    return success_response(data=rows)


@router.get("/certificates/missing/export", summary="导出缺件清单（Excel，按员工汇总为一行）")
async def export_missing_certificates(
    department: str | None = Query(None),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> StreamingResponse:
    """缺件清单导出：与缺件清单接口同口径（应交未交，已排除离职），供 HR 线下催收。

    service 按「员工×类别」逐行输出，这里按员工合并成一行（缺件数 + 明细）。
    """
    from openpyxl import Workbook

    from app.modules.hr.xlsx_utils import write_sheet, xlsx_response

    rows = await cert_service.list_missing(session, hr_scope, department=department)
    grouped: dict[str, dict[str, Any]] = {}
    for r in rows:
        g = grouped.setdefault(r["employee_id"], {**r, "missing": []})
        g["missing"].append(r["category_label"])
    data = [[
        g["employee_name"], g["employee_number"], g["department"],
        "是" if g["is_key_position"] else "否",
        len(g["missing"]), "、".join(g["missing"]),
    ] for g in grouped.values()]

    wb = Workbook()
    ws = wb.active
    assert ws is not None  # 新建工作簿必有活动表
    ws.title = "证件缺件清单"
    write_sheet(ws, ["姓名", "工号", "部门", "重点岗位", "缺件数", "缺件明细"], data)
    # write_sheet 统一落字符串；缺件数写成数字，HR 在 Excel 里才能按它排序/筛选
    for row_idx, g in enumerate(grouped.values(), start=2):
        ws.cell(row=row_idx, column=5, value=len(g["missing"]))
    return xlsx_response(wb, f"证件缺件清单_{date.today().isoformat()}.xlsx")


# ── 应交证件配置 ──


@router.get("/certificates/requirements", summary="应交证件清单配置")
async def list_requirements(session: AsyncSession = Depends(get_db)) -> JSONResponse:
    return success_response(data=await cert_service.list_requirements(session))


@router.post("/certificates/requirements", summary="新增应交证件配置")
async def add_requirement(
    payload: RequirementPayload,
    session: AsyncSession = Depends(get_db),
) -> JSONResponse:
    try:
        row = await cert_service.add_requirement(session, payload.category, payload.applies_to)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return success_response(data=row, message="已新增")


@router.delete("/certificates/requirements/{requirement_id}", summary="删除应交证件配置")
async def delete_requirement(
    requirement_id: UUID,
    session: AsyncSession = Depends(get_db),
) -> JSONResponse:
    try:
        await cert_service.delete_requirement(session, requirement_id)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return success_response(message="已删除")


# ── 员工证件视图 / 上传换证 ──


@router.get("/employees/{employee_id}/certificates", summary="员工证件视图（六类分组+待补交标注）")
async def get_employee_certificates(
    employee_id: UUID,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    try:
        return success_response(data=await cert_service.get_employee_certificates(
            session, hr_scope, employee_id,
        ))
    except ValueError as e:
        raise HTTPException(400, str(e))


@router.post("/employees/{employee_id}/certificates", summary="上传/换证（同类别自动升版本，旧版保留）")
async def upload_certificate(
    employee_id: UUID,
    file: UploadFile = File(..., description="证件扫描件（图片/PDF，≤20MB）"),
    category: str = Form(..., description="证件类别"),
    certificate_name: str | None = Form(None, max_length=128),
    certificate_no: str | None = Form(None, max_length=64),
    issue_date: date | None = Form(None, description="发证日期"),
    expiry_date: date | None = Form(None, description="有效期至（长期有效不填）"),
    is_permanent: bool = Form(False, description="长期有效"),
    remark: str | None = Form(None, max_length=512),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    data, filename = await _read_upload(file)
    try:
        row = await cert_service.upload_certificate(
            session, hr_scope, employee_id,
            file_bytes=data, filename=filename, category=category,
            certificate_name=certificate_name, certificate_no=certificate_no,
            issue_date=issue_date, expiry_date=expiry_date,
            is_permanent=is_permanent, remark=remark,
        )
    except ValueError as e:
        raise HTTPException(400, str(e))
    return success_response(data=row, message="已归档（版本 v{v}）".format(v=row["version_no"]))


# ── 上传即解析（视觉识别预填） ──


@router.post("/certificates/parse", summary="证件扫描件要素识别（视觉模型预填，人工核对）")
async def parse_certificate(
    file: UploadFile = File(..., description="证件扫描件（图片/PDF）"),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    from app.core.file_storage import safe_filename
    from app.modules.hr.service.certificate_vision import (
        CertificateVisionConfigError,
        parse_certificate,
    )

    data, filename = await _read_upload(file)
    ext = safe_filename(filename, "certificate").rsplit(".", 1)[-1].lower()
    try:
        result = await parse_certificate(data, ext)
    except CertificateVisionConfigError:
        raise HTTPException(503, "证件自动识别未配置（需视觉模型网关），请手动填写要素")
    except ValueError as e:
        raise HTTPException(400, str(e))
    return success_response(data=result, message="识别完成，请核对后保存")


# ── 批量导入（逐份上传入暂存 → 逐份识别对人 → 一键确认，两步式） ──


@router.post("/certificates/batch-import/files", summary="证件批量导入上传（单个图片/PDF：校验入暂存，不识别）")
async def batch_import_upload(
    file: UploadFile = File(..., description="证件扫描件（图片/PDF，一次一个）"),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    data = await file.read()
    if not data:
        raise HTTPException(422, "文件不能为空")
    try:
        return success_response(data=batch_import.stage_upload(file.filename, data))
    except ValueError as e:
        raise HTTPException(400, str(e))


@router.post("/certificates/batch-import/files/discard", summary="批量导入移除暂存文件（确认页里删掉的、没导入的）")
async def batch_import_discard(
    payload: batch_import.StagedKeysPayload,
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    return success_response(data={"removed": batch_import.discard_staged(payload.storage_keys)})


@router.post("/certificates/batch-import/recognize", summary="证件批量导入识别（一份暂存文件：逐页识别并判断能否自动归属）")
async def batch_import_recognize(
    payload: batch_import.RecognizePayload,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    return success_response(data=await batch_import.recognize_staged(
        session, hr_scope, key=payload.key,
        storage_key=payload.storage_key, filename=payload.filename,
    ))


@router.get("/certificates/batch-import/employee-options", summary="批量导入补选员工（姓名/工号模糊搜索，数据范围收敛）")
async def batch_import_employee_options(
    keyword: str | None = Query(None, max_length=64),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    return success_response(data=await batch_import.list_employee_options(session, hr_scope, keyword=keyword))


@router.post("/certificates/batch-import/commit", summary="证件批量导入提交（按确认行归档，版本化同单个上传）")
async def batch_import_commit(
    payload: batch_import.BatchImportCommitPayload,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    try:
        data = await batch_import.commit_import(session, hr_scope, payload.rows)
    except ValueError as e:
        raise HTTPException(400, str(e))
    s = data["summary"]
    return success_response(data=data, message=f"已导入 {s['imported']} 件，失败 {s['failed']} 件")


# ── 原件 / 更正 / 删除 ──


@router.get("/certificates/{certificate_id}/file", summary="证件原件（预览/下载，记审计）")
async def get_certificate_file(
    certificate_id: UUID,
    download: bool = Query(False, description="true=下载附件模式"),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> Response:
    try:
        data, headers = await cert_service.get_certificate_file(
            session, hr_scope, certificate_id, download=download,
        )
    except ValueError as e:
        raise HTTPException(400, str(e))
    return Response(content=data, headers=headers)


@router.put("/certificates/{certificate_id}", summary="更正证件登记要素（发证日期/有效期等）")
async def update_certificate(
    certificate_id: UUID,
    payload: CertificateUpdatePayload,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    changes = payload.model_dump(exclude_unset=True)
    try:
        row = await cert_service.update_certificate(session, hr_scope, certificate_id, changes=changes)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return success_response(data=row, message="已更正")


@router.delete("/certificates/{certificate_id}", summary="删除证件（软删；当前版本删除后最新历史版本自动顶替）")
async def delete_certificate(
    certificate_id: UUID,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    try:
        await cert_service.delete_certificate(session, hr_scope, certificate_id)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return success_response(message="已删除")


# ── 调阅记录 ──


@router.get("/certificates/access-logs", summary="证件调阅/操作记录（审计）")
async def list_access_logs(
    employee_id: UUID | None = Query(None, description="按员工过滤"),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    items, total = await cert_service.list_access_logs(
        session, hr_scope, employee_id=employee_id, page=page, page_size=page_size,
    )
    return paginated_response(items, page, page_size, total)
