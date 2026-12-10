"""老厂台账服务：离职记录、入职台账、离职台账，及与培训人员名单的状态联动。"""

from typing import TYPE_CHECKING, Any
from uuid import UUID

from openpyxl import Workbook
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import ForbiddenException, NotFoundException
from app.modules.hr.models.records import (
    DepartureRecord,
    OffboardingRecord,
    OnboardingRecord,
)
from app.modules.hr.repository.employee import EmployeeRepository
from app.modules.hr.repository.records import (
    DepartureRecordRepository,
    OffboardingRecordRepository,
    OnboardingRecordRepository,
)
from app.modules.hr.schemas.employee import _mask_id_card
from app.modules.hr.schemas.records import (
    DepartureRecordCreate,
    DepartureRecordUpdate,
    OffboardingRecordCreate,
    OffboardingRecordUpdate,
)
from app.modules.hr.service.employee_export import _fmt_date, _fmt_list
from app.modules.hr.xlsx_utils import write_sheet

if TYPE_CHECKING:
    from app.modules.hr.deps import HrAccessContext
    from app.modules.hr.service.training_person import TrainingPerson


async def _sync_roster_status(
    session: AsyncSession, employee_number: str | None, status: str,
) -> None:
    """离职/复职时同步培训名单状态（培训统计/SOP 选人读名单口径）。

    名单字段独立维护，但 status 是动态事实，必须随总表即时更新；
    否则在下次对账前（或同步未启用时）离职者仍会出现在培训名单里。
    """
    if not employee_number:
        return
    from sqlalchemy import update as _update

    from app.modules.hr.models import TrainingRosterProfile

    await session.execute(
        _update(TrainingRosterProfile)
        .where(
            TrainingRosterProfile.employee_number == employee_number,
            TrainingRosterProfile.is_deleted.is_(False),
        )
        .values(status=status)
    )


class OffboardingRecordService:
    def __init__(self, session: AsyncSession) -> None:
        self.repo = OffboardingRecordRepository(session)
        self.employee_repo = EmployeeRepository(session)

    async def get_record(self, record_id: UUID) -> OffboardingRecord:
        record = await self.repo.get_by_id(record_id)
        if not record:
            raise NotFoundException("离职记录", str(record_id))
        return record

    async def create_record(self, data: OffboardingRecordCreate) -> OffboardingRecord:
        employee = await self.employee_repo.get_by_id(data.employee_id)
        if not employee:
            raise NotFoundException("员工", str(data.employee_id))

        record = OffboardingRecord(**data.model_dump())
        record = await self.repo.create(record)

        # 自动将员工状态更新为离职
        employee.status = "离职"
        await self.employee_repo.update(employee)
        await _sync_roster_status(
            self.repo.session, employee.employee_number, "离职",
        )

        return record

    async def update_record(self, record_id: UUID, data: OffboardingRecordUpdate) -> OffboardingRecord:
        record = await self.get_record(record_id)
        update_data = data.model_dump(exclude_unset=True)

        for field, value in update_data.items():
            setattr(record, field, value)

        result = await self.repo.update(record)

        return result

    async def delete_record(self, record_id: UUID) -> None:
        # 删除离职记录时恢复员工在职状态（与 departure 流程对称）
        record = await self.get_record(record_id)
        if record and record.employee_id:
            employee = await self.employee_repo.get_by_id(record.employee_id)
            if employee and employee.status == "离职":
                employee.status = "在职"
                await self.employee_repo.update(employee)
                await _sync_roster_status(
                    self.repo.session, employee.employee_number, "在职",
                )
        await self.repo.session.execute(text("DELETE FROM hr.offboarding_records WHERE id = :id"), {"id": record_id})

    async def list_records(
        self,
        *,
        employee_id: UUID | None = None,
        keyword: str | None = None,
        page: int = 1,
        page_size: int = 20,
    ) -> tuple[list[OffboardingRecord], int]:
        return await self.repo.list_records(
            employee_id=employee_id,
            keyword=keyword,
            page=page,
            page_size=page_size,
        )

    async def list_records_in_scope(
        self,
        *,
        hr_scope: "HrAccessContext",
        employee_id: UUID | None = None,
        keyword: str | None = None,
        page: int = 1,
        page_size: int = 20,
    ) -> tuple[list[OffboardingRecord], int]:
        """离职记录列表（含数据范围）：不受限时走普通列表，
        受限时 join 员工表在 SQL 层收敛到授权部门/本人（先过滤后分页）。"""
        if hr_scope.is_unrestricted:
            return await self.list_records(
                employee_id=employee_id,
                keyword=keyword,
                page=page,
                page_size=page_size,
            )
        return await self.repo.list_records_scoped(
            hr_scope=hr_scope,
            employee_id=employee_id,
            keyword=keyword,
            page=page,
            page_size=page_size,
        )


