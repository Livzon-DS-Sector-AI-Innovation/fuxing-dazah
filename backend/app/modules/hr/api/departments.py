"""组织架构（部门）路由。"""

from uuid import UUID

from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.response import paginated_response, success_response
from app.modules.hr.api._deps import get_department_service
from app.modules.hr.deps import HrAccessContext, get_hr_scope
from app.modules.hr.schemas.organization import (
    DepartmentCreate,
    DepartmentResponse,
    DepartmentUpdate,
)
from app.modules.hr.service.department import DepartmentService
from app.modules.hr.service.department_manager_status import account_statuses
from app.shared.schemas import PageParams

router = APIRouter()


@router.get("/departments", summary="部门列表")
async def list_departments(
    keyword: str | None = Query(None, description="部门名称或编码关键词"),
    page_params: PageParams = Depends(),
    service: DepartmentService = Depends(get_department_service),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
    session: AsyncSession = Depends(get_db),
) -> JSONResponse:
    # 数据范围限制：只返回授权部门
    if hr_scope.scoped_departments:
        if len(hr_scope.scoped_departments) == 1:
            keyword = next(iter(hr_scope.scoped_departments))
            departments, total = await service.list_departments(
                keyword=keyword, page=page_params.page, page_size=page_params.page_size,
            )
        else:
            # 多部门：全量拉取 + 过滤 + 内存分页
            all_deps, _ = await service.list_departments(
                keyword=None, page=1, page_size=1000,
            )
            filtered = [d for d in all_deps if d.name in hr_scope.scoped_departments]
            total = len(filtered)
            start = (page_params.page - 1) * page_params.page_size
            departments = filtered[start:start + page_params.page_size]
    else:
        departments, total = await service.list_departments(
            keyword=keyword, page=page_params.page, page_size=page_params.page_size,
        )
    # 负责人 / 分管领导的账号就绪状态：列表上提示 HR 谁收不到提醒和审批（未登录 / 同名 / 已离职）
    statuses = await account_statuses(session, [
        name
        for department in departments
        for name in (department.department_manager_name, department.supervising_leader_name)
    ])
    data = [
        {
            **DepartmentResponse.model_validate(department).model_dump(mode="json"),
            "manager_account_status": statuses.get(department.department_manager_name or "", ""),
            "leader_account_status": statuses.get(department.supervising_leader_name or "", ""),
        }
        for department in departments
    ]
    return paginated_response(
        data=data,
        page=page_params.page,
        page_size=page_params.page_size,
        total=total,
    )


@router.post("/departments", summary="创建部门")
async def create_department(
    payload: DepartmentCreate,
    service: DepartmentService = Depends(get_department_service),
) -> JSONResponse:
    department = await service.create_department(payload)
    return success_response(
        data=DepartmentResponse.model_validate(department).model_dump(mode="json"),
        message="部门创建成功",
        status_code=201,
    )


@router.get("/departments/{department_id}", summary="部门详情")
async def get_department(
    department_id: UUID,
    service: DepartmentService = Depends(get_department_service),
) -> JSONResponse:
    department = await service.get_department(department_id)
    return success_response(
        data=DepartmentResponse.model_validate(department).model_dump(mode="json"),
    )


@router.put("/departments/{department_id}", summary="更新部门")
async def update_department(
    department_id: UUID,
    payload: DepartmentUpdate,
    service: DepartmentService = Depends(get_department_service),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    existing = await service.get_department(department_id)
    target_name = payload.name or existing.name
    hr_scope.ensure_dept_writable([existing.name, target_name])
    department = await service.update_department(department_id, payload)
    return success_response(
        data=DepartmentResponse.model_validate(department).model_dump(mode="json"),
        message="部门更新成功",
    )


@router.delete("/departments/{department_id}", summary="删除部门")
async def delete_department(
    department_id: UUID,
    service: DepartmentService = Depends(get_department_service),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    existing = await service.get_department(department_id)
    hr_scope.ensure_dept_writable([existing.name])
    await service.delete_department(department_id)
    return success_response(message="部门删除成功")
