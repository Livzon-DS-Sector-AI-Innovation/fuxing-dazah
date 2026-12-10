"""HR 路由层公共依赖：各领域 service 的注入工厂、xlsx 下载响应。"""

from typing import TYPE_CHECKING

from fastapi import Depends
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.modules.hr.deps import HrAccessContext
from app.modules.hr.service.department import DepartmentService
from app.modules.hr.service.employee import EmployeeService
from app.modules.hr.service.records import (
    DepartureRecordService,
    OffboardingRecordService,
    OnboardingRecordService,
)
from app.modules.hr.service.training import TrainingLedgerService

if TYPE_CHECKING:
    from openpyxl import Workbook

    from app.modules.hr.service.training_person import TrainingPerson


def get_employee_service(session: AsyncSession = Depends(get_db)) -> EmployeeService:
    return EmployeeService(session)


def get_department_service(
    session: AsyncSession = Depends(get_db),
) -> DepartmentService:
    return DepartmentService(session)


def get_offboarding_service(
    session: AsyncSession = Depends(get_db),
) -> OffboardingRecordService:
    return OffboardingRecordService(session)


def get_onboarding_service(
    session: AsyncSession = Depends(get_db),
) -> OnboardingRecordService:
    return OnboardingRecordService(session)


def get_departure_service(
    session: AsyncSession = Depends(get_db),
) -> DepartureRecordService:
    return DepartureRecordService(session)


def get_training_ledger_service(
    session: AsyncSession = Depends(get_db),
) -> TrainingLedgerService:
    return TrainingLedgerService(session)


def _xlsx_response(wb: "Workbook", filename: str) -> StreamingResponse:
    """openpyxl 工作簿 → xlsx 下载响应（实现在 xlsx_utils，与 headcount 路由共用）。"""
    from app.modules.hr.xlsx_utils import xlsx_response

    return xlsx_response(wb, filename)


async def _require_training_person(
    session: AsyncSession, hr_scope: HrAccessContext, employee_number: str,
) -> "TrainingPerson":
    """兼容旧名的薄转发：取人与数据范围校验的实现见 service.training_person.require_training_person。"""
    from app.modules.hr.service.training_person import require_training_person

    return await require_training_person(session, hr_scope, employee_number)
