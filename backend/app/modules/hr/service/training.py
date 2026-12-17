"""培训台账与年度培训计划服务。"""

from datetime import date
from uuid import UUID

from sqlalchemy import select
from sqlalchemy import update as _update_stmt
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import DuplicateException, NotFoundException
from app.modules.hr.models.training import (
    AnnualTrainingPlan,
    AnnualTrainingPlanItem,
    TrainingLedger,
    TrainingLedgerPage,
)
from app.modules.hr.repository.training import (
    AnnualTrainingPlanItemRepository,
    AnnualTrainingPlanRepository,
    TrainingLedgerPageRepository,
    TrainingLedgerRepository,
)
from app.modules.hr.schemas.training import (
    AnnualTrainingPlanCreate,
    AnnualTrainingPlanItemBatchUpdate,
    AnnualTrainingPlanUpdate,
    TrainingLedgerCreate,
    TrainingLedgerPageCreate,
    TrainingLedgerUpdate,
)


class TrainingLedgerService:
    def __init__(self, session: AsyncSession) -> None:
        self.repo = TrainingLedgerRepository(session)

    async def get_record(self, record_id: UUID) -> TrainingLedger:
        record = await self.repo.get_by_id(record_id)
        if not record:
            raise NotFoundException("培训台账记录", str(record_id))
        return record

    async def create_record(self, data: TrainingLedgerCreate) -> TrainingLedger:
        # 去重：同员工+同日期+同主题视为重复
        existing = await self.repo.session.execute(
            select(TrainingLedger).where(
                TrainingLedger.employee_number == data.employee_number,
                TrainingLedger.training_date == data.training_date,
                TrainingLedger.training_subject == data.training_subject,
                TrainingLedger.is_deleted == False,  # noqa: E712
            )
        )
        dup = existing.scalar_one_or_none()
        if dup:
            return dup
        record = TrainingLedger(**data.model_dump())
        return await self.repo.create(record)

    async def update_record(
        self, record_id: UUID, data: TrainingLedgerUpdate
    ) -> TrainingLedger:
        record = await self.get_record(record_id)
        update_data = data.model_dump(exclude_unset=True)
        for field, value in update_data.items():
            setattr(record, field, value)
        return await self.repo.update(record)

    async def delete_record(self, record_id: UUID) -> None:
        record = await self.get_record(record_id)
        record.is_deleted = True
        await self.repo.session.flush()

    async def list_records(
        self,
        *,
        employee_number: str | None = None,
        date_from: date | None = None,
        date_to: date | None = None,
        page: int = 1,
        page_size: int = 20,
        sort_by: str = "training_date",
        sort_order: str = "asc",
        source_types: frozenset[str] | None = None,
    ) -> tuple[list[TrainingLedger], int]:
        # 排除已离职员工的培训记录
        from app.modules.hr.models import OnboardingRecord
        departed_subq = select(OnboardingRecord.employee_number).where(
            OnboardingRecord.is_deleted == False,  # noqa: E712
            OnboardingRecord.is_employed == "否",
        )
        return await self.repo.list_records(
            employee_number=employee_number,
            date_from=date_from,
            date_to=date_to,
            page=page,
            page_size=page_size,
            sort_by=sort_by,
            sort_order=sort_order,
            exclude_employee_numbers=departed_subq,
            source_types=source_types,
        )

    async def create_from_notification(
        self,
        *,
        employee_number: str,
        training_date: date,
        training_subject: str,
        training_method: str | None,
        trainer: str | None,
        source_id: str | None = None,
    ) -> TrainingLedger | None:
        """当培训通知包含特定员工时，自动创建培训台账记录。"""
        if source_id:
            existing = await self.repo.get_by_source("notification", source_id)
            if existing:
                return existing

        record = TrainingLedger(
            employee_number=employee_number,
            training_date=training_date,
            training_subject=training_subject,
            training_method=training_method,
            trainer=trainer,
            source_type="notification",
            source_id=source_id,
        )
        return await self.repo.create(record)


class TrainingLedgerPageService:
    def __init__(self, session: AsyncSession) -> None:
        self.repo = TrainingLedgerPageRepository(session)

    async def list_pages(self) -> list[TrainingLedgerPage]:
        return await self.repo.list_pages()

    async def list_pages_with_department(self) -> list[tuple[TrainingLedgerPage, str | None]]:
        return await self.repo.list_pages_with_department()

    async def create_page(self, data: TrainingLedgerPageCreate) -> TrainingLedgerPage:
        existing = await self.repo.get_by_employee_number(data.employee_number)
        if existing:
            raise DuplicateException("培训台账页面", data.employee_number)
        page = TrainingLedgerPage(**data.model_dump())
        return await self.repo.create(page)