class OnboardingRecordService:
    def __init__(self, session: AsyncSession) -> None:
        self.repo = OnboardingRecordRepository(session)

    async def get_record(self, record_id: UUID) -> OnboardingRecord:
        record = await self.repo.get_by_id(record_id)
        if not record:
            raise NotFoundException("入职记录", str(record_id))
        return record

    async def list_records(
        self,
        *,
        department: str | None = None,
        position: str | None = None,
        is_employed: str | None = None,
        year: int | None = None,
        keyword: str | None = None,
        page: int = 1,
        page_size: int = 20,
        sort_by: str = "hire_date",
        sort_order: str = "desc",
    ) -> tuple[list[Any], int]:
        """入职台账列表视图：数据源=员工档案，按入职年份自动归类。"""
        return await self.repo.list_records(
            department=department,
            position=position,
            is_employed=is_employed,
            year=year,
            keyword=keyword,
            page=page,
            page_size=page_size,
            sort_by=sort_by,
            sort_order=sort_order,
        )

    async def ledger_sources(self, employee_numbers: list[str]) -> dict[str, str]:
        """台账来源补充：系统内入职流程记录（审批/飞书同步/招聘入职）。"""
        return await self.repo.ledger_sources(employee_numbers)

    async def list_records_in_scope(
        self,
        *,
        hr_scope: "HrAccessContext",
        department: str | None = None,
        position: str | None = None,
        is_employed: str | None = None,
        year: int | None = None,
        keyword: str | None = None,
        sort_by: str = "hire_date",
        sort_order: str = "desc",
        page: int = 1,
        page_size: int = 20,
    ) -> tuple[list[Any], int]:
        """入职台账列表/导出共用的数据范围收敛（列表端点与导出同口径）。

        单部门：SQL 层按部门过滤；多部门：SQL 不过滤，取回后按授权部门集合后置过滤；
        self_only：keyword 用工号前缀匹配取数，再按工号精确收敛到本人。
        """
        if not hr_scope.is_unrestricted:
            if hr_scope.scoped_departments:
                if len(hr_scope.scoped_departments) == 1:
                    department = next(iter(hr_scope.scoped_departments))
                # 多部门：department 保持 None，service 不过滤，由下方 post-filter 处理
            else:
                keyword = hr_scope.employee_number
        records, total = await self.list_records(
            department=department,
            position=position,
            is_employed=is_employed,
            year=year,
            keyword=keyword,
            sort_by=sort_by,
            sort_order=sort_order,
            page=page,
            page_size=page_size,
        )
        if not hr_scope.is_unrestricted:
            if not hr_scope.scoped_departments:
                # self_only：keyword 为前缀匹配，再按工号精确收敛到本人
                records = [r for r in records if r.employee_number == hr_scope.employee_number]
                total = len(records)
            elif len(hr_scope.scoped_departments) > 1:
                # 多部门：按授权部门集合过滤
                records = [r for r in records if r.department in hr_scope.scoped_departments]
                total = len(records)
        return records, total

    def build_onboarding_export_workbook(
        self, records: list[Any], sources: dict[str, str],
    ) -> Workbook:
        """组装入职台账导出工作簿（导出 = 列表当前筛选结果全量，列与列表端点一致）。"""
        rows = [[
            r.employee_number, r.name, r.department, r.position,
            _fmt_date(r.hire_date), r.education, r.school, r.major, r.phone,
            "否" if r.status == "离职" else "是",
            sources.get(r.employee_number),
        ] for r in records]

        wb = Workbook()
        ws = wb.active
        assert ws is not None
        ws.title = "入职台账"
        write_sheet(
            ws,
            ["工号", "姓名", "部门", "岗位", "入职日期", "学历", "毕业院校", "专业", "手机", "是否在职", "来源"],
            rows,
        )
        return wb

    async def list_training_candidates(
        self,
        *,
        hr_scope: "HrAccessContext",
        keyword: str | None = None,
        year: int | None = None,
        include_completed: bool = False,
    ) -> tuple[list[tuple["TrainingPerson", bool]], dict[str, list[dict[str, Any]]]]:
        """入职培训下拉候选：数据源是培训人员名单（在职 = 非离职），体现部门也取名单。

        转岗/晋升等职位变动后需重新培训：异动过的员工只有重新完成入职培训
        （培训日期不早于最近一次异动生效日期）才算完成，否则重新出现在待培训名单。
        取人与判定都在 training_person 里，与培训管理的其它取人同一个口径。
        """
        from app.modules.hr.service import training_person

        return await training_person.list_training_candidates(
            self.repo.session,
            hr_scope=hr_scope,
            keyword=keyword,
            year=year,
            include_completed=include_completed,
        )

    async def list_training_candidate_years(
        self, *, hr_scope: "HrAccessContext", include_completed: bool = False,
    ) -> list[int]:
        """入职培训候选的年份选项：与候选列表同一批人、同一个数据范围。"""
        from app.modules.hr.service import training_person

        return await training_person.list_training_candidate_years(
            self.repo.session, hr_scope=hr_scope, include_completed=include_completed,
        )

    async def list_hire_years(self, departments: set[str] | None = None) -> list[int]:
        return await self.repo.list_hire_years(departments=departments)

    async def delete_record(self, record_id: UUID) -> None:
        await self.repo.session.execute(text("DELETE FROM hr.onboarding_records WHERE id = :id"), {"id": record_id})


