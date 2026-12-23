"""离职管理数据访问：离职台账行、员工档案兜底、保存视图、导出留痕的读写。

约定：只做查询与字段写入，业务校验在 receipt / ledger 里；软删除一律显式过滤。
"""

from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.hr.models import DepartureRecord, Employee
from app.modules.hr.offboarding.models import DepartureSavedView, HrExportLog

# ─── 离职台账行 / 员工档案 ───

async def get_departure_record(db: AsyncSession, record_id: UUID) -> DepartureRecord | None:
    return (await db.execute(
        select(DepartureRecord).where(
            DepartureRecord.id == record_id,
            DepartureRecord.is_deleted.is_(False),
        )
    )).scalars().first()


async def lock_departure_record(db: AsyncSession, record_id: UUID) -> DepartureRecord | None:
    """按主键锁行（FOR UPDATE）：同一行的并发发起签署在这里排队，后到的会看到先到的记录。"""
    return (await db.execute(
        select(DepartureRecord)
        .where(DepartureRecord.id == record_id, DepartureRecord.is_deleted.is_(False))
        .with_for_update()
    )).scalars().first()


async def find_employee_by_number(db: AsyncSession, employee_number: str | None) -> Employee | None:
    """按工号找员工档案：未软删的优先，否则取被同步软删的那条。

    人办完离职后飞书会把他从员工表挪到离职表，档案随之被同步软删——补开证明要的
    入职日期、给他发卡片的飞书账号都还在那一行上，所以软删的也算。
    """
    if not employee_number:
        return None
    return (await db.execute(
        select(Employee)
        .where(Employee.employee_number == employee_number)
        .order_by(Employee.is_deleted.asc(), Employee.created_at.desc())
        .limit(1)
    )).scalars().first()


# ─── 保存视图 / 导出留痕 ───

async def list_saved_views(
    db: AsyncSession, owner_user_id: UUID,
) -> list[DepartureSavedView]:
    return list((await db.execute(
        select(DepartureSavedView).where(
            DepartureSavedView.owner_user_id == owner_user_id,
            DepartureSavedView.is_deleted.is_(False),
        ).order_by(DepartureSavedView.created_at.asc())
    )).scalars().all())


async def get_saved_view(db: AsyncSession, view_id: UUID) -> DepartureSavedView | None:
    return (await db.execute(
        select(DepartureSavedView).where(
            DepartureSavedView.id == view_id,
            DepartureSavedView.is_deleted.is_(False),
        )
    )).scalars().first()


async def clear_default_saved_views(db: AsyncSession, owner_user_id: UUID) -> None:
    """同一人只保留一个默认视图：新设默认前把其余的 is_default 翻回 false。"""
    for view in await list_saved_views(db, owner_user_id):
        if view.is_default:
            view.is_default = False
    await db.flush()


async def add_export_log(
    db: AsyncSession,
    *,
    module: str,
    operator_id: UUID | None,
    operator_name: str | None,
    filters: dict[str, Any] | None,
    columns: list[Any] | None,
    row_count: int,
) -> None:
    db.add(HrExportLog(
        module=module,
        operator_id=operator_id,
        operator_name=operator_name,
        filters=filters,
        columns=columns,
        row_count=row_count,
    ))
    await db.flush()


async def list_export_logs(
    db: AsyncSession, *, module: str = "departure", limit: int = 100,
) -> list[HrExportLog]:
    return list((await db.execute(
        select(HrExportLog).where(
            HrExportLog.module == module,
            HrExportLog.is_deleted.is_(False),
        ).order_by(HrExportLog.created_at.desc()).limit(limit)
    )).scalars().all())
