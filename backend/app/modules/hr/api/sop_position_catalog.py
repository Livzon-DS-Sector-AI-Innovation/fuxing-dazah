"""岗位目录清单路由：读（含草稿）、整体保存、导出、批量导出（HTTP 层）。

业务逻辑见 service/sop_position_catalog.py，这里只做入参解析、依赖注入和响应封装。
路径都挂在 /sop-catalog/directory 下，沿用 deps._HR_PATH_PERMISSIONS 里已有的规则
（GET 培训读、PUT 培训管理或独立的岗位目录权限）和部门数据权限的 sop_catalog 项，
不另登记权限码。单岗位的路径带 {position_id}，批量 / 联想词两条是固定路径，不会撞车。
"""

from urllib.parse import quote
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import JSONResponse, StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.response import success_response
from app.modules.hr.deps import HrAccessContext, get_hr_scope
from app.modules.hr.schemas.sop_position_catalog import (
    SopPositionCatalogCategoryListResponse,
    SopPositionCatalogResponse,
    SopPositionCatalogSave,
)
from app.modules.hr.service import sop_position_catalog as svc

router = APIRouter(tags=["HR-SOP目录"])

_DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


@router.get(
    "/sop-catalog/directory/catalog-list/training-categories",
    summary="岗位目录清单：用过的培训类别",
    response_model=SopPositionCatalogCategoryListResponse,
)
async def list_catalog_training_categories(
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    """已保存的清单上用过的培训类别，给手填框做联想选项。"""
    return success_response(data=await svc.list_training_categories(session))


@router.get("/sop-catalog/directory/catalog-list/batch-export", summary="岗位目录清单：批量导出")
async def export_position_catalogs(
    department: str | None = Query(None, description="部门筛选，与岗位列表同口径"),
    keyword: str | None = Query(None, description="岗位名称关键词"),
    state: str | None = Query(
        None, description="状态筛选与列表同口径：linked=已挂板块、unlinked=未挂板块，不传=全部"
    ),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> StreamingResponse:
    """筛选出的岗位各出一份「员工培训目录清单」，打包 zip；没有明细的岗位不进压缩包。"""
    if state not in (None, "", "all", "linked", "unlinked"):
        raise HTTPException(400, "state 只支持 all / linked / unlinked")
    buffer, filename = await svc.export_position_catalogs_batch(
        session, hr_scope, department, keyword, state or None
    )
    return StreamingResponse(
        iter([buffer.read()]),
        media_type="application/zip",
        headers={"Content-Disposition": f"attachment; filename*=utf-8''{quote(filename)}"},
    )


@router.get(
    "/sop-catalog/directory/{position_id}/catalog-list",
    summary="岗位目录清单：一个岗位的清单",
    response_model=SopPositionCatalogResponse,
)
async def get_position_catalog(
    position_id: UUID,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    """岗位的目录清单：保存过用保存的明细，没保存过给所挂板块文件并集的草稿。"""
    return success_response(
        data=await svc.get_position_catalog(session, hr_scope, position_id)
    )


@router.get(
    "/sop-catalog/directory/{position_id}/catalog-list/draft",
    summary="岗位目录清单：当前板块并集",
    response_model=SopPositionCatalogResponse,
)
async def get_position_catalog_draft(
    position_id: UUID,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    """岗位所挂板块文件的并集（「重新从板块带出」用），保存状态和培训类别照实返回。"""
    return success_response(
        data=await svc.get_position_catalog(session, hr_scope, position_id, draft=True)
    )


@router.put(
    "/sop-catalog/directory/{position_id}/catalog-list",
    summary="岗位目录清单：保存",
    response_model=SopPositionCatalogResponse,
)
async def save_position_catalog(
    position_id: UUID,
    payload: SopPositionCatalogSave,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    """整体保存岗位清单（培训类别 + 明细，全量替换）。"""
    data = await svc.save_position_catalog(session, hr_scope, position_id, payload)
    return success_response(
        data=data,
        message=f"已保存，清单 {len(data['items'])} 行" if data["items"] else "已保存（清单是空的）",
    )


@router.get(
    "/sop-catalog/directory/{position_id}/catalog-list/export",
    summary="岗位目录清单：导出 Word",
)
async def export_position_catalog(
    position_id: UUID,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> StreamingResponse:
    """导出「员工培训目录清单」（Word）：保存过用保存的明细，没保存过按板块并集现算。"""
    buffer, filename = await svc.export_position_catalog(session, hr_scope, position_id)
    return StreamingResponse(
        iter([buffer.read()]),
        media_type=_DOCX_MIME,
        headers={"Content-Disposition": f"attachment; filename*=utf-8''{quote(filename)}"},
    )