class AnnualTrainingPlanService:
    def __init__(self, session: AsyncSession) -> None:
        self.repo = AnnualTrainingPlanRepository(session)
        self.item_repo = AnnualTrainingPlanItemRepository(session)

    async def get_plan(self, plan_id: UUID) -> AnnualTrainingPlan:
        plan = await self.repo.get_by_id(plan_id)
        if not plan:
            raise NotFoundException("年度培训计划", str(plan_id))
        return plan

    async def create_plan(
        self, data: AnnualTrainingPlanCreate, *, created_by: UUID | None = None,
    ) -> AnnualTrainingPlan:
        """创建计划并落 created_by；查重按「同年度同部门同上传人」——独立计划形态下
        不同上传人的同名计划共存，重复只在自己名下判（created_by=None 即存量无上传人一类）。
        例外（review 10）：「厂级」是全厂唯一一份，查重不做上传人分桶。"""
        existing = await self.repo.get_by_year_and_department(
            data.year, data.department,
            created_by=created_by, ignore_owner=(data.department == "厂级"),
        )
        if existing:
            # 提示里带上年度和部门：页面把这句话原样弹给用户，只写「年度培训计划已存在」看不出是哪一份
            raise DuplicateException(
                f"{data.year}年「{data.department}」的年度培训计划", f"{data.year}年-{data.department}"
            )
        plan = AnnualTrainingPlan(**data.model_dump(), created_by=created_by)
        return await self.repo.create(plan)

    async def update_plan(self, plan_id: UUID, data: AnnualTrainingPlanUpdate) -> AnnualTrainingPlan:
        plan = await self.get_plan(plan_id)
        update_data = data.model_dump(exclude_unset=True)
        for field, value in update_data.items():
            setattr(plan, field, value)
        return await self.repo.update(plan)

    async def delete_plan(self, plan_id: UUID) -> None:
        """软删计划（先软删其明细；原硬删在有明细时触发 FK 违规 500）。"""
        from app.modules.hr.models import AnnualTrainingPlanItem
        await self.repo.session.execute(
            _update_stmt(AnnualTrainingPlanItem)
            .where(
                AnnualTrainingPlanItem.plan_id == plan_id,
                AnnualTrainingPlanItem.is_deleted.is_(False),
            )
            .values(is_deleted=True)
        )
        await self.repo.session.execute(
            _update_stmt(AnnualTrainingPlan)
            .where(
                AnnualTrainingPlan.id == plan_id,
                AnnualTrainingPlan.is_deleted.is_(False),
            )
            .values(is_deleted=True)
        )

    async def list_plans(
        self,
        *,
        year: int | None = None,
        department: str | None = None,
        departments: set[str] | None = None,
        visible_owner_id: UUID | None = None,
        legacy_departments: set[str] | None = None,
        page: int = 1,
        page_size: int = 20,
    ) -> tuple[list[AnnualTrainingPlan], int]:
        return await self.repo.list_plans(
            year=year,
            department=department,
            departments=departments,
            visible_owner_id=visible_owner_id,
            legacy_departments=legacy_departments,
            page=page,
            page_size=page_size,
        )


class AnnualTrainingPlanItemService:
    def __init__(self, session: AsyncSession) -> None:
        self.repo = AnnualTrainingPlanItemRepository(session)
        self.plan_repo = AnnualTrainingPlanRepository(session)

    async def list_items(self, plan_id: UUID) -> list[AnnualTrainingPlanItem]:
        return await self.repo.list_items(plan_id)

    async def batch_update_items(
        self, plan_id: UUID, data: AnnualTrainingPlanItemBatchUpdate
    ) -> list[AnnualTrainingPlanItem]:
        plan = await self.plan_repo.get_by_id(plan_id)
        if not plan:
            raise NotFoundException("年度培训计划", str(plan_id))

        # 删除旧明细
        await self.repo.delete_by_plan_id(plan_id)

        # 创建新明细（统一 add 后一次 flush，避免 N 次往返）
        results: list[AnnualTrainingPlanItem] = []
        for idx, item_data in enumerate(data.items):
            item = AnnualTrainingPlanItem(
                plan_id=plan_id,
                sort_order=idx,
                **item_data.model_dump(exclude={"sort_order"}),
            )
            self.repo.session.add(item)
            results.append(item)
        if results:
            await self.repo.session.flush()
        return results
