"""员工自定义标签数据访问。"""

from collections.abc import Sequence
from typing import Any

from sqlalchemy import CursorResult, Row, func, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.hr.models import Employee, EmployeeTag


class EmployeeTagRepository:
    """员工标签（hr.employee_tags）的读写，按创建人隔离。"""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get_employee_by_number(self, employee_number: str) -> Employee | None:
        """按工号查询未删除员工（查标签时的数据范围校验用）。"""
        return (await self.session.execute(
            select(Employee).where(
                Employee.employee_number == employee_number,
                Employee.is_deleted == False,  # noqa: E712
            )
        )).scalars().first()

    async def list_tag_counts(self, creator: str) -> Sequence[Row[tuple[str, int]]]:
        """该创建人的全部活跃标签及各自数量（按标签名排序）。"""
        result = await self.session.execute(
            select(EmployeeTag.tag_name, func.count().label('cnt'))
            .where(EmployeeTag.is_deleted == False, EmployeeTag.created_by == creator)  # noqa: E712
            .group_by(EmployeeTag.tag_name)
            .order_by(EmployeeTag.tag_name)
        )
        return result.fetchall()

    async def add_employee_tag(self, *, emp_no: str, tag_name: str, creator: str) -> None:
        # ON CONFLICT DO NOTHING：与活跃行部分唯一索引（employee_number, tag_name, created_by）
        # 配合，并发/重复打标不再 500；别的创建人的同名标签不冲突（按创建人隔离，2026-12-22）
        await self.session.execute(
            pg_insert(EmployeeTag)
            .values(employee_number=emp_no, tag_name=tag_name, created_by=creator)
            .on_conflict_do_nothing(
                index_elements=["employee_number", "tag_name", "created_by"],
                index_where=text("is_deleted = false"),
            ),
        )

    async def remove_employee_tag(self, *, emp_no: str, tag_name: str, creator: str) -> int:
        """软删本人创建的该工号+标签活跃行（2026-12-22：按创建人隔离，
        不同创建人的标签互相不可删除）。返回实际删除的行数（调用方据此判 400）。"""
        result = await self.session.execute(
            text("UPDATE hr.employee_tags SET is_deleted = true WHERE employee_number = :en "
                 "AND tag_name = :tn AND created_by = :cb AND is_deleted = false"),
            {"en": emp_no, "tn": tag_name, "cb": creator},
        )
        return result.rowcount if isinstance(result, CursorResult) else 0

    async def count_foreign_active_rows(self, *, emp_no: str, tag_name: str, creator: str) -> int:
        """其他创建人在这人身上的同名标签活跃行数（判断「标签属于别人」的 400）。"""
        result = await self.session.execute(
            text("SELECT count(*) FROM hr.employee_tags WHERE employee_number = :en "
                 "AND tag_name = :tn AND created_by != :cb AND is_deleted = false"),
            {"en": emp_no, "tn": tag_name, "cb": creator},
        )
        return int(result.scalar() or 0)

    async def list_by_employee(self, employee_number: str) -> Sequence[Row[Any]]:
        """查询该员工的全部活跃标签（含创建人）。"""
        result = await self.session.execute(
            text("SELECT tag_name, created_by FROM hr.employee_tags WHERE employee_number = :en AND is_deleted = false"),
            {"en": employee_number},
        )
        return result.fetchall()

    async def commit(self) -> None:
        await self.session.commit()
