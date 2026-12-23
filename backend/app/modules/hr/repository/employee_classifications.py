"""员工自定义分类数据访问。"""

from collections.abc import Sequence
from typing import Any
from uuid import UUID

from sqlalchemy import Row, func, select, text
from sqlalchemy.engine import CursorResult
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.hr.models import EmployeeClassification, EmployeeTag


class EmployeeClassificationRepository:
    """员工分类清单（hr.employee_classifications）与同名标签（hr.employee_tags）的读写。

    标签只按名称关联（无外键），改名 / 删除 / 移除成员都要同步操作 employee_tags。
    """

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def list_by_creator(self, creator: str) -> list[EmployeeClassification]:
        """该创建人的分类清单（按创建时间排序）。"""
        rows = (await self.session.execute(
            select(EmployeeClassification)
            .where(
                EmployeeClassification.is_deleted == False,  # noqa: E712
                EmployeeClassification.created_by == creator,
            )
            .order_by(EmployeeClassification.created_at)
        )).scalars().all()
        return list(rows)

    async def list_tag_counts(self, creator: str) -> dict[str, int]:
        """该创建人名下各标签的活跃行数（分类人数的数据源）。"""
        rows = (await self.session.execute(
            select(EmployeeTag.tag_name, func.count())
            .where(EmployeeTag.is_deleted == False, EmployeeTag.created_by == creator)  # noqa: E712
            .group_by(EmployeeTag.tag_name)
        )).all()
        return {row[0]: row[1] for row in rows}

    async def get_by_id(self, class_id: UUID, creator: str) -> EmployeeClassification | None:
        """按 ID 查询该创建人的未删除分类。"""
        return (await self.session.execute(
            select(EmployeeClassification).where(
                EmployeeClassification.id == class_id,
                EmployeeClassification.is_deleted == False,  # noqa: E712
                EmployeeClassification.created_by == creator,
            )
        )).scalar_one_or_none()

    async def find_active_by_name(self, creator: str, name: str) -> EmployeeClassification | None:
        """按名称查询该创建人的未删除分类（重名校验用）。"""
        return (await self.session.execute(
            select(EmployeeClassification).where(
                EmployeeClassification.is_deleted == False,  # noqa: E712
                EmployeeClassification.created_by == creator,
                EmployeeClassification.name == name,
            )
        )).scalar_one_or_none()

    async def create(self, name: str, creator: str) -> EmployeeClassification:
        c = EmployeeClassification(name=name, created_by=creator)
        self.session.add(c)
        await self.session.commit()
        return c

    async def soft_delete_conflicting_new_tags(self, *, old: str, new: str, cb: str) -> None:
        params = {"old": old, "new": new, "cb": cb}
        # 同一人已另有新名标签：先软删那一行，否则改名会撞「活跃行唯一」部分索引。
        # 只清本人创建的行（2026-12-22 索引按创建人隔离：别的创建人的同名标签不冲突、不能动）
        await self.session.execute(
            text("""
                UPDATE hr.employee_tags b SET is_deleted = true
                FROM hr.employee_tags a
                WHERE a.tag_name = :old AND a.created_by = :cb AND a.is_deleted = false
                  AND b.employee_number = a.employee_number
                  AND b.tag_name = :new AND b.created_by = :cb AND b.is_deleted = false
            """),
            params,
        )

    async def rename_tags(self, *, old: str, new: str, cb: str) -> None:
        params = {"old": old, "new": new, "cb": cb}
        await self.session.execute(
            text("""
                UPDATE hr.employee_tags SET tag_name = :new
                WHERE tag_name = :old AND created_by = :cb AND is_deleted = false
            """),
            params,
        )

    def mark_deleted(self, classification: EmployeeClassification) -> None:
        """软删分类清单项（不落库，随同事务提交）。"""
        classification.is_deleted = True

    async def soft_delete_tags_by_name(self, *, tn: str, cb: str) -> None:
        await self.session.execute(
            text("UPDATE hr.employee_tags SET is_deleted = true WHERE tag_name = :tn AND created_by = :cb AND is_deleted = false"),
            {"tn": tn, "cb": cb},
        )

    async def soft_delete_member_tags(self, *, tn: str, cb: str, nos: list[str]) -> int:
        result = await self.session.execute(
            text("""
                UPDATE hr.employee_tags SET is_deleted = true
                WHERE tag_name = :tn AND created_by = :cb AND is_deleted = false
                  AND employee_number = ANY(:nos)
            """),
            {"tn": tn, "cb": cb, "nos": nos},
        )
        rowcount = result.rowcount if isinstance(result, CursorResult) else 0
        return rowcount

    async def list_members(self, *, tn: str, cb: str) -> Sequence[Row[Any]]:
        """分类成员 = 同名活跃标签关联的培训人员名单行（按部门、工号排序）。"""
        result = await self.session.execute(
            text("""
                SELECT p.name, p.employee_number, p.department, p.position
                FROM hr.employee_tags t
                JOIN hr.training_roster_profiles p
                  ON p.employee_number = t.employee_number AND p.is_deleted = false
                WHERE t.tag_name = :tn AND t.created_by = :cb AND t.is_deleted = false
                ORDER BY p.department, p.employee_number
            """),
            {"tn": tn, "cb": cb},
        )
        return result.fetchall()

    async def commit(self) -> None:
        await self.session.commit()
