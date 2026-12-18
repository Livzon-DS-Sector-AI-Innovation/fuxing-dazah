"""培训基础资料路由：岗位培训内容、内训师、部门培训人员、SOP 目录。"""

from urllib.parse import quote
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, UploadFile
from fastapi.responses import JSONResponse, StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.response import paginated_response, success_response
from app.modules.hr.api._deps import get_employee_service
from app.modules.hr.deps import HrAccessContext, get_hr_scope
from app.modules.hr.schemas.training import SopCatalogListResponse, TrainerListResponse
from app.modules.hr.schemas.training_resources import (
    DeptTrainingPersonnelCreateBody,
    PositionTrainingCreate,
    TrainerCreate,
)
from app.modules.hr.service import training_resources as svc
from app.modules.hr.service.employee import EmployeeService

router = APIRouter()

_DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


@router.get("/position-trainings", summary="岗位培训内容列表")
async def list_position_trainings(
    department: str | None = Query(None, description="部门筛选"),
    position_name: str | None = Query(None, description="岗位名称筛选"),
    session: AsyncSession = Depends(get_db),
) -> JSONResponse:
    """按部门和岗位查询关联的培训内容（SOP/文件）。"""
    data = await svc.list_position_trainings(session, department, position_name)
    return success_response(data=data)


@router.get("/position-trainings/by-department", summary="按部门列培训岗位及培训内容")
async def list_position_trainings_by_department(
    department: str = Query(..., min_length=1, description="部门名称"),
    service: EmployeeService = Depends(get_employee_service),
) -> JSONResponse:
    """入职培训页选择培训岗位用：部门下配置过培训内容的岗位及各自的培训大类。"""
    return success_response(data=await svc.list_position_trainings_by_department(service, department))


