"""QA 标准文件 AI 导入 HTTP API：支持类型、预览、确认落库、结构化数据读取与更新。

挂在 QA 模块路由下（``/api/v1/qa``），且要在 documents 路由之前 include——
否则 ``/documents/ai-import/*`` 会被 ``/documents/{document_id}`` 抢先匹配。
"""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Depends, File, Form, UploadFile
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.exceptions import AppException, ForbiddenException
from app.core.response import success_response
from app.modules.qa import file_service, service
from app.modules.qa.api._deps import (
    document_create,
    knowledge_read,
    version_create,
)
from app.modules.qa.schemas import AiImportConfirm, StructuredUpdate
from app.platform.identity.models import User
from app.platform.permission import deps as permission_deps

router = APIRouter()


def _parse_confirm_payload(raw: str) -> AiImportConfirm:
    """multipart 里的 payload 是 JSON 字符串；解析失败按 422 报，不抛 500。"""
    try:
        return AiImportConfirm.model_validate_json(raw)
    except ValidationError as exc:
        raise AppException(
            status_code=422,
            message="导入数据格式不正确",
            detail=exc.errors(
                include_url=False, include_context=False, include_input=False
            ),
        ) from exc


@router.get("/documents/ai-import/types", summary="支持 AI 导入的文件类型")
async def get_ai_import_types(
    user: User = Depends(document_create),
    db: AsyncSession = Depends(get_db),
) -> Any:
    return success_response(data=await service.list_import_types(db))


@router.post("/documents/ai-import/preview", summary="AI 导入预览：提取草稿（不落库）")
async def post_ai_import_preview(
    file: UploadFile = File(description="质量标准 docx 文件"),
    document_type_id: uuid.UUID = Form(description="文件类型 ID"),
    user: User = Depends(document_create),
    db: AsyncSession = Depends(get_db),
) -> Any:
    data = await file.read(file_service.MAX_FILE_SIZE + 1)
    return success_response(
        data=await service.preview_import(
            db,
            data=data,
            filename=file.filename,
            document_type_id=document_type_id,
            content_type=file.content_type,
        )
    )


@router.post(
    "/documents/ai-import/confirm",
    summary="AI 导入确认：建台账、登记版本并保存结构化数据",
    status_code=201,
)
async def post_ai_import_confirm(
    file: UploadFile = File(description="质量标准 docx 文件"),
    payload: str = Form(description="人工核对后的导入数据（JSON 字符串）"),
    user: User = Depends(document_create),
    version_user: User = Depends(version_create),
    db: AsyncSession = Depends(get_db),
) -> Any:
    # 建台账与登记版本两个权限都要（多个 Depends 是 AND 语义）
    body = _parse_confirm_payload(payload)
    if body.set_current:
        permissions = await permission_deps.get_user_permissions(str(user.id), db)
        if "qa:version:set_current" not in permissions:
            raise ForbiddenException("没有「设为当前版本」权限，请取消勾选后再保存")
    data = await file.read(file_service.MAX_FILE_SIZE + 1)
    return success_response(
        data=await service.confirm_import(
            db,
            data=data,
            filename=file.filename,
            content_type=file.content_type,
            payload=body,
            user=user,
        ),
        status_code=201,
    )


@router.get("/document-versions/{version_id}/structured", summary="版本的结构化数据")
async def get_version_structured(
    version_id: uuid.UUID,
    user: User = Depends(knowledge_read),
    db: AsyncSession = Depends(get_db),
) -> Any:
    return success_response(data=await service.get_structured(db, version_id))


@router.put(
    "/document-versions/{version_id}/structured",
    summary="整份替换版本的结构化数据",
)
async def put_version_structured(
    version_id: uuid.UUID,
    payload: StructuredUpdate,
    user: User = Depends(version_create),
    db: AsyncSession = Depends(get_db),
) -> Any:
    return success_response(
        data=await service.update_structured(db, version_id, payload.structure, user)
    )