class DepartureRecordService:
    def __init__(self, session: AsyncSession) -> None:
        self.repo = DepartureRecordRepository(session)
        self.employee_repo = EmployeeRepository(session)

    async def get_record(self, record_id: UUID) -> DepartureRecord:
        record = await self.repo.get_by_id(record_id)
        if not record:
            raise NotFoundException("离职台账记录", str(record_id))
        return record

    async def list_records(
        self,
        *,
        department: str | None = None,
        departments: set[str] | None = None,
        offboarding_type: str | None = None,
        keyword: str | None = None,
        page: int = 1,
        page_size: int = 20,
        sort_by: str = "offboarding_date",
        sort_order: str = "desc",
    ) -> tuple[list[DepartureRecord], int]:
        return await self.repo.list_records(
            department=department,
            departments=departments,
            offboarding_type=offboarding_type,
            keyword=keyword,
            page=page,
            page_size=page_size,
            sort_by=sort_by,
            sort_order=sort_order,
        )

    async def list_filter_options(
        self, *, departments: set[str] | None = None
    ) -> dict[str, list[str]]:
        """筛选下拉选项：聚合部门/离职类型的现有取值（按数据范围收敛）。"""
        return await self.repo.get_filter_options(departments=departments)

    async def list_records_in_scope(
        self,
        *,
        hr_scope: "HrAccessContext",
        department: str | None = None,
        offboarding_type: str | None = None,
        keyword: str | None = None,
        page: int = 1,
        page_size: int = 20,
        sort_by: str = "offboarding_date",
        sort_order: str = "desc",
    ) -> tuple[list[DepartureRecord], int]:
        """离职台账列表/导出共用的数据范围收敛（列表端点与导出同口径）。

        self_only 无法定位本人记录（台账无工号字段），直接 403；
        单部门：SQL 层按部门过滤；多部门：SQL 层按授权部门集合过滤（先过滤后分页）。
        """
        scoped_departments: set[str] | None = None
        if not hr_scope.is_unrestricted:
            if not hr_scope.scoped_departments:
                # 离职台账无工号字段，self_only 无法定位本人记录
                raise ForbiddenException("数据范围限制：仅可访问本人相关数据")
            if len(hr_scope.scoped_departments) == 1:
                department = next(iter(hr_scope.scoped_departments))
            else:
                # 多部门：SQL 层过滤（先过滤后分页，页内容不再稀疏/为空）
                scoped_departments = set(hr_scope.scoped_departments)
        return await self.repo.list_records(
            department=department,
            departments=scoped_departments if len(hr_scope.scoped_departments) > 1 else None,
            offboarding_type=offboarding_type,
            keyword=keyword,
            sort_by=sort_by,
            sort_order=sort_order,
            page=page,
            page_size=page_size,
        )

    def build_departure_export_workbook(self, records: list[DepartureRecord]) -> Workbook:
        """组装离职台账导出工作簿（身份证全脱敏，多值离职原因逗号拼接）。"""
        rows = [[
            r.name, r.employee_number, r.department, r.team, r.position,
            _fmt_date(r.livo_entry_date), _fmt_date(r.factory_entry_date), _fmt_date(r.work_start_date),
            _fmt_date(r.offboarding_date), r.company_tenure_at_leave,
            r.offboarding_type, _fmt_list(r.offboarding_reason),
            r.education, r.school, r.phone, _mask_id_card(r.id_card),
        ] for r in records]

        wb = Workbook()
        ws = wb.active
        assert ws is not None
        ws.title = "离职台账"
        write_sheet(
            ws,
            ["姓名", "工号", "部门", "班组", "职位", "入丽珠时间", "进厂时间", "参加工作时间",
             "离职日期", "离职时司龄", "离职类型", "离职原因", "学历", "毕业院校", "手机", "身份证号"],
            rows,
        )
        return wb

    async def create_record(self, data: DepartureRecordCreate) -> DepartureRecord:
        record = DepartureRecord(**data.model_dump())
        record = await self.repo.create(record)

        # 自动将对应员工状态更新为离职（按姓名+部门匹配）
        employee = await self.employee_repo.get_by_name_and_department(data.name, data.department)
        if employee and employee.status != "离职":
            employee.status = "离职"
            await self.employee_repo.update(employee)
            await _sync_roster_status(
                self.repo.session, employee.employee_number, "离职",
            )

        # 同步更新入职台账为不在职，确保所有列表过滤生效
        from app.modules.hr.models import OnboardingRecord
        onboarding_q = select(OnboardingRecord).where(
            OnboardingRecord.name == data.name,
            OnboardingRecord.department == data.department,
            OnboardingRecord.is_deleted == False,  # noqa: E712
        )
        onboarding_r = await self.repo.session.execute(onboarding_q)
        for onboarding in onboarding_r.scalars().all():
            if onboarding.is_employed != "否":
                onboarding.is_employed = "否"
                self.repo.session.add(onboarding)

        await self.repo.session.flush()
        return record

    async def update_record(self, record_id: UUID, data: DepartureRecordUpdate) -> DepartureRecord:
        record = await self.get_record(record_id)
        update_data = data.model_dump(exclude_unset=True)
        for field, value in update_data.items():
            setattr(record, field, value)
        return await self.repo.update(record)

    async def delete_record(self, record_id: UUID) -> None:
        # 恢复入职台账的在职状态和员工状态
        record = await self.get_record(record_id)
        from app.modules.hr.models import OnboardingRecord
        onboarding_q = select(OnboardingRecord).where(
            OnboardingRecord.name == record.name,
            OnboardingRecord.department == record.department,
            OnboardingRecord.is_deleted == False,  # noqa: E712
        )
        onboarding_r = await self.repo.session.execute(onboarding_q)
        for onboarding in onboarding_r.scalars().all():
            onboarding.is_employed = "是"
            self.repo.session.add(onboarding)

        employee = await self.employee_repo.get_by_name_and_department(record.name, record.department)
        if employee and employee.status == "离职":
            employee.status = "在职"
            await self.employee_repo.update(employee)
            await _sync_roster_status(
                self.repo.session, employee.employee_number, "在职",
            )

        await self.repo.session.execute(text("DELETE FROM hr.departure_records WHERE id = :id"), {"id": record_id})
