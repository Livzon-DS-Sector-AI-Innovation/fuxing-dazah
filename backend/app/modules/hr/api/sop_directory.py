"""SOP 目录（重制）路由：文件板块、岗位目录、SOP 主数据、导入、过时文件库（HTTP 层）。

业务逻辑见 service/sop_directory*.py，这里只做入参解析、依赖注入和响应封装。
路径都挂在 /sop-catalog 下，沿用 deps._HR_PATH_PERMISSIONS 里的规则（GET 培训读或
SOP 文件权限、文件侧写 SOP 文件权限、岗位侧写培训管理或岗位目录权限）和部门数据权限
的 sop_catalog 项。岗位路径刻意不叫 /positions：权限规则是子串匹配、首条命中即止，
带上它会先撞上组织架构的岗位管理规则。

两层结构：板块（sop-catalog/sections）= QA 文件目录的收纳单位，上传自动建；岗位
（sop-catalog/directory）= 检验员这类真岗位，勾选若干板块，文件清单 = 板块并集。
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
    SopPositionListResponse,
    SopPositionRename,
    SopPositionSectionsSet,
    SopSectionCreate,
    SopSectionDetailResponse,
    SopSectionItemsAdd,
    SopSectionListResponse,
    SopSectionRename,
)
from app.modules.hr.service import sop_directory as svc
from app.modules.hr.service import sop_directory_import as import_svc
from app.modules.hr.service import sop_directory_obsolete as obsolete_svc

router = APIRouter(tags=["HR-SOP目录"])

MAX_FILE_BYTES = 20 * 1024 * 1024
MAX_FILES = import_svc.MAX_FILES


# ─── 部门 ───


@router.get("/sop-catalog/directory/departments", summary="SOP目录里的部门")
async def list_sop_directory_departments(
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    """板块、岗位、SOP 主数据里出现过的部门（范围受限的用户只返回授权部门）。"""
    return success_response(
        data=await svc.list_sop_directory_departments(session, hr_scope)
    )


# ─── 文件板块 ───


@router.get(
    "/sop-catalog/sections",
    summary="文件板块：板块列表",
    response_model=SopSectionListResponse,
)
async def list_sop_sections(
    department: str | None = Query(None, description="部门筛选"),
    keyword: str | None = Query(None, description="板块名称关键词"),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    return success_response(
        data=await svc.list_sop_sections(session, hr_scope, department, keyword)
    )


@router.post(
    "/sop-catalog/sections",
    summary="文件板块：新增板块",
    response_model=SopSectionListResponse,
)
async def create_sop_section(
    payload: SopSectionCreate,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    return success_response(
        data=[await svc.create_sop_section(session, hr_scope, payload)],
        message="新增成功",
        status_code=201,
    )


@router.get(
    "/sop-catalog/sections/{section_id}",
    summary="文件板块：板块下的文件",
    response_model=SopSectionDetailResponse,
)
async def get_sop_section(
    section_id: UUID,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    """一个板块的详情：按适用对象分好组的文件清单。"""
    return success_response(
        data=await svc.get_sop_section_detail(session, hr_scope, section_id)
    )


@router.put("/sop-catalog/sections/{section_id}", summary="文件板块：板块改名")
async def rename_sop_section(
    section_id: UUID,
    payload: SopSectionRename,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    return success_response(
        data=await svc.rename_sop_section(session, hr_scope, section_id, payload),
        message="已保存",
    )


@router.delete("/sop-catalog/sections/{section_id}", summary="文件板块：删除板块")
async def delete_sop_section(
    section_id: UUID,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    """删除板块及其下的文件关联；SOP 主数据不受影响，挂它的岗位文件清单随之变短。"""
    await svc.delete_sop_section(session, hr_scope, section_id)
    return success_response(message="已删除板块")


@router.post(
    "/sop-catalog/sections/{section_id}/items", summary="文件板块：给板块添加文件"
)
async def add_sop_section_items(
    section_id: UUID,
    payload: SopSectionItemsAdd,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    """把 SOP 目录里已有的文件加到板块下（只能引用，不能新建）。"""
    outcome = await svc.add_sop_section_items(session, hr_scope, section_id, payload)
    message = (
        f"已添加 {outcome['added']} 份文件"
        if outcome["added"]
        else "所选文件都已在板块下"
    )
    return success_response(
        data=outcome["detail"], message=message, meta={"added": outcome["added"]}
    )


@router.delete(
    "/sop-catalog/sections/{section_id}/items/{item_id}",
    summary="文件板块：从板块移除文件",
)
async def remove_sop_section_item(
    section_id: UUID,
    item_id: UUID,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    """只解除板块与文件的关联；SOP 主数据和其它板块不受影响。"""
    await svc.remove_sop_section_item(session, hr_scope, section_id, item_id)
    return success_response(message="已从板块移除")


# ─── 岗位目录 ───


@router.get(
    "/sop-catalog/directory",
    summary="岗位目录：岗位列表",
    response_model=SopPositionListResponse,
)
async def list_sop_positions(
    department: str | None = Query(None, description="部门筛选"),
    keyword: str | None = Query(None, description="岗位名称关键词"),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    """检验员这类真岗位，带板块数、文件数（所挂板块文件的并集）。

    meta.can_import_org（review 2nd-3）：「从人事岗位导入」只放全量数据范围——受限管理员
    的页面上不显示入口（点了也是 403）。由后端下发能力位，写权限码前端自己已有。
    """
    return success_response(
        data=await svc.list_sop_positions(session, hr_scope, department, keyword),
        meta={"can_import_org": hr_scope.is_unrestricted},
    )


@router.post(
    "/sop-catalog/directory",
    summary="岗位目录：新增岗位",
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


@router.post(
    "/sop-catalog/directory/import-organization",
    summary="岗位目录：从人事岗位导入",
)
async def import_sop_positions_from_org(
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    """把人事「岗位管理」的存量职位一次性复制进岗位目录，已有的跳过、可重复执行。

    只在数据范围为全部时可用（受限管理员在页面上看不到入口）。
    """
    result = await svc.import_org_positions(session, hr_scope)
    return success_response(
        data=result,
        message=f"新建岗位 {result['created']} 个，已有 / 重复跳过 {result['skipped']} 个",
    )


@router.get(
    "/sop-catalog/directory/{position_id}",
    summary="岗位目录：岗位详情",
    response_model=SopPositionDetailResponse,
)
async def get_sop_position(
    position_id: UUID,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    """岗位详情：挂的板块 + 文件清单（板块并集，同一份文件只出现一次）。"""
    return success_response(
        data=await svc.get_sop_position_detail(session, hr_scope, position_id)
    )


@router.put("/sop-catalog/directory/{position_id}", summary="岗位目录：岗位改名")
async def rename_sop_position(
    position_id: UUID,
    payload: SopPositionRename,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    """岗位改名；培训名单上同部门、职位是旧名的在册人员跟着改名，提示里带上人数。"""
    position, renamed = await svc.rename_sop_position(
        session, hr_scope, position_id, payload
    )
    return success_response(
        data=position,
        message=(
            f"已保存，名单上 {renamed} 人的职位同步改名" if renamed else "已保存"
        ),
    )


@router.put(
    "/sop-catalog/directory/{position_id}/sections",
    summary="岗位目录：保存岗位勾选的板块",
    response_model=SopPositionDetailResponse,
)
async def set_sop_position_sections(
    position_id: UUID,
    payload: SopPositionSectionsSet,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    """全量替换岗位勾选的板块；岗位的文件清单 = 所挂板块文件的并集。"""
    outcome = await svc.set_sop_position_sections(
        session, hr_scope, position_id, payload
    )
    count = len(outcome["sections"])
    return success_response(
        data=outcome,
        message=f"已挂上 {count} 个板块" if count else "已保存（未勾选任何板块）",
    )


@router.delete("/sop-catalog/directory/{position_id}", summary="岗位目录：删除岗位")
async def delete_sop_position(
    position_id: UUID,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    """删除岗位及其勾选的板块关联；板块、板块下的文件和其它岗位不受影响。"""
    await svc.delete_sop_position(session, hr_scope, position_id)
    return success_response(message="已删除岗位")


# ─── SOP 主数据 ───


@router.get("/sop-catalog/documents", summary="SOP目录：文件列表")
async def list_sop_documents(
    department: str | None = Query(None, description="部门筛选"),
    file_type: str | None = Query(None, description="标准文件 / 记录"),
    keyword: str | None = Query(None, description="编号或名称关键词"),
    linked: bool | None = Query(
        None, description="true=已关联板块，false=未关联板块，不传=全部"
    ),
    section_id: UUID | None = Query(None, description="文件板块筛选（只列该板块下的文件）"),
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
        section_id=section_id,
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
    """上传 QA 下发的文件目录：写 SOP 主数据、挂到板块下，命中过时文件库的自动剔除。"""
    names = [file.filename or "" for file in files]
    bad = [name for name in names if not name.lower().endswith((".doc", ".docx"))]
    if bad:
        raise HTTPException(
            400, f"只支持 Word 文档（.doc / .docx），请移除：{'、'.join(bad[:5])}"
        )
    # review 12：文件数先判（不先读内容），读取按上限+1 截断——误传大文件不会整个读进内存
    if len(files) > MAX_FILES:
        raise HTTPException(400, f"一次最多上传 {MAX_FILES} 份文件，请分批上传")
    loaded: list[tuple[str, bytes]] = []
    for file, name in zip(files, names, strict=True):
        content = await file.read(MAX_FILE_BYTES + 1)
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
    """登记过时编号，同时把它们从 SOP 目录和所有板块下剔除。"""
    outcome = await obsolete_svc.add_sop_obsolete(session, hr_scope, payload)
    message = f"已登记 {outcome['registered']} 个过时编号"
    if outcome["documents"]:
        message += (
            f"，从 SOP 目录剔除 {len(outcome['documents'])} 份、"
            f"涉及板块文件关联 {len(outcome['items'])} 处"
        )
    return success_response(data=outcome, message=message)


@router.post("/sop-catalog/obsolete/remove", summary="SOP过时文件库：移出并恢复")
async def remove_sop_obsolete(
    payload: SopObsoleteRemove,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    """移出过时文件库 = 撤销剔除：SOP 主数据和当初因过时剔除的板块文件关联原样恢复。"""
    outcome = await obsolete_svc.remove_sop_obsolete(session, hr_scope, payload)
    return success_response(
        data=outcome,
        message=f"已移出 {outcome['removed']} 个编号，恢复 {outcome['restored_documents']} 份文件、"
        f"{outcome['restored_items']} 处板块文件关联",
    )
