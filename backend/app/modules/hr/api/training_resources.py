"""培训基础资料路由：岗位培训内容、内训师、部门培训人员、SOP 目录。"""

from collections.abc import Sequence
from datetime import date
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, UploadFile
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy import func, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.exceptions import ForbiddenException
from app.core.response import paginated_response, success_response
from app.modules.hr.api._deps import get_employee_service
from app.modules.hr.deps import HrAccessContext, get_hr_scope
from app.modules.hr.schemas.training import (
    DeptTrainingPersonnelResponse,
    SopCatalogListResponse,
    SopCatalogResponse,
    TrainerListResponse,
    TrainerResponse,
)
from app.modules.hr.service.employee import EmployeeService
from app.modules.hr.service.training_department_order import (
    sort_training_departments,
    training_department_order_sql,
)

router = APIRouter()


@router.get("/position-trainings", summary="岗位培训内容列表")
async def list_position_trainings(
    department: str | None = Query(None, description="部门筛选"),
    position_name: str | None = Query(None, description="岗位名称筛选"),
    session: AsyncSession = Depends(get_db),
) -> JSONResponse:
    """按部门和岗位查询关联的培训内容（SOP/文件）。"""
    from app.modules.hr.models import PositionTraining

    q = select(PositionTraining).where(PositionTraining.is_deleted == False)  # noqa: E712
    if department:
        q = q.where(PositionTraining.department == department)
    if position_name:
        q = q.where(or_(
            PositionTraining.position_name == position_name,
            PositionTraining.position_name.endswith(position_name),
        ))
    q = q.order_by(PositionTraining.department, PositionTraining.position_name, PositionTraining.sort_order)

    result = await session.execute(q)
    rows = result.scalars().all()
    data = [
        {
            "id": str(r.id),
            "position_name": r.position_name,
            "department": r.department,
            "variety": r.variety,
            "training_category": r.training_category,
            "trainer": r.trainer,
            "training_method": r.training_method,
            "sop_number": r.sop_number,
            "file_name": r.file_name,
        }
        for r in rows
    ]
    return success_response(data=data)


@router.get("/position-trainings/by-department", summary="按部门列培训岗位及培训内容")
async def list_position_trainings_by_department(
    department: str = Query(..., min_length=1, description="部门名称"),
    service: EmployeeService = Depends(get_employee_service),
) -> JSONResponse:
    """入职培训页选择培训岗位用：部门下配置过培训内容的岗位及各自的培训大类。"""
    return success_response(data=await service.list_training_positions(department))


class PositionTrainingCreate(BaseModel):
    department: str
    position_name: str
    training_category: str
    sop_number: str | None = None
    file_name: str


