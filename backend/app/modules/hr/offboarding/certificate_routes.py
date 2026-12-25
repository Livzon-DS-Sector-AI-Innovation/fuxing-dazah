"""离职证明的 HTTP 路由：补开证明（核对 / 预览 / 发起签署 / 飞书发送）与签名图、证明文件。

路径都在 /departure-records 下，权限沿用 deps._HR_PATH_PERMISSIONS 里 /departure-records 的
既有登记（GET = 查看、POST = 管理），数据范围与离职台账其它接口同口径。
证明正文带完整身份证号：预览、生成、下载证明和看签名图另外要有敏感信息权限。
"""

import logging
from uuid import UUID

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.exceptions import ForbiddenException, NotFoundException
from app.core.file_storage import content_disposition
from app.core.response import success_response
from app.modules.hr.deps import (
    HrAccessContext,
    check_sensitive_permission,
    get_hr_scope,
)
from app.modules.hr.models import DepartureRecord
from app.modules.hr.offboarding import certificate, receipt
from app.modules.hr.offboarding import repository as repo
from app.modules.hr.offboarding.schemas import CertificateFieldsIn
from app.platform.audit.service import record_audit_log

logger = logging.getLogger(__name__)

router = APIRouter(tags=["HR-离职证明"])

RESOURCE_TYPE = "hr_departure_certificate"
SENSITIVE_REQUIRED_MESSAGE = "离职证明带完整身份证号，需要「敏感信息」权限才能生成和查看"


async def _load_record(db: AsyncSession, hr_scope: HrAccessContext, record_id: UUID) -> DepartureRecord:
    record = await repo.get_departure_record(db, record_id)
    if record is None:
        raise NotFoundException("离职记录", str(record_id))
    if not hr_scope.is_unrestricted:
        hr_scope.ensure_dept_writable([record.department])
    return record


def _ensure_sensitive(has_sensitive: bool) -> None:
    if not has_sensitive:
        raise ForbiddenException(SENSITIVE_REQUIRED_MESSAGE)


def _pdf_response(pdf: bytes, filename: str) -> Response:
    return Response(
        content=pdf,
        media_type="application/pdf",
        headers={"Content-Disposition": content_disposition("inline", filename)},
    )


@router.get("/departure-records/{record_id}/certificate", summary="补开证明：核对表单预填值 + 签署情况")
async def get_certificate(
    record_id: UUID,
    db: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
    has_sensitive: bool = Depends(check_sensitive_permission),
) -> JSONResponse:
    """打开补开证明抽屉时调用：还在等签的那条在这里顺手向签字服务刷新。"""
    record = await _load_record(db, hr_scope, record_id)
    return success_response(data={
        "fields": await receipt.prefill(db, record, include_id_number=has_sensitive),
        "can_view_detail": has_sensitive,
        "sign_state": await receipt.sign_state(db, record, include_link=has_sensitive),
    })


@router.post("/departure-records/{record_id}/certificate/preview", summary="补开证明：按填好的字段预览 PDF")
async def preview_certificate(
    record_id: UUID,
    payload: CertificateFieldsIn,
    db: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
    has_sensitive: bool = Depends(check_sensitive_permission),
) -> Response:
    _ensure_sensitive(has_sensitive)
    await _load_record(db, hr_scope, record_id)
    fields = certificate.CertificateFields(**payload.model_dump())
    return _pdf_response(await certificate.render_pdf(fields), receipt.pdf_name(fields.name))


@router.post("/departure-records/{record_id}/certificate/signatures", summary="补开证明：生成 PDF 并创建签署链接")
async def initiate_signature(
    record_id: UUID,
    payload: CertificateFieldsIn,
    db: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
    has_sensitive: bool = Depends(check_sensitive_permission),
) -> JSONResponse:
    _ensure_sensitive(has_sensitive)
    record = await _load_record(db, hr_scope, record_id)
    fields = certificate.CertificateFields(**payload.model_dump())
    state = await receipt.initiate(
        db, record_id=record.id, fields=fields, user_id=hr_scope.user.id,
    )
    await record_audit_log(
        db, action="hr.departure_certificate.initiate", user=hr_scope.user,
        resource_type=RESOURCE_TYPE, resource_id=record.id,
        new_value={"name": fields.name, "employee_number": record.employee_number,
                   "token": state["current"]["token"] if state["current"] else None},
    )
    return success_response(data=state, message="证明已生成，签署链接已创建")


@router.post(
    "/departure-records/{record_id}/certificate/signatures/{token}/send",
    summary="补开证明：把签署链接经飞书卡片发给员工本人",
)
async def send_signature_link(
    record_id: UUID,
    token: str,
    db: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
    has_sensitive: bool = Depends(check_sensitive_permission),
) -> JSONResponse:
    """只发链接，不带证明文件：证明在签署页里给员工看。"""
    record = await _load_record(db, hr_scope, record_id)
    state = await receipt.send(
        db, record=record, token=token, user_id=hr_scope.user.id, include_link=has_sensitive,
    )
    await record_audit_log(
        db, action="hr.departure_certificate.send", user=hr_scope.user,
        resource_type=RESOURCE_TYPE, resource_id=record.id,
        new_value={"name": record.name, "employee_number": record.employee_number, "token": token},
    )
    return success_response(data=state, message="已通过飞书发送给员工")


@router.get(
    "/departure-records/{record_id}/certificate/signatures/{token}/signature.png",
    summary="补开证明：某次签署的签名图",
)
async def signature_image(
    record_id: UUID,
    token: str,
    db: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
    has_sensitive: bool = Depends(check_sensitive_permission),
) -> Response:
    _ensure_sensitive(has_sensitive)
    record = await _load_record(db, hr_scope, record_id)
    await receipt.ensure_signature(db, record, token)
    return Response(content=await receipt.signature_png(db, record, token), media_type="image/png")


@router.get(
    "/departure-records/{record_id}/certificate/signatures/{token}/pdf",
    summary="补开证明：某次签署对应的证明 PDF",
)
async def signature_pdf(
    record_id: UUID,
    token: str,
    db: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
    has_sensitive: bool = Depends(check_sensitive_permission),
) -> Response:
    _ensure_sensitive(has_sensitive)
    record = await _load_record(db, hr_scope, record_id)
    await receipt.ensure_signature(db, record, token)
    pdf = receipt.read_pdf(record, token)
    if pdf is None:
        raise NotFoundException("证明文件", token)
    return _pdf_response(pdf, receipt.pdf_name(record.name or "员工"))
