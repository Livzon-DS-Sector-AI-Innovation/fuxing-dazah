"""SOP 目录（重制）路由：岗位管理目录、SOP 主数据、导入、过时文件库（HTTP 层）。

业务逻辑见 service/sop_directory*.py，这里只做入参解析、依赖注入和响应封装。
路径都挂在 /sop-catalog 下，沿用 deps._HR_PATH_PERMISSIONS 里已有的那条规则（GET 培训查看、
其余培训管理）和部门数据权限的 sop_catalog 项。岗位刻意不叫 /positions：权限规则是子串匹配、
首条命中即止，带上它会先撞上组织架构的岗位管理规则。
"""

from uuid import UUID

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.response import paginated_response, success_response
from app.modules.hr.deps import HrAccessContext, get_hr_scope
from app.modules.hr.schemas.sop_directory import (
    SopObsoleteAdd,
    SopObsoleteRemove,
    SopPositionCreate,
    SopPositionDetailResponse,
    SopPositionItemsAdd,
    SopPositionListResponse,
    SopPositionRename,
)
from app.modules.hr.service import sop_directory as svc
from app.modules.hr.service import sop_directory_import as import_svc
from app.modules.hr.service import sop_directory_obsolete as obsolete_svc

router = APIRouter(tags=["HR-SOP目录"])

MAX_FILE_BYTES = 20 * 1024 * 1024


# ─── 岗位管理目录 ───


