"""月度绩效考核数据访问。"""

from collections.abc import Collection
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import delete, desc, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.modules.hr.models.organization import HrDepartment
from app.modules.hr.models.performance import (
    MonthlyPerformanceEvaluation,
    PerformanceCategory,
    PerformanceCategoryScore,
    PerformanceDeptWeight,
    PerformanceEvaluationItem,
)


class PerformanceEvaluationRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def list_evaluations(
        self, *, month: str | None = None, department: str | None = None,
        status: str | None = None, departments: frozenset[str] | None = None,
        page: int = 1, page_size: int = 20,
    ) -> tuple[list[MonthlyPerformanceEvaluation], int]:
        stmt = select(MonthlyPerformanceEvaluation).where(
            MonthlyPerformanceEvaluation.is_deleted == False  # noqa: E712
        ).options(selectinload(MonthlyPerformanceEvaluation.items))
        count_stmt = select(func.count()).select_from(MonthlyPerformanceEvaluation).where(
            MonthlyPerformanceEvaluation.is_deleted == False  # noqa: E712
        )
        if month:
            stmt = stmt.where(MonthlyPerformanceEvaluation.evaluation_month == month)
            count_stmt = count_stmt.where(MonthlyPerformanceEvaluation.evaluation_month == month)
        if department:
            stmt = stmt.where(MonthlyPerformanceEvaluation.department == department)
            count_stmt = count_stmt.where(MonthlyPerformanceEvaluation.department == department)
        if status:
            stmt = stmt.where(MonthlyPerformanceEvaluation.status == status)
            count_stmt = count_stmt.where(MonthlyPerformanceEvaluation.status == status)
        if departments is not None:
            stmt = stmt.where(MonthlyPerformanceEvaluation.department.in_(departments))
            count_stmt = count_stmt.where(MonthlyPerformanceEvaluation.department.in_(departments))
        stmt = stmt.order_by(desc(MonthlyPerformanceEvaluation.evaluation_month), MonthlyPerformanceEvaluation.department)
        stmt = stmt.offset((page - 1) * page_size).limit(page_size)
        result = await self.session.execute(stmt)
        total = (await self.session.execute(count_stmt)).scalar() or 0
        return list(result.unique().scalars().all()), total

    async def get_by_id(self, evaluation_id: UUID) -> MonthlyPerformanceEvaluation | None:
        result = await self.session.execute(
            select(MonthlyPerformanceEvaluation)
            .where(MonthlyPerformanceEvaluation.id == evaluation_id)
            .where(MonthlyPerformanceEvaluation.is_deleted == False)  # noqa: E712
            .options(selectinload(MonthlyPerformanceEvaluation.items))
        )
        return result.unique().scalar_one_or_none()

    async def get_by_month_dept(self, month: str, department: str) -> MonthlyPerformanceEvaluation | None:
        result = await self.session.execute(
            select(MonthlyPerformanceEvaluation)
            .where(MonthlyPerformanceEvaluation.evaluation_month == month)
            .where(MonthlyPerformanceEvaluation.department == department)
            .where(MonthlyPerformanceEvaluation.is_deleted == False)  # noqa: E712
            .options(selectinload(MonthlyPerformanceEvaluation.items))
        )
        return result.unique().scalar_one_or_none()

    async def create(self, evaluation: MonthlyPerformanceEvaluation) -> MonthlyPerformanceEvaluation:
        self.session.add(evaluation)
        await self.session.flush()
        return evaluation

    async def update(self, evaluation: MonthlyPerformanceEvaluation) -> MonthlyPerformanceEvaluation:
        await self.session.flush()
        result = await self.session.execute(
            select(MonthlyPerformanceEvaluation)
            .where(MonthlyPerformanceEvaluation.id == evaluation.id)
            .options(selectinload(MonthlyPerformanceEvaluation.items))
        )
        return result.unique().scalar_one()

    async def delete_items(self, evaluation_id: UUID) -> None:
        await self.session.execute(
            delete(PerformanceEvaluationItem).where(
                PerformanceEvaluationItem.evaluation_id == evaluation_id
            )
        )

    async def upsert_items(
        self, evaluation_id: UUID, items: list[dict[str, Any]],
    ) -> list[PerformanceEvaluationItem]:
        await self.delete_items(evaluation_id)
        new_items: list[PerformanceEvaluationItem] = []
        for i, item_data in enumerate(items):
            item = PerformanceEvaluationItem(
                evaluation_id=evaluation_id,
                category=item_data.get("category", "key_work"),
                indicator=item_data.get("indicator", ""),
                standard=item_data.get("standard"),
                weight=item_data.get("weight", 0),
                self_score=item_data.get("self_score"),
                leader_score=item_data.get("leader_score"),
                final_score=item_data.get("final_score"),
                completion=item_data.get("completion"),
                sort_order=item_data.get("sort_order", i),
            )
            self.session.add(item)
            new_items.append(item)
        await self.session.flush()
        return new_items

    # ─── 考核项目配置 ───

    async def list_categories(self) -> list[PerformanceCategory]:
        result = await self.session.execute(
            select(PerformanceCategory).where(PerformanceCategory.is_deleted == False)  # noqa: E712
            .order_by(PerformanceCategory.sort_order)
        )
        return list(result.scalars().all())

    async def get_category_by_id(self, cid: UUID) -> PerformanceCategory | None:
        result = await self.session.execute(
            select(PerformanceCategory).where(
                PerformanceCategory.id == cid,
                PerformanceCategory.is_deleted == False,  # noqa: E712
            )
        )
        return result.scalar_one_or_none()

    async def create_category(self, cat: PerformanceCategory) -> PerformanceCategory:
        self.session.add(cat)
        await self.session.flush()
        return cat

    async def update_category(self, cat: PerformanceCategory) -> PerformanceCategory:
        await self.session.flush()
        result = await self.session.execute(
            select(PerformanceCategory).where(PerformanceCategory.id == cat.id)
        )
        return result.scalar_one()

    async def delete_category(self, cid: UUID) -> None:
        cat = await self.get_category_by_id(cid)
        if cat:
            cat.is_deleted = True
            await self.session.flush()

    # ─── 考核项目评分 ───

    async def get_category_scores(self, evaluation_id: UUID) -> list[PerformanceCategoryScore]:
        result = await self.session.execute(
            select(PerformanceCategoryScore).where(
                PerformanceCategoryScore.evaluation_id == evaluation_id,
                PerformanceCategoryScore.is_deleted == False,  # noqa: E712
            )
        )
        return list(result.scalars().all())

    async def upsert_category_score(
        self, evaluation_id: UUID, category_id: UUID, score: float | None,
        scored_by: str | None, weight: float = 0,
    ) -> PerformanceCategoryScore:
        result = await self.session.execute(
            select(PerformanceCategoryScore).where(
                PerformanceCategoryScore.evaluation_id == evaluation_id,
                PerformanceCategoryScore.category_id == category_id,
                PerformanceCategoryScore.is_deleted == False,  # noqa: E712
            )
        )
        existing = result.scalar_one_or_none()
        if existing:
            existing.score = score
            existing.weight = weight
            existing.scored_by = scored_by
            existing.scored_at = datetime.now(UTC)
            await self.session.flush()
            return existing
        new_score = PerformanceCategoryScore(
            evaluation_id=evaluation_id,
            category_id=category_id,
            score=score,
            weight=weight,
            scored_by=scored_by,
            scored_at=datetime.now(UTC),
        )
        self.session.add(new_score)
        await self.session.flush()
        return new_score

    # ─── 部门权重配置 ───

    async def get_dept_weights(self, category_id: UUID) -> list[PerformanceDeptWeight]:
        result = await self.session.execute(
            select(PerformanceDeptWeight).where(
                PerformanceDeptWeight.category_id == category_id,
                PerformanceDeptWeight.is_deleted == False,  # noqa: E712
            )
        )
        return list(result.scalars().all())

    async def get_dept_weight(self, category_id: UUID, department: str) -> PerformanceDeptWeight | None:
        result = await self.session.execute(
            select(PerformanceDeptWeight).where(
                PerformanceDeptWeight.category_id == category_id,
                PerformanceDeptWeight.department == department,
                PerformanceDeptWeight.is_deleted == False,  # noqa: E712
            )
        )
        return result.scalar_one_or_none()

    async def upsert_dept_weight(self, category_id: UUID, department: str, weight: float) -> PerformanceDeptWeight:
        existing = await self.get_dept_weight(category_id, department)
        if existing:
            existing.weight = weight
            await self.session.flush()
            return existing
        dw = PerformanceDeptWeight(category_id=category_id, department=department, weight=weight)
        self.session.add(dw)
        await self.session.flush()
        return dw

    # ─── 批量生成 / 评分保存 / 汇总报表（自路由层下沉） ───

    async def list_active_department_names(self) -> list[str]:
        result = await self.session.execute(
            select(HrDepartment.name).where(HrDepartment.is_deleted == False)  # noqa: E712
        )
        return list(result.scalars().all())

    async def get_evaluation_by_id(self, evaluation_id: UUID) -> MonthlyPerformanceEvaluation | None:
        """不带软删过滤的取单（评分矩阵 / 总分重算需要读到任意状态记录）。"""
        result = await self.session.execute(
            select(MonthlyPerformanceEvaluation).where(
                MonthlyPerformanceEvaluation.id == evaluation_id
            )
        )
        return result.scalar_one_or_none()

    async def get_active_evaluation_by_id(
        self, evaluation_id: UUID,
    ) -> MonthlyPerformanceEvaluation | None:
        result = await self.session.execute(
            select(MonthlyPerformanceEvaluation).where(
                MonthlyPerformanceEvaluation.id == evaluation_id,
                MonthlyPerformanceEvaluation.is_deleted == False,  # noqa: E712
            )
        )
        return result.scalar_one_or_none()

    async def list_scored_scores(self, evaluation_id: UUID) -> list[PerformanceCategoryScore]:
        result = await self.session.execute(
            select(PerformanceCategoryScore).where(
                PerformanceCategoryScore.evaluation_id == evaluation_id,
                PerformanceCategoryScore.is_deleted == False,  # noqa: E712
                PerformanceCategoryScore.score.isnot(None),
            )
        )
        return list(result.scalars().all())

    async def get_categories_by_ids(self, category_ids: set[UUID]) -> list[PerformanceCategory]:
        result = await self.session.execute(
            select(PerformanceCategory).where(PerformanceCategory.id.in_(category_ids))
        )
        return list(result.scalars().all())

    async def list_evaluations_by_month(
        self, month: str, departments: frozenset[str] | None = None,
    ) -> list[MonthlyPerformanceEvaluation]:
        stmt = select(MonthlyPerformanceEvaluation).where(
            MonthlyPerformanceEvaluation.evaluation_month == month,
            MonthlyPerformanceEvaluation.is_deleted == False,  # noqa: E712
        )
        if departments is not None:
            stmt = stmt.where(
                MonthlyPerformanceEvaluation.department.in_(departments)
            )
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def list_scores_by_evaluation_ids(
        self, evaluation_ids: Collection[UUID],
    ) -> list[PerformanceCategoryScore]:
        result = await self.session.execute(
            select(PerformanceCategoryScore).where(
                PerformanceCategoryScore.evaluation_id.in_(evaluation_ids),
                PerformanceCategoryScore.is_deleted == False,  # noqa: E712
            )
        )
        return list(result.scalars().all())

    async def list_all_categories(self) -> list[PerformanceCategory]:
        result = await self.session.execute(
            select(PerformanceCategory).where(
                PerformanceCategory.is_deleted == False  # noqa: E712
            )
        )
        return list(result.scalars().all())
