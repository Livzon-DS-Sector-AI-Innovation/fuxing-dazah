"""培训台账与年度培训计划的数据访问。"""

from datetime import date
from typing import Any
from uuid import UUID

from sqlalchemy import and_, asc, desc, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.modules.hr.models.training import (
    AnnualTrainingPlan,
    AnnualTrainingPlanItem,
    PositionTraining,
    SopCatalog,
    TrainingLedger,
    TrainingLedgerPage,
)


class TrainingLedgerRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get_by_id(self, record_id: UUID) -> TrainingLedger | None:
        result = await self.session.execute(
            select(TrainingLedger).where(
                TrainingLedger.id == record_id,
                TrainingLedger.is_deleted.is_(False),
            )
        )
        return result.scalar_one_or_none()

    async def list_records(
        self,
        *,
        employee_number: str | None = None,
        date_from: date | None = None,
        date_to: date | None = None,
        page: int = 1,
        page_size: int = 20,
        sort_by: str = "training_date",
        sort_order: str = "desc",
        exclude_employee_numbers: Any | None = None,
        source_types: frozenset[str] | None = None,
    ) -> tuple[list[TrainingLedger], int]:
        stmt = select(TrainingLedger).where(TrainingLedger.is_deleted.is_(False))

        if source_types is not None:
            stmt = stmt.where(TrainingLedger.source_type.in_(source_types))
        if employee_number:
            stmt = stmt.where(TrainingLedger.employee_number == employee_number)
        if date_from:
            stmt = stmt.where(TrainingLedger.training_date >= date_from)
        if date_to:
            stmt = stmt.where(TrainingLedger.training_date <= date_to)
        if exclude_employee_numbers is not None:
            stmt = stmt.where(TrainingLedger.employee_number.not_in(exclude_employee_numbers))

        count_stmt = select(func.count()).select_from(stmt.subquery())
        sort_column = getattr(TrainingLedger, sort_by, TrainingLedger.training_date)
        order_func = desc if sort_order == "desc" else asc
        data_stmt = (
            stmt.order_by(order_func(sort_column))
            .offset((page - 1) * page_size)
            .limit(page_size)
        )

        total_result = await self.session.execute(count_stmt)
        total = total_result.scalar() or 0

        data_result = await self.session.execute(data_stmt)
        return list(data_result.scalars().all()), total

    async def create(self, record: TrainingLedger) -> TrainingLedger:
        self.session.add(record)
        await self.session.flush()
        return record

    async def update(self, record: TrainingLedger) -> TrainingLedger:
        await self.session.flush()
        result = await self.session.execute(select(TrainingLedger).where(TrainingLedger.id == record.id))
        return result.scalar_one()

    async def soft_delete(self, record: TrainingLedger) -> None:
        record.is_deleted = True
        await self.session.flush()

    async def get_by_source(self, source_type: str, source_id: str) -> TrainingLedger | None:
        result = await self.session.execute(
            select(TrainingLedger).where(
                TrainingLedger.source_type == source_type,
                TrainingLedger.source_id == source_id,
                TrainingLedger.is_deleted.is_(False),
            )
        )
        return result.scalar_one_or_none()


class TrainingLedgerPageRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def list_pages(self) -> list[TrainingLedgerPage]:
        result = await self.session.execute(
            select(TrainingLedgerPage).where(TrainingLedgerPage.is_deleted.is_(False))
        )
        return list(result.scalars().all())

    async def get_by_employee_number(self, employee_number: str) -> TrainingLedgerPage | None:
        result = await self.session.execute(
            select(TrainingLedgerPage).where(
                TrainingLedgerPage.employee_number == employee_number,
                TrainingLedgerPage.is_deleted.is_(False),
            )
        )
        return result.scalar_one_or_none()

    async def list_pages_with_department(self) -> list[tuple[TrainingLedgerPage, str | None]]:
        """List all training ledger pages joined with roster department（培训名单口径）."""
        from app.modules.hr.models import TrainingRosterProfile
        result = await self.session.execute(
            select(TrainingLedgerPage, TrainingRosterProfile.department)
            .outerjoin(
                TrainingRosterProfile,
                and_(
                    TrainingLedgerPage.employee_number == TrainingRosterProfile.employee_number,
                    TrainingRosterProfile.is_deleted.is_(False),
                ),
            )
            .where(TrainingLedgerPage.is_deleted.is_(False))
        )
        return [(row[0], row[1]) for row in result.all()]

    async def create(self, page: TrainingLedgerPage) -> TrainingLedgerPage:
        self.session.add(page)
        await self.session.flush()
        return page


class AnnualTrainingPlanRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get_by_id(self, plan_id: UUID) -> AnnualTrainingPlan | None:
        result = await self.session.execute(
            select(AnnualTrainingPlan)
            .where(AnnualTrainingPlan.id == plan_id, AnnualTrainingPlan.is_deleted.is_(False))
            .options(selectinload(AnnualTrainingPlan.items))
        )
        return result.scalar_one_or_none()

    async def get_by_year_and_department(
        self, year: int, department: str, *,
        created_by: UUID | None = None, ignore_owner: bool = False,
    ) -> AnnualTrainingPlan | None:
        """按年度+部门+上传人查重：created_by=None 表示存量「无上传人」这一类，不是「不过滤」。

        独立计划形态（2026-12-14）下不同上传人的同名计划共存，重复只在自己名下判。
        ignore_owner=True（review 10：厂级计划是全厂唯一一份）时不做上传人分桶——否则
        同一年度会出现多张「厂级」计划，厂级行归哪一张看谁先传。
        """
        result = await self.session.execute(
            select(AnnualTrainingPlan).where(
                AnnualTrainingPlan.year == year,
                AnnualTrainingPlan.department == department,
                *([] if ignore_owner else [(
                    AnnualTrainingPlan.created_by.is_(None)
                    if created_by is None
                    else AnnualTrainingPlan.created_by == created_by
                )]),
                AnnualTrainingPlan.is_deleted.is_(False),
            )
        )
        # first() 而非 scalar_one_or_none：同名计划理论上可能并存多行（并发等），查重取其一即可
        return result.scalars().first()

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
        stmt = select(AnnualTrainingPlan).where(AnnualTrainingPlan.is_deleted.is_(False))

        if year is not None:
            stmt = stmt.where(AnnualTrainingPlan.year == year)
        if visible_owner_id is not None:
            # 仅自己可见（2026-12-14）：「厂级」 + 自己上传 + 存量（无上传人）授权部门计划。
            # legacy_departments 空集合时 in_(set()) 生成恒假条件，fail-closed 不退化
            stmt = stmt.where(or_(
                AnnualTrainingPlan.department == "厂级",
                AnnualTrainingPlan.created_by == visible_owner_id,
                and_(
                    AnnualTrainingPlan.created_by.is_(None),
                    AnnualTrainingPlan.department.in_(legacy_departments or set()),
                ),
            ))
        elif departments is not None:
            # 数据范围：授权部门 + 「厂级」（厂级培训所有部门可见）
            # 空集合必须 fail-closed（in_([]) 生成恒假条件），不能退化为不过滤
            stmt = stmt.where(AnnualTrainingPlan.department.in_(departments))
        elif department:
            stmt = stmt.where(AnnualTrainingPlan.department.ilike(f"%{department}%"))

        count_stmt = select(func.count()).select_from(stmt.subquery())
        total_result = await self.session.execute(count_stmt)
        total = total_result.scalar() or 0

        stmt = stmt.order_by(desc(AnnualTrainingPlan.year), asc(AnnualTrainingPlan.department))
        stmt = stmt.offset((page - 1) * page_size).limit(page_size)

        result = await self.session.execute(stmt)
        return list(result.scalars().all()), total

    async def create(self, plan: AnnualTrainingPlan) -> AnnualTrainingPlan:
        self.session.add(plan)
        await self.session.flush()
        return plan

    async def update(self, plan: AnnualTrainingPlan) -> AnnualTrainingPlan:
        await self.session.flush()
        result = await self.session.execute(select(AnnualTrainingPlan).where(AnnualTrainingPlan.id == plan.id))
        return result.scalar_one()

    async def soft_delete(self, plan: AnnualTrainingPlan) -> None:
        plan.is_deleted = True
        await self.session.flush()


class AnnualTrainingPlanItemRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def list_items(self, plan_id: UUID) -> list[AnnualTrainingPlanItem]:
        result = await self.session.execute(
            select(AnnualTrainingPlanItem)
            .where(
                AnnualTrainingPlanItem.plan_id == plan_id,
                AnnualTrainingPlanItem.is_deleted.is_(False),
            )
            .order_by(asc(AnnualTrainingPlanItem.sort_order), asc(AnnualTrainingPlanItem.created_at))
        )
        return list(result.scalars().all())

    async def get_by_id(self, item_id: UUID) -> AnnualTrainingPlanItem | None:
        result = await self.session.execute(
            select(AnnualTrainingPlanItem).where(
                AnnualTrainingPlanItem.id == item_id,
                AnnualTrainingPlanItem.is_deleted.is_(False),
            )
        )
        return result.scalar_one_or_none()

    async def create(self, item: AnnualTrainingPlanItem) -> AnnualTrainingPlanItem:
        self.session.add(item)
        await self.session.flush()
        return item

    async def update(self, item: AnnualTrainingPlanItem) -> AnnualTrainingPlanItem:
        await self.session.flush()
        result = await self.session.execute(select(AnnualTrainingPlanItem).where(AnnualTrainingPlanItem.id == item.id))
        return result.scalar_one()

    async def delete(self, item: AnnualTrainingPlanItem) -> None:
        await self.session.delete(item)
        await self.session.flush()

    async def delete_by_plan_id(self, plan_id: UUID) -> None:
        """软删计划全部明细（与 delete_plan 同口径）。

        批量编辑会删旧建新（新 UUID），厂级培训批次引用的是旧明细行：
        硬删会让 plan_item_id 悬空，批次材料拿不到培训师/培训方式。软删保住旧行。
        """
        await self.session.execute(
            update(AnnualTrainingPlanItem)
            .where(
                AnnualTrainingPlanItem.plan_id == plan_id,
                AnnualTrainingPlanItem.is_deleted.is_(False),
            )
            .values(is_deleted=True)
        )
        await self.session.flush()


class PositionTrainingRepository:
    """岗位培训内容：岗位培训关联表与 SOP 目录的只读查询。"""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def list_by_department(self, department: str) -> list[dict[str, Any]]:
        """部门下配置过培训内容的岗位，以及各自的培训大类。

        岗位培训关联表本应由 SOP 目录上传时派生，但历史数据可能只落在其中一张表，
        所以两表取并集；培训师、培训方式以关联表为准。
        SOP 目录里没填适用岗位的条目不构成培训岗位。
        """
        linked = (await self.session.execute(
            select(PositionTraining).where(
                PositionTraining.department == department,
                PositionTraining.is_deleted.is_(False),
            ).order_by(PositionTraining.sort_order, PositionTraining.training_category)
        )).scalars().all()
        catalog = (await self.session.execute(
            select(SopCatalog).where(
                SopCatalog.department == department,
                SopCatalog.is_deleted.is_(False),
            ).order_by(SopCatalog.category, SopCatalog.sop_number, SopCatalog.file_name)
        )).scalars().all()

        categories_by_position: dict[str, dict[str, dict[str, str | None]]] = {}
        for linked_row in linked:
            category = categories_by_position.setdefault(linked_row.position_name, {}).setdefault(
                linked_row.training_category,
                {"training_category": linked_row.training_category, "trainer": None, "training_method": None},
            )
            category["trainer"] = category["trainer"] or linked_row.trainer
            category["training_method"] = category["training_method"] or linked_row.training_method
        for catalog_row in catalog:
            if not catalog_row.position_name:
                continue
            name = catalog_row.category or catalog_row.file_name
            categories_by_position.setdefault(catalog_row.position_name, {}).setdefault(
                name,
                {"training_category": name, "trainer": None, "training_method": None},
            )
        return [
            {"position_name": position, "categories": list(categories.values())}
            for position, categories in sorted(categories_by_position.items())
        ]