@router.get("/sop-catalog/directory/departments", summary="SOP目录里的部门")
async def list_sop_directory_departments(
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    """岗位管理目录、SOP 主数据里出现过的部门（范围受限的用户只返回授权部门）。"""
    return success_response(
        data=await svc.list_sop_directory_departments(session, hr_scope)
    )


@router.get(
    "/sop-catalog/directory",
    summary="岗位管理目录：岗位列表",
    response_model=SopPositionListResponse,
)
async def list_sop_positions(
    department: str | None = Query(None, description="部门筛选"),
    keyword: str | None = Query(None, description="岗位名称关键词"),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    return success_response(
        data=await svc.list_sop_positions(session, hr_scope, department, keyword)
    )


@router.post(
    "/sop-catalog/directory",
    summary="岗位管理目录：新增岗位",
    response_model=SopPositionListResponse,
)
async def create_sop_position(
    payload: SopPositionCreate,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    return success_response(
        data=[await svc.create_sop_position(session, hr_scope, payload)],
        message="新增成功",
        status_code=201,
    )


@router.get(
    "/sop-catalog/directory/{position_id}",
    summary="岗位管理目录：岗位下的文件",
    response_model=SopPositionDetailResponse,
)
async def get_sop_position(
    position_id: UUID,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    """一个岗位的详情：按适用对象分好组的文件清单。"""
    return success_response(
        data=await svc.get_sop_position_detail(session, hr_scope, position_id)
    )


@router.put("/sop-catalog/directory/{position_id}", summary="岗位管理目录：岗位改名")
async def rename_sop_position(
    position_id: UUID,
    payload: SopPositionRename,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    return success_response(
        data=await svc.rename_sop_position(session, hr_scope, position_id, payload),
        message="已保存",
    )


@router.delete("/sop-catalog/directory/{position_id}", summary="岗位管理目录：删除岗位")
async def delete_sop_position(
    position_id: UUID,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    """删除岗位及其下的文件关联；SOP 主数据不受影响。"""
    await svc.delete_sop_position(session, hr_scope, position_id)
    return success_response(message="已删除岗位")


@router.post(
    "/sop-catalog/directory/{position_id}/items", summary="岗位管理目录：给岗位添加文件"
)
async def add_sop_position_items(
    position_id: UUID,
    payload: SopPositionItemsAdd,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    """把 SOP 目录里已有的文件加到岗位上（只能引用，不能新建）。"""
    outcome = await svc.add_sop_position_items(session, hr_scope, position_id, payload)
    message = (
        f"已添加 {outcome['added']} 份文件"
        if outcome["added"]
        else "所选文件都已在岗位下"
    )
    return success_response(
        data=outcome["detail"], message=message, meta={"added": outcome["added"]}
    )


@router.delete(
    "/sop-catalog/directory/{position_id}/items/{item_id}",
    summary="岗位管理目录：从岗位移除文件",
)
async def remove_sop_position_item(
    position_id: UUID,
    item_id: UUID,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    """只解除岗位与文件的关联；SOP 主数据和其它岗位不受影响。"""
    await svc.remove_sop_position_item(session, hr_scope, position_id, item_id)
    return success_response(message="已从岗位移除")


# ─── SOP 主数据 ───


@router.get("/sop-catalog/documents", summary="SOP目录：文件列表")
async def list_sop_documents(
    department: str | None = Query(None, description="部门筛选"),
    file_type: str | None = Query(None, description="标准文件 / 记录"),
    keyword: str | None = Query(None, description="编号或名称关键词"),
    linked: bool | None = Query(
        None, description="true=已关联岗位，false=未关联岗位，不传=全部"
    ),
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=200),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    """全公司的文件清单，一个编号一行。只由上传目录文件写入，这里没有删除接口。"""
    data, total = await svc.list_sop_documents(
        session,
        hr_scope,
        department=department,
        file_type=file_type,
        keyword=keyword,
        linked=linked,
        page=page,
        page_size=page_size,
    )
    return paginated_response(data=data, page=page, page_size=page_size, total=total)


# ─── 导入 ───


@router.post("/sop-catalog/import", summary="SOP目录：上传目录文件导入")
async def import_sop_catalog(
    files: list[UploadFile] = File(
        ..., description="GMP 文件目录，.doc / .docx，可多选"
    ),
    department: str = Form(..., description="这批文件所属部门"),
    mark_superseded: bool = Form(
        True, description="重新上传同一目录时，旧版有、新版没有的文件是否按过时处理"
    ),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    """上传 QA 下发的文件目录：写 SOP 主数据、挂到岗位上，命中过时文件库的自动剔除。"""
    names = [file.filename or "" for file in files]
    bad = [name for name in names if not name.lower().endswith((".doc", ".docx"))]
    if bad:
        raise HTTPException(
            400, f"只支持 Word 文档（.doc / .docx），请移除：{'、'.join(bad[:5])}"
        )
    loaded: list[tuple[str, bytes]] = []
    for file, name in zip(files, names, strict=True):
        content = await file.read()
        if not content:
            raise HTTPException(400, f"「{name}」是空文件")
        if len(content) > MAX_FILE_BYTES:
            raise HTTPException(400, f"「{name}」超过 20MB")
        await file.close()
        loaded.append((name, content))
    result = await import_svc.import_sop_catalog_files(
        session,
        hr_scope,
        loaded,
        department=department,
        mark_superseded=mark_superseded,
    )
    message = (
        f"导入 {len(loaded) - len(result['failed'])} 份：新增文件 {result['documents_created']}、"
        f"更新 {result['documents_updated']}"
    )
    if result["skipped_obsolete"]:
        message += f"，剔除过时文件 {len(result['skipped_obsolete'])} 条"
    return success_response(data=result, message=message)


# ─── 过时文件库 ───


@router.get("/sop-catalog/obsolete", summary="SOP过时文件库：列表")
async def list_sop_obsolete(
    department: str | None = Query(None, description="部门筛选"),
    keyword: str | None = Query(None, description="编号或名称关键词"),
    source: str | None = Query(
        None, description="upload=重新上传识别，manual=手工登记"
    ),
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=200),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    """过时文件库。库里的编号在上传时自动剔除；移出即恢复。"""
    data, total = await obsolete_svc.list_sop_obsolete(
        session,
        hr_scope,
        department=department,
        keyword=keyword,
        source=source,
        page=page,
        page_size=page_size,
    )
    return paginated_response(data=data, page=page, page_size=page_size, total=total)


@router.post("/sop-catalog/obsolete", summary="SOP过时文件库：登记过时编号")
async def add_sop_obsolete(
    payload: SopObsoleteAdd,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    """登记过时编号，同时把它们从 SOP 目录和所有岗位上剔除。"""
    outcome = await obsolete_svc.add_sop_obsolete(session, hr_scope, payload)
    message = f"已登记 {outcome['registered']} 个过时编号"
    if outcome["documents"]:
        message += f"，从 SOP 目录剔除 {len(outcome['documents'])} 份、涉及岗位关联 {len(outcome['items'])} 处"
    return success_response(data=outcome, message=message)


@router.post("/sop-catalog/obsolete/remove", summary="SOP过时文件库：移出并恢复")
async def remove_sop_obsolete(
    payload: SopObsoleteRemove,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    """移出过时文件库 = 撤销剔除：SOP 主数据和当初因过时剔除的岗位关联原样恢复。"""
    outcome = await obsolete_svc.remove_sop_obsolete(session, hr_scope, payload)
    return success_response(
        data=outcome,
        message=f"已移出 {outcome['removed']} 个编号，恢复 {outcome['restored_documents']} 份文件、"
        f"{outcome['restored_items']} 处岗位关联",
    )