@router.post("/position-trainings", summary="新建岗位培训内容")
async def create_position_training(
    payload: PositionTrainingCreate,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    """手动新建一条岗位培训关联记录。"""
    data = await svc.create_position_training(session, hr_scope, payload)
    return success_response(data=data, message="创建成功", status_code=201)


@router.get("/position-trainings/departments", summary="岗位培训内容中的部门列表")
async def list_pt_departments(
    session: AsyncSession = Depends(get_db),
) -> JSONResponse:
    data = await svc.list_pt_departments(session)
    return success_response(data=data)


@router.post("/trainers/upload", summary="上传内训师台账")
async def upload_trainers(
    file: UploadFile,
    service: EmployeeService = Depends(get_employee_service),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    """上传 Excel 内训师名单，按姓名+部门自动新增或更新。受限用户仅可导入本部门数据。"""
    if not file.filename or not file.filename.endswith(".xlsx"):
        raise HTTPException(400, "仅支持 .xlsx 格式；旧版 .xls 请用 Excel 另存为 .xlsx 后上传")
    try:
        content = await file.read()
        result = await svc.upload_trainers(hr_scope, service, content)
    except ValueError as e:
        raise HTTPException(400, str(e))
    msg = f"新增 {result['created']}，更新 {result['updated']}"
    if result.get("skipped"):
        msg += f"，跳过 {result['skipped']}（非本部门）"
    return success_response(data=result, message=msg)


@router.get("/trainers", summary="内训师台账列表", response_model=TrainerListResponse)
async def list_trainers(
    department: str | None = Query(None),
    keyword: str | None = Query(None),
    is_level1: str | None = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=200),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    data, total = await svc.list_trainers(session, hr_scope, department, keyword, is_level1, page, page_size)
    return paginated_response(
        data=data,
        page=page, page_size=page_size, total=total,
    )


@router.get("/trainers/export", summary="导出内训师名录")
async def export_trainers(
    department: str | None = Query(None, description="部门筛选，与列表同口径"),
    keyword: str | None = Query(None, description="姓名 / 可培训部门关键词"),
    is_level1: str | None = Query(None, description="一级培训师筛选（一级培训师 / -）"),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> StreamingResponse:
    """导出内训师名录（Word）：取人、排序与筛选同内训师台账列表，不分页、整份导出。"""
    buffer, filename = await svc.export_trainer_directory(session, hr_scope, department, keyword, is_level1)
    return StreamingResponse(
        iter([buffer.read()]),
        media_type=_DOCX_MIME,
        headers={"Content-Disposition": f"attachment; filename*=utf-8''{quote(filename)}"},
    )


@router.post("/trainers", summary="新增内训师")
async def create_trainer(
    payload: TrainerCreate,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    return success_response(
        data=await svc.create_trainer(session, hr_scope, payload), message="创建成功", status_code=201
    )


@router.put("/trainers/{trainer_id}", summary="更新内训师")
async def update_trainer(
    trainer_id: UUID,
    payload: TrainerCreate,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    return success_response(
        data=await svc.update_trainer(session, hr_scope, trainer_id, payload), message="更新成功"
    )


@router.delete("/trainers/{trainer_id}", summary="删除内训师")
async def delete_trainer(
    trainer_id: UUID,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    await svc.delete_trainer(session, hr_scope, trainer_id)
    return success_response(message="删除成功")


@router.delete("/trainers", summary="清空内训师台账")
async def clear_trainers(
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    await svc.clear_trainers(session, hr_scope)
    return success_response(message="清空成功")


@router.get("/dept-training-personnel", summary="部门培训人员表列表")
async def list_dept_training_personnel(
    department: str | None = Query(None, description="部门筛选"),
    keyword: str | None = Query(None, description="关键词搜索"),
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=200),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    data, total = await svc.list_dept_training_personnel(session, hr_scope, department, keyword, page, page_size)
    return paginated_response(
        data=data,
        page=page,
        page_size=page_size,
        total=total,
    )


@router.get("/dept-training-personnel/name-options", summary="部门培训人员弹窗的人员选项（本体现部门的在职名单人员）")
async def get_dept_personnel_name_options(
    display_department: str = Query(..., description="体现部门"),
    session: AsyncSession = Depends(get_db),
) -> JSONResponse:
    """弹窗里四个人员字段（培训管理员/部门负责人/安全员/一级培训师）的下拉选项。

    选项 = 培训人员名单上该「体现部门」的在职人员（姓名去重）：角色人选以本部门
    的人为主；数据范围只管培训管理员能改哪些行、不管能选成谁（与名单 edit-options
    同一口径），因此这里不按数据范围过滤。名单外的人（跨部门安全员等）前端保留
    手输。只出姓名：表里存的就是逗号分隔的姓名串，通知按姓名找人。
    """
    data = await svc.get_dept_personnel_name_options(session, display_department)
    return success_response(data=data)


@router.post("/dept-training-personnel", summary="新增部门培训人员")
async def create_dept_training_personnel(
    payload: DeptTrainingPersonnelCreateBody,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    return success_response(
        data=await svc.create_dept_training_personnel(session, hr_scope, payload),
        message="创建成功",
        status_code=201,
    )


@router.put("/dept-training-personnel/{item_id}", summary="更新部门培训人员")
async def update_dept_training_personnel(
    item_id: UUID,
    payload: DeptTrainingPersonnelCreateBody,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    return success_response(
        data=await svc.update_dept_training_personnel(session, hr_scope, item_id, payload),
        message="更新成功",
    )


@router.delete("/dept-training-personnel/{item_id}", summary="删除部门培训人员")
async def delete_dept_training_personnel(
    item_id: UUID,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    await svc.delete_dept_training_personnel(session, hr_scope, item_id)
    return success_response(message="删除成功")


@router.post("/dept-training-personnel/upload", summary="上传部门培训人员表")
async def upload_dept_training_personnel(
    file: UploadFile,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    """上传 Excel 部门培训人员表，按体现部门+品种去重 upsert。受限用户仅可导入本部门数据。"""
    if not file.filename or not file.filename.endswith(".xlsx"):
        raise HTTPException(400, "仅支持 .xlsx 格式；旧版 .xls 请用 Excel 另存为 .xlsx 后上传")

    try:
        content = await file.read()
        created, updated, skipped = await svc.upload_dept_training_personnel(session, hr_scope, content)
    except Exception as e:
        raise HTTPException(400, f"导入失败: {str(e)}")

    msg = f"新增 {created}，更新 {updated}"
    if skipped:
        msg += f"，跳过 {skipped}（非本部门）"
    return success_response(
        data={"created": created, "updated": updated, "skipped": skipped},
        message=msg,
    )


@router.delete("/sop-catalog/{item_id}", summary="删除SOP目录条目")
async def delete_sop_catalog_item(
    item_id: UUID,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    await svc.delete_sop_catalog_item(session, hr_scope, item_id)
    return success_response(message="删除成功")


@router.post("/sop-catalog/upload", summary="上传SOP目录")
async def upload_sop_catalog(
    file: UploadFile,
    service: EmployeeService = Depends(get_employee_service),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    """上传 SOP 目录（Excel .xlsx 或 GMP 文件目录 Word .docx），按 SOP编号 自动新增或更新。"""
    if not file.filename or not file.filename.endswith((".xlsx", ".docx")):
        raise HTTPException(400, "仅支持 .xlsx / .docx 格式；旧版 .doc / .xls 请先用 Office 另存为新格式再上传")
    try:
        content = await file.read()
        result = await svc.upload_sop_catalog(hr_scope, service, content, file.filename)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return success_response(data=result, message=f"新增 {result['created']}，更新 {result['updated']}")


@router.get("/sop-catalog", summary="SOP目录列表", response_model=SopCatalogListResponse)
async def list_sop_catalog(
    department: str | None = Query(None),
    category: str | None = Query(None),
    keyword: str | None = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=200),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    data, total = await svc.list_sop_catalog(session, hr_scope, department, category, keyword, page, page_size)
    return paginated_response(
        data=data,
        page=page, page_size=page_size, total=total,
    )


@router.get("/sop-catalog/departments", summary="SOP目录部门列表")
async def list_sop_catalog_departments(
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    """返回 SOP 目录中所有不重复的部门名称（范围受限用户只返回授权部门）。"""
    data = await svc.list_sop_catalog_departments(session, hr_scope)
    return success_response(data=data)


@router.get("/sop-catalog/categories", summary="SOP目录分类列表")
async def list_sop_catalog_categories(
    department: str | None = Query(None, description="按部门筛选"),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    """返回 SOP 目录中所有不重复的分类名称，可按部门筛选（范围受限用户只返回授权部门）。"""
    data = await svc.list_sop_catalog_categories(session, hr_scope, department)
    return success_response(data=data)
