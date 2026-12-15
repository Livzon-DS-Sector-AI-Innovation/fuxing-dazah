"""试用期转正通知接口：给待转正员工推送「请发起转正申请」卡片。

转正申请与审批都在飞书里办，平台不承载试用期审批流程，本路由只留通知这一个入口。
"""

from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.response import success_response
from app.modules.hr.deps import HrAccessContext, get_hr_scope
from app.modules.hr.repository.employee import EmployeeRepository
from app.modules.hr.service.probation_notify import notify_start_regularization

router = APIRouter(tags=["HR-试用期转正"])


@router.post("/employees/{employee_id}/notify-probation-start", summary="推送「请发起转正申请」通知给员工本人")
async def notify_probation_start(
    employee_id: UUID,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    """转正申请由员工在飞书发起：HR 从这里推送提醒卡片给待转正员工。"""
    employee = await EmployeeRepository(session).get_by_id(employee_id)
    if employee is None:
        raise HTTPException(404, "员工不存在")
    hr_scope.ensure_can_access_employee(employee)
    # 品种限定：同部门里非授权品种的人也不可见（合并 main 时冲掉过一次，与员工档案等接口同一道闸）
    await hr_scope.ensure_person_visible(session, employee.employee_number)
    failure = await notify_start_regularization(employee)
    if failure:
        raise HTTPException(400, failure)
    return success_response(message=f"已推送转正发起通知给 {employee.name}")