@router.post("/position-trainings", summary="新建岗位培训内容")
async def create_position_training(
    payload: PositionTrainingCreate,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    """手动新建一条岗位培训关联记录。"""
    hr_scope.ensure_dept_writable([payload.department])
    from app.modules.hr.models import PositionTraining, SopCatalog

    pt = PositionTraining(
        department=payload.department,
        position_name=payload.position_name,
        training_category=payload.training_category,
        sop_number=payload.sop_number,
        file_name=payload.file_name,
    )
    session.add(pt)

    # 同步写入 SOP 目录
    sc = SopCatalog(
        department=payload.department,
        category=payload.training_category,
        sop_number=payload.sop_number,
        file_name=payload.file_name,
        position_name=payload.position_name,
    )
    session.add(sc)

    await session.flush()
    return success_response(data={"id": str(pt.id)}, message="创建成功", status_code=201)


@router.get("/position-trainings/departments", summary="岗位培训内容中的部门列表")
async def list_pt_departments(
    session: AsyncSession = Depends(get_db),
) -> JSONResponse:
    from app.modules.hr.models import PositionTraining

    result = await session.execute(
        select(PositionTraining.department)
        .where(PositionTraining.is_deleted == False)  # noqa: E712
        .distinct()
        .order_by(PositionTraining.department)
    )
    return success_response(data=sort_training_departments(row[0] for row in result.all()))


@router.post("/trainers/upload", summary="上传内训师台账")
async def upload_trainers(
    file: UploadFile,
    service: EmployeeService = Depends(get_employee_service),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    """上传 Excel 内训师名单，按姓名+部门自动新增或更新。受限用户仅可导入本部门数据。"""
    if not file.filename or not file.filename.endswith(".xlsx"):
        raise HTTPException(400, "仅支持 .xlsx 格式；旧版 .xls 请用 Excel 另存为 .xlsx 后上传")
    allowed = None if hr_scope.is_unrestricted else hr_scope.scoped_departments
    if not hr_scope.is_unrestricted and not allowed:
        raise ForbiddenException("数据范围限制：仅可操作本人相关数据")
    try:
        content = await file.read()
        result = await service.upload_trainers(content, allowed_departments=allowed)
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
    from app.core.response import paginated_response
    from app.modules.hr.models import HrTrainer

    if not hr_scope.is_unrestricted:
        if not hr_scope.scoped_departments:
            # 内训师按部门归属，self_only 无对应数据
            raise ForbiddenException("数据范围限制：仅可访问本人相关数据")
        if len(hr_scope.scoped_departments) == 1:
            department = next(iter(hr_scope.scoped_departments))
        # 多部门：department 保持 None，在 query 层用 IN 处理
    query = select(HrTrainer).where(HrTrainer.is_deleted == False)  # noqa: E712
    count_q = select(func.count()).select_from(HrTrainer).where(HrTrainer.is_deleted == False)  # noqa: E712
    if department:
        query = query.where(HrTrainer.department == department)
        count_q = count_q.where(HrTrainer.department == department)
    elif not hr_scope.is_unrestricted and hr_scope.scoped_departments:
        query = query.where(HrTrainer.department.in_(hr_scope.scoped_departments))
        count_q = count_q.where(HrTrainer.department.in_(hr_scope.scoped_departments))
    if is_level1:
        query = query.where(HrTrainer.is_level1 == is_level1)
        count_q = count_q.where(HrTrainer.is_level1 == is_level1)
    if keyword:
        query = query.where(
            or_(HrTrainer.name.ilike(f"%{keyword}%"), HrTrainer.trainable_departments.ilike(f"%{keyword}%"))
        )
        count_q = count_q.where(
            or_(HrTrainer.name.ilike(f"%{keyword}%"), HrTrainer.trainable_departments.ilike(f"%{keyword}%"))
        )

    total = (await session.execute(count_q)).scalar() or 0
    # 部门按培训系统的部门顺序排（同一部门内按姓名）
    rows = (await session.execute(
        query.order_by(training_department_order_sql(HrTrainer.department), HrTrainer.name)
        .offset((page - 1) * page_size).limit(page_size)
    )).scalars().all()

    return paginated_response(
        data=[TrainerResponse.model_validate(r).model_dump(mode="json") for r in rows],
        page=page, page_size=page_size, total=total,
    )


class TrainerCreate(BaseModel):
    name: str
    department: str | None = None
    trainable_departments: str | None = None
    qualification_scope: str | None = None
    certification_date: date | None = None
    confirmation_date: date | None = None
    confirmation_reminder: date | None = None
    is_level1: str | None = None
    admin: str | None = None
    remarks: str | None = None
    period: str | None = None


@router.post("/trainers", summary="新增内训师")
async def create_trainer(
    payload: TrainerCreate,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    from app.modules.hr.models import HrTrainer
    # 本部门数据范围：部门为空时取用户唯一授权部门，指定部门必须在授权范围内
    if not hr_scope.is_unrestricted:
        if not payload.department and len(hr_scope.scoped_departments) == 1:
            payload.department = next(iter(hr_scope.scoped_departments))
        if not payload.department:
            raise HTTPException(400, "部门不能为空（数据范围限制下无法自动归属）")
        hr_scope.ensure_dept_writable([payload.department])
    elif not payload.department:
        raise HTTPException(400, "部门不能为空")
    t = HrTrainer(**payload.model_dump())
    session.add(t)
    await session.flush()
    return success_response(data=TrainerResponse.model_validate(t).model_dump(mode="json"), message="创建成功", status_code=201)


@router.put("/trainers/{trainer_id}", summary="更新内训师")
async def update_trainer(
    trainer_id: UUID,
    payload: TrainerCreate,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    from app.modules.hr.models import HrTrainer
    t = (await session.execute(select(HrTrainer).where(HrTrainer.id == trainer_id, HrTrainer.is_deleted == False))).scalar_one_or_none()  # noqa: E712
    if not t:
        raise HTTPException(404, "内训师不存在")
    hr_scope.ensure_dept_writable([t.department, payload.department])
    for k, v in payload.model_dump(exclude_unset=True).items():
        setattr(t, k, v)
    await session.flush()
    return success_response(data=TrainerResponse.model_validate(t).model_dump(mode="json"), message="更新成功")


@router.delete("/trainers/{trainer_id}", summary="删除内训师")
async def delete_trainer(
    trainer_id: UUID,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    from app.modules.hr.models import HrTrainer
    t = (await session.execute(select(HrTrainer).where(HrTrainer.id == trainer_id, HrTrainer.is_deleted == False))).scalar_one_or_none()  # noqa: E712
    if not t:
        raise HTTPException(404, "内训师不存在")
    hr_scope.ensure_dept_writable([t.department])
    t.is_deleted = True
    await session.flush()
    await session.commit()
    return success_response(message="删除成功")


@router.delete("/trainers", summary="清空内训师台账")
async def clear_trainers(
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    if not hr_scope.is_unrestricted:
        raise ForbiddenException("数据范围限制：仅全量数据权限可清空台账")
    await session.execute(text("DELETE FROM hr.trainers"))
    await session.commit()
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
    from app.modules.hr.models import DeptTrainingPersonnel

    if not hr_scope.is_unrestricted:
        if not hr_scope.scoped_departments:
            # 部门培训人员按部门归属，self_only 无对应数据
            raise ForbiddenException("数据范围限制：仅可访问本人相关数据")
        if len(hr_scope.scoped_departments) == 1:
            department = next(iter(hr_scope.scoped_departments))
        # 多部门：department 保持 None，在 query 层用 IN 处理
    query = select(DeptTrainingPersonnel).where(DeptTrainingPersonnel.is_deleted == False)  # noqa: E712
    count_q = select(func.count()).select_from(DeptTrainingPersonnel).where(DeptTrainingPersonnel.is_deleted == False)  # noqa: E712

    if department:
        query = query.where(
            or_(
                DeptTrainingPersonnel.department == department,
                DeptTrainingPersonnel.display_department == department,
            )
        )
        count_q = count_q.where(
            or_(
                DeptTrainingPersonnel.department == department,
                DeptTrainingPersonnel.display_department == department,
            )
        )
    elif not hr_scope.is_unrestricted and hr_scope.scoped_departments:
        query = query.where(
            or_(
                DeptTrainingPersonnel.department.in_(hr_scope.scoped_departments),
                DeptTrainingPersonnel.display_department.in_(hr_scope.scoped_departments),
            )
        )
        count_q = count_q.where(
            or_(
                DeptTrainingPersonnel.department.in_(hr_scope.scoped_departments),
                DeptTrainingPersonnel.display_department.in_(hr_scope.scoped_departments),
            )
        )
    if keyword:
        query = query.where(
            or_(
                DeptTrainingPersonnel.display_department.ilike(f"%{keyword}%"),
                DeptTrainingPersonnel.training_admin.ilike(f"%{keyword}%"),
                DeptTrainingPersonnel.department_head.ilike(f"%{keyword}%"),
                DeptTrainingPersonnel.safety_officer.ilike(f"%{keyword}%"),
                DeptTrainingPersonnel.level1_trainer.ilike(f"%{keyword}%"),
            )
        )
        count_q = count_q.where(
            or_(
                DeptTrainingPersonnel.display_department.ilike(f"%{keyword}%"),
                DeptTrainingPersonnel.training_admin.ilike(f"%{keyword}%"),
                DeptTrainingPersonnel.department_head.ilike(f"%{keyword}%"),
                DeptTrainingPersonnel.safety_officer.ilike(f"%{keyword}%"),
                DeptTrainingPersonnel.level1_trainer.ilike(f"%{keyword}%"),
            )
        )

    total = (await session.execute(count_q)).scalar() or 0
    rows = (
        await session.execute(
            # 部门按培训系统的部门顺序排（同一部门内按品种）
            query.order_by(
                training_department_order_sql(DeptTrainingPersonnel.display_department),
                DeptTrainingPersonnel.variety,
            )
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
    ).scalars().all()

    return paginated_response(
        data=[DeptTrainingPersonnelResponse.model_validate(r).model_dump(mode="json") for r in rows],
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
    from app.modules.hr.models import TrainingRosterProfile

    rows = (await session.execute(
        select(TrainingRosterProfile.name)
        .where(
            TrainingRosterProfile.is_deleted == False,  # noqa: E712
            TrainingRosterProfile.status != "离职",
            TrainingRosterProfile.department == display_department,
        )
        .distinct()
        .order_by(TrainingRosterProfile.name)
    )).scalars().all()
    return success_response(data={"names": list(rows)})


class DeptTrainingPersonnelCreateBody(BaseModel):
    display_department: str
    variety: str | None = None
    department: str
    training_admin: str | None = None
    department_head: str | None = None
    safety_officer: str | None = None
    level1_trainer: str | None = None


@router.post("/dept-training-personnel", summary="新增部门培训人员")
async def create_dept_training_personnel(
    payload: DeptTrainingPersonnelCreateBody,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    from app.modules.hr.models import DeptTrainingPersonnel

    hr_scope.ensure_dept_writable([payload.department, payload.display_department])
    t = DeptTrainingPersonnel(**payload.model_dump())
    session.add(t)
    await session.flush()
    return success_response(
        data=DeptTrainingPersonnelResponse.model_validate(t).model_dump(mode="json"),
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
    from app.modules.hr.models import DeptTrainingPersonnel

    t = (
        await session.execute(
            select(DeptTrainingPersonnel).where(
                DeptTrainingPersonnel.id == item_id,
                DeptTrainingPersonnel.is_deleted == False,  # noqa: E712
            )
        )
    ).scalar_one_or_none()
    if not t:
        raise HTTPException(404, "记录不存在")
    hr_scope.ensure_dept_writable([t.department, t.display_department, payload.department, payload.display_department])
    for k, v in payload.model_dump(exclude_unset=True).items():
        setattr(t, k, v)
    await session.flush()
    # UPDATE 不会回填 onupdate 的 updated_at，异步下直接序列化会触发 MissingGreenlet，必须重新查一次
    t = (
        await session.execute(
            select(DeptTrainingPersonnel)
            .where(DeptTrainingPersonnel.id == item_id)
            .execution_options(populate_existing=True)
        )
    ).scalar_one()
    return success_response(
        data=DeptTrainingPersonnelResponse.model_validate(t).model_dump(mode="json"),
        message="更新成功",
    )


@router.delete("/dept-training-personnel/{item_id}", summary="删除部门培训人员")
async def delete_dept_training_personnel(
    item_id: UUID,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    from app.modules.hr.models import DeptTrainingPersonnel

    t = (
        await session.execute(
            select(DeptTrainingPersonnel).where(
                DeptTrainingPersonnel.id == item_id,
                DeptTrainingPersonnel.is_deleted == False,  # noqa: E712
            )
        )
    ).scalar_one_or_none()
    if not t:
        raise HTTPException(404, "记录不存在")
    hr_scope.ensure_dept_writable([t.department, t.display_department])
    t.is_deleted = True
    await session.flush()
    return success_response(message="删除成功")


def _map_dept_personnel_columns(header_row: tuple[Any, ...]) -> dict[str, int] | None:
    """按表头文字识别部门培训人员表的列序，返回 {字段名: 列下标}。

    兼容两种列序：完整模板（含部门/培训管理员）与三角色简表
    （序号/体现部门/品种/安全员/部门负责人/一级培训师，部门缺省取体现部门）。
    「部门」「负责人」只做整词匹配，避免吃掉「体现部门」「部门负责人」；
    识别不出体现部门列则返回 None，由调用方走旧版位置式解析兜底。
    """
    field_by_header = {
        "体现部门": "display_department",
        "品种": "variety",
        "部门": "department",
        "培训管理员": "training_admin",
        "安全员": "safety_officer",
        "部门负责人": "department_head",
        "负责人": "department_head",
        "一级培训师": "level1_trainer",
        "培训师": "level1_trainer",
    }
    by_field: dict[str, int] = {}
    for idx, cell in enumerate(header_row or ()):
        text_value = str(cell).strip() if cell is not None else ""
        field = field_by_header.get(text_value)
        if field:
            by_field.setdefault(field, idx)
    if "display_department" in by_field:
        return by_field
    return None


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
        from app.modules.hr.xlsx_utils import read_first_sheet_rows

        all_rows = read_first_sheet_rows(content)
        if not all_rows:
            raise HTTPException(400, "上传文件没有数据行")

        colmap = _map_dept_personnel_columns(all_rows[0])
        rows = all_rows[1:]  # 首行是表头（可识别与否都跳过）
        if colmap is None:
            # 旧版位置式格式兜底：表头不可识别，row[1..6]=体现部门/品种/部门/培训管理员/负责人/一级培训师
            colmap = {"display_department": 1, "variety": 2, "department": 3,
                      "training_admin": 4, "department_head": 5, "level1_trainer": 6}

        created = 0
        updated = 0
        skipped = 0

        def _cell(row: tuple[Any, ...], idx: int | None) -> str | None:
            if idx is None or len(row) <= idx or row[idx] is None:
                return None
            value = str(row[idx]).strip()
            return value or None

        for row in rows:
            display_dept = _cell(row, colmap.get("display_department"))
            if not display_dept:
                continue
            variety = _cell(row, colmap.get("variety"))
            department = _cell(row, colmap.get("department")) or display_dept
            # 本部门数据范围：非本部门行跳过
            if not hr_scope.is_unrestricted:
                try:
                    hr_scope.ensure_dept_writable([display_dept, department])
                except Exception:
                    skipped += 1
                    continue
            training_admin = _cell(row, colmap.get("training_admin"))
            department_head = _cell(row, colmap.get("department_head"))
            safety_officer = _cell(row, colmap.get("safety_officer"))
            level1_trainer = _cell(row, colmap.get("level1_trainer"))

            from app.modules.hr.models import DeptTrainingPersonnel

            # 按体现部门+品种去重查找
            existing_q = select(DeptTrainingPersonnel).where(
                DeptTrainingPersonnel.is_deleted == False,  # noqa: E712
                DeptTrainingPersonnel.display_department == display_dept,
            )
            if variety:
                existing_q = existing_q.where(DeptTrainingPersonnel.variety == variety)
            else:
                existing_q = existing_q.where(DeptTrainingPersonnel.variety.is_(None))

            existing = (await session.execute(existing_q)).scalar_one_or_none()

            if existing:
                existing.department = department
                existing.training_admin = training_admin
                existing.department_head = department_head
                existing.safety_officer = safety_officer
                existing.level1_trainer = level1_trainer
                updated += 1
            else:
                t = DeptTrainingPersonnel(
                    display_department=display_dept,
                    variety=variety,
                    department=department,
                    training_admin=training_admin,
                    department_head=department_head,
                    safety_officer=safety_officer,
                    level1_trainer=level1_trainer,
                )
                session.add(t)
                created += 1

        await session.flush()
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
    from app.modules.hr.models import SopCatalog
    item = (await session.execute(
        select(SopCatalog).where(SopCatalog.id == item_id, SopCatalog.is_deleted == False)  # noqa: E712
    )).scalar_one_or_none()
    if not item:
        raise HTTPException(404, "SOP条目不存在")
    # 数据范围：删除会连带软删同部门岗位培训行，先校验条目部门在授权范围内
    hr_scope.ensure_dept_writable([item.department])
    # 软删除目录条目；仅软删除与该条目直接关联的岗位培训行（按 SOP 编号/文件名匹配），
    # 不动手工维护的同岗位其他培训内容
    from app.modules.hr.models import PositionTraining
    linked: Sequence[PositionTraining] = []
    if item.sop_number or item.file_name:
        # 两个标识都为空时不联动删除：按部门（+岗位）退化匹配会把
        # 该部门下全部手工维护的岗位培训行误删
        pt_conds = [PositionTraining.department == item.department]
        if item.position_name:
            pt_conds.append(PositionTraining.position_name == item.position_name)
        if item.sop_number:
            pt_conds.append(PositionTraining.sop_number == item.sop_number)
        else:
            pt_conds.append(PositionTraining.file_name == item.file_name)
        linked = (await session.execute(
            select(PositionTraining).where(
                *pt_conds, PositionTraining.is_deleted == False  # noqa: E712
            )
        )).scalars().all()
    for pt in linked:
        pt.is_deleted = True
    item.is_deleted = True
    await session.flush()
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
    allowed = None if hr_scope.is_unrestricted else hr_scope.scoped_departments
    if not hr_scope.is_unrestricted and not allowed:
        raise ForbiddenException("数据范围限制：仅可操作本人相关数据")
    try:
        content = await file.read()
        result = await service.upload_sop_catalog(content, allowed_departments=allowed, filename=file.filename)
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
    from app.core.response import paginated_response
    from app.modules.hr.models import SopCatalog

    query = select(SopCatalog).where(SopCatalog.is_deleted == False)  # noqa: E712
    count_q = select(func.count()).select_from(SopCatalog).where(SopCatalog.is_deleted == False)  # noqa: E712
    # 数据范围：范围受限的培训管理员只看到授权部门的目录（与删除/上传同口径）
    if not hr_scope.is_unrestricted:
        if not hr_scope.scoped_departments:
            return paginated_response(data=[], page=page, page_size=page_size, total=0)
        if department and department not in hr_scope.scoped_departments:
            raise ForbiddenException("数据范围限制：仅可查看授权部门")
        query = query.where(SopCatalog.department.in_(hr_scope.scoped_departments))
        count_q = count_q.where(SopCatalog.department.in_(hr_scope.scoped_departments))
    if department:
        query = query.where(SopCatalog.department == department)
        count_q = count_q.where(SopCatalog.department == department)
    if category:
        query = query.where(SopCatalog.category == category)
        count_q = count_q.where(SopCatalog.category == category)
    if keyword:
        query = query.where(SopCatalog.file_name.ilike(f"%{keyword}%"))
        count_q = count_q.where(SopCatalog.file_name.ilike(f"%{keyword}%"))

    total = (await session.execute(count_q)).scalar() or 0
    # 排序必须落到唯一键上：类别、文件名称两列大量并列，只按它们排序时分页结果不稳定——
    # 并列行每次查询先后不同，OFFSET 翻页会漏行、重行（本地库 3011 条实测只翻出 2919 条不重复）
    rows = (await session.execute(
        query.order_by(
            SopCatalog.category, SopCatalog.file_name,
            SopCatalog.department, SopCatalog.position_name, SopCatalog.id,
        ).offset((page - 1) * page_size).limit(page_size)
    )).scalars().all()

    return paginated_response(
        data=[SopCatalogResponse.model_validate(r).model_dump(mode="json") for r in rows],
        page=page, page_size=page_size, total=total,
    )


@router.get("/sop-catalog/departments", summary="SOP目录部门列表")
async def list_sop_catalog_departments(
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    """返回 SOP 目录中所有不重复的部门名称（范围受限用户只返回授权部门）。"""
    from app.modules.hr.models import SopCatalog

    stmt = (
        select(SopCatalog.department)
        .where(SopCatalog.is_deleted == False, SopCatalog.department.isnot(None))  # noqa: E712
        .distinct()
        .order_by(SopCatalog.department)
    )
    if not hr_scope.is_unrestricted:
        if not hr_scope.scoped_departments:
            return success_response(data=[])
        stmt = stmt.where(SopCatalog.department.in_(hr_scope.scoped_departments))
    result = await session.execute(stmt)
    # 顺序用培训系统的部门顺序；不在顺序表里的部门保持名称序排在后面
    return success_response(data=sort_training_departments(row[0] for row in result.all()))


@router.get("/sop-catalog/categories", summary="SOP目录分类列表")
async def list_sop_catalog_categories(
    department: str | None = Query(None, description="按部门筛选"),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    """返回 SOP 目录中所有不重复的分类名称，可按部门筛选（范围受限用户只返回授权部门）。"""
    from app.modules.hr.models import SopCatalog

    stmt = (
        select(SopCatalog.category)
        .where(SopCatalog.is_deleted == False, SopCatalog.category.isnot(None))  # noqa: E712
        .distinct()
        .order_by(SopCatalog.category)
    )
    if not hr_scope.is_unrestricted:
        if not hr_scope.scoped_departments:
            return success_response(data=[])
        if department and department not in hr_scope.scoped_departments:
            raise ForbiddenException("数据范围限制：仅可查看授权部门")
        stmt = stmt.where(SopCatalog.department.in_(hr_scope.scoped_departments))
    if department:
        stmt = stmt.where(SopCatalog.department == department)
    result = await session.execute(stmt)
    categories = [row[0] for row in result.all()]
    return success_response(data=categories)
