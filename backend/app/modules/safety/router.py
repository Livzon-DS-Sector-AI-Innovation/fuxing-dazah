"""安全模块 HTTP 路由装配：只做 HTTP 层——入参、权限、调 service、统一响应。"""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query, status
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.exceptions import AppException, NotFoundException
from app.core.response import paginated_response, success_response
from app.modules.safety.feishu.client import FeishuError
from app.modules.safety.schemas import (
    ArchiveCorrectionIn,
    BootstrapIn,
    DeptOfficerIn,
    SafetySettingsIn,
    ScanStatsOut,
)
from app.modules.safety.service import (
    archive_query,
    bitable_bootstrap,
    corrections,
    dept_officers,
    settings_admin,
    training_contents,
)
from app.modules.safety.service.archive_scan import (
    ArchiveScanner,
    ScanAlreadyRunningError,
    scanner,
)
from app.modules.safety.service.change_log import Operator
from app.platform.identity.models import User
from app.platform.permission.deps import require_permission, require_user
from app.shared.module_registry import MODULES_BY_CODE

router = APIRouter()

_module = MODULES_BY_CODE["safety"]

ReadArchive = Annotated[User, Depends(require_permission("safety:archive:read"))]
ManageArchive = Annotated[User, Depends(require_permission("safety:archive:manage"))]
ReadConfig = Annotated[User, Depends(require_permission("safety:config:read"))]
ManageConfig = Annotated[User, Depends(require_permission("safety:config:manage"))]
RequireLogin = Annotated[User, Depends(require_user)]

DbSession = Annotated[AsyncSession, Depends(get_db)]


def get_scanner() -> ArchiveScanner:
    return scanner


@router.get("/", summary=f"{_module.name}模块信息")
async def read_module(_user: RequireLogin) -> JSONResponse:
    return success_response(data=_module.as_dict())


@router.post("/archives/scan", summary="手动触发一轮建档扫描")
async def scan_archives(
    _user: ManageArchive,
    archive_scanner: ArchiveScanner = Depends(get_scanner),
) -> JSONResponse:
    try:
        stats = await archive_scanner.run()
    except ScanAlreadyRunningError as exc:
        raise AppException(
            status_code=status.HTTP_409_CONFLICT, message="扫描进行中，请稍后再试"
        ) from exc
    return success_response(data=ScanStatsOut.model_validate(stats).model_dump())


@router.post("/bitable/bootstrap", summary="建好三张中转表并把 table_id／field_id 写回配置（幂等）")
async def bootstrap_transit_tables(
    user: ManageConfig, db: DbSession, payload: BootstrapIn | None = None
) -> JSONResponse:
    try:
        result = await bitable_bootstrap.bootstrap(
            db, payload=payload, operator=Operator.from_user(user)
        )
    except FeishuError as exc:
        raise AppException(status_code=status.HTTP_502_BAD_GATEWAY, message=str(exc)) from exc
    return success_response(data=result.model_dump(mode="json"))


@router.get("/archives", summary="档案列表（分页，按状态/部门/级次/关键字筛选）")
async def list_archives(
    _user: ReadArchive,
    db: DbSession,
    status_: str | None = Query(default=None, alias="status", description="总状态"),
    department: str | None = Query(default=None, description="部门（归一后匹配）"),
    level: str | None = Query(default=None, description="当前级次：company/department/team"),
    keyword: str | None = Query(default=None, description="档案编号、工号或姓名"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=200),
) -> JSONResponse:
    items, total = await archive_query.list_archives(
        db,
        status=status_,
        department=department,
        level=level,
        keyword=keyword,
        page=page,
        page_size=page_size,
    )
    return paginated_response(
        data=[item.model_dump(mode="json") for item in items],
        page=page,
        page_size=page_size,
        total=total,
    )


@router.get("/archives/{archive_id}", summary="档案详情（含三级进度与变更记录）")
async def get_archive(
    _user: ReadArchive, db: DbSession, archive_id: uuid.UUID
) -> JSONResponse:
    detail = await archive_query.get_archive_detail(db, archive_id)
    if detail is None:
        raise NotFoundException("档案", str(archive_id))
    return success_response(data=detail.model_dump(mode="json"))


# ── 档案更正 ──


@router.post("/archives/{archive_id}/corrections", summary="更正档案（白名单字段，必须填原因，逐字段留痕）")
async def correct_archive(
    user: ManageArchive, db: DbSession, archive_id: uuid.UUID, payload: ArchiveCorrectionIn
) -> JSONResponse:
    detail = await corrections.correct_archive(
        db, archive_id, payload, operator=Operator.from_user(user)
    )
    if detail is None:
        raise NotFoundException("档案", str(archive_id))
    return success_response(data=detail.model_dump(mode="json"))


# ── 培训内容清单（只读）──


@router.get("/training-contents", summary="培训内容清单（只读，按级次分组）")
async def list_training_contents(_user: ReadConfig, db: DbSession) -> JSONResponse:
    items = await training_contents.list_training_contents(db)
    return success_response(data=[item.model_dump(mode="json") for item in items])


# ── 部门安全员配置 ──


@router.get("/dept-officers", summary="部门安全员配置（可按关键字筛选）")
async def list_dept_officers(
    _user: ReadConfig, db: DbSession, keyword: str | None = Query(default=None)
) -> JSONResponse:
    items = await dept_officers.list_dept_officers(db, keyword=keyword)
    return success_response(data=[item.model_dump(mode="json") for item in items])


@router.put("/dept-officers", summary="新增或覆盖一个部门的配置（逐字段留痕）")
async def upsert_dept_officer(
    user: ManageConfig, db: DbSession, payload: DeptOfficerIn
) -> JSONResponse:
    item = await dept_officers.upsert_dept_officer(
        db, payload, operator=Operator.from_user(user)
    )
    return success_response(data=item.model_dump(mode="json"), message="已保存")


# ── 模块设置 ──


@router.get("/settings", summary="模块设置（当前值与字段说明）")
async def get_settings(_user: ReadConfig, db: DbSession) -> JSONResponse:
    values, descriptions = await settings_admin.get_settings_view(db)
    return success_response(
        data={"values": values.model_dump(mode="json"), "descriptions": descriptions}
    )


@router.put("/settings", summary="更新模块设置（只传要改的字段，逐键留痕）")
async def update_settings(
    user: ManageConfig, db: DbSession, payload: SafetySettingsIn
) -> JSONResponse:
    values = await settings_admin.update_settings(
        db, payload, operator=Operator.from_user(user)
    )
    return success_response(
        data={"values": values.model_dump(mode="json")}, message="已保存"
    )
