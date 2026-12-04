"""安全模块的数据读写。

只负责 safety schema 下的查询与持久化，不决定「是否允许」「应该怎样」等业务语义；
事务提交由调用方（service）负责。写操作后需要回读时统一用 select 重新查询。
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Sequence

from sqlalchemy import ColumnElement, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.hr.public_api import normalize_department
from app.modules.safety.models import (
    ArchiveChangeLog,
    DeptSafetyOfficer,
    ModuleSetting,
    TrainingArchive,
    TrainingContentItem,
    TrainingLevelProgress,
)
from app.modules.safety.service.identity import IdentityRow
from app.platform.identity.models import User
from app.shared.sql import escape_like

# ── 模块设置 ──


async def load_raw_settings(db: AsyncSession) -> dict[str, str]:
    """读取全部未删除的设置键值。"""
    stmt = select(ModuleSetting).where(ModuleSetting.is_deleted.is_(False))
    rows = (await db.execute(stmt)).scalars().all()
    return {row.key: row.value or "" for row in rows}


async def upsert_raw_settings(
    db: AsyncSession, values: dict[str, str], *, description: str | None = None
) -> None:
    """写入设置键值：存在即更新（含复活被软删的行），不存在则新增。不提交事务。"""
    if not values:
        return
    keys: Sequence[str] = list(values)
    stmt = select(ModuleSetting).where(ModuleSetting.key.in_(keys))
    existing = {row.key: row for row in (await db.execute(stmt)).scalars().all()}
    for key, value in values.items():
        row = existing.get(key)
        if row is not None:
            row.value = value
            row.is_deleted = False
            if description is not None:
                row.description = description
        else:
            db.add(ModuleSetting(key=key, value=value, description=description))
    await db.flush()


# ── 身份账号（identity.users，只读）──


async def load_identity_rows(db: AsyncSession) -> list[IdentityRow]:
    """取全部带飞书 user_id 的未删除身份账号（建档时解析身份用）。"""
    stmt = select(
        User.feishu_user_id, User.name, User.employee_no, User.department
    ).where(
        User.is_deleted.is_(False),
        User.feishu_user_id.isnot(None),
        User.feishu_user_id != "",
    )
    rows = (await db.execute(stmt)).all()
    return [
        IdentityRow(
            feishu_user_id=feishu_user_id or "",
            name=name or "",
            employee_number=employee_no,
            department=department,
        )
        for feishu_user_id, name, employee_no, department in rows
    ]


# ── 部门安全员配置 ──


async def load_dept_officer_map(db: AsyncSession) -> dict[str, DeptSafetyOfficer]:
    """取全部部门安全员配置，按归一后的部门名索引。"""
    stmt = select(DeptSafetyOfficer).where(DeptSafetyOfficer.is_deleted.is_(False))
    rows = (await db.execute(stmt)).scalars().all()
    return {row.department_name: row for row in rows}


async def get_dept_officer(
    db: AsyncSession, department_name: str
) -> DeptSafetyOfficer | None:
    """按归一后的部门名取一条配置（含软删行，便于复活）。"""
    stmt = select(DeptSafetyOfficer).where(
        DeptSafetyOfficer.department_name == normalize_department(department_name)
    )
    return (await db.execute(stmt)).scalar_one_or_none()


# ── 培训内容清单 ──


async def load_all_content_items(db: AsyncSession) -> list[TrainingContentItem]:
    """取全部未删除的清单条目。"""
    stmt = (
        select(TrainingContentItem)
        .where(TrainingContentItem.is_deleted.is_(False))
        .order_by(
            TrainingContentItem.level_code,
            TrainingContentItem.version,
            TrainingContentItem.item_no,
        )
    )
    return list((await db.execute(stmt)).scalars().all())


# ── 档案与级次进度 ──


async def existing_employee_numbers(
    db: AsyncSession, employee_numbers: Iterable[str]
) -> set[str]:
    """这些工号里已经有未删除档案的。"""
    numbers = list(employee_numbers)
    if not numbers:
        return set()
    stmt = select(TrainingArchive.employee_number).where(
        TrainingArchive.employee_number.in_(numbers),
        TrainingArchive.is_deleted.is_(False),
    )
    return set((await db.execute(stmt)).scalars().all())


async def list_level_progress(
    db: AsyncSession, archive_id: uuid.UUID
) -> list[TrainingLevelProgress]:
    """取某档案的三行级次进度。"""
    stmt = (
        select(TrainingLevelProgress)
        .where(
            TrainingLevelProgress.archive_id == archive_id,
            TrainingLevelProgress.is_deleted.is_(False),
        )
        .order_by(TrainingLevelProgress.created_at, TrainingLevelProgress.level_code)
    )
    return list((await db.execute(stmt)).scalars().all())


async def load_level_progress_map(
    db: AsyncSession, archive_ids: Sequence[uuid.UUID]
) -> dict[uuid.UUID, list[TrainingLevelProgress]]:
    """一次取多份档案的级次进度：archive_id → 各自的三行。"""
    if not archive_ids:
        return {}
    stmt = (
        select(TrainingLevelProgress)
        .where(
            TrainingLevelProgress.archive_id.in_(archive_ids),
            TrainingLevelProgress.is_deleted.is_(False),
        )
        .order_by(TrainingLevelProgress.created_at, TrainingLevelProgress.level_code)
    )
    result: dict[uuid.UUID, list[TrainingLevelProgress]] = {}
    for row in (await db.execute(stmt)).scalars():
        result.setdefault(row.archive_id, []).append(row)
    return result


async def list_transit_pending(
    db: AsyncSession,
    *,
    limit: int,
    archive_ids: Sequence[uuid.UUID] | None = None,
) -> list[TrainingArchive]:
    """还没同步到中转表的档案（本轮新建的＋以前失败的），先建先同步。"""
    if archive_ids is not None and not archive_ids:
        return []
    conditions: list[ColumnElement[bool]] = [
        TrainingArchive.is_deleted.is_(False),
        TrainingArchive.transit_synced_at.is_(None),
    ]
    if archive_ids is not None:
        conditions.append(TrainingArchive.id.in_(archive_ids))
    stmt = (
        select(TrainingArchive)
        .where(*conditions)
        .order_by(TrainingArchive.created_at, TrainingArchive.archive_no)
        .limit(limit)
    )
    return list((await db.execute(stmt)).scalars().all())


async def get_archives_by_ids(
    db: AsyncSession, archive_ids: Sequence[uuid.UUID]
) -> list[TrainingArchive]:
    """按 id 批量取档案（UPDATE 前的重新查询用）。"""
    if not archive_ids:
        return []
    stmt = select(TrainingArchive).where(
        TrainingArchive.id.in_(archive_ids), TrainingArchive.is_deleted.is_(False)
    )
    return list((await db.execute(stmt)).scalars().all())


async def list_archives(
    db: AsyncSession,
    *,
    status: str | None = None,
    department: str | None = None,
    level: str | None = None,
    keyword: str | None = None,
    offset: int = 0,
    limit: int = 20,
) -> tuple[list[TrainingArchive], int]:
    """分页查档案：按总状态、部门、当前级次、关键字（编号/工号/姓名）筛选。"""
    conditions: list[ColumnElement[bool]] = [TrainingArchive.is_deleted.is_(False)]
    if status:
        conditions.append(TrainingArchive.overall_status == status)
    if department:
        conditions.append(
            TrainingArchive.department == normalize_department(department)
        )
    if level:
        conditions.append(TrainingArchive.current_level == level)
    text = (keyword or "").strip()
    if text:
        # 用户输入的 % / _ 是字面量；不转义时 keyword="%" 会命中全表
        pattern = f"%{escape_like(text)}%"
        conditions.append(
            or_(
                TrainingArchive.archive_no.ilike(pattern, escape="\\"),
                TrainingArchive.employee_number.ilike(pattern, escape="\\"),
                TrainingArchive.name.ilike(pattern, escape="\\"),
            )
        )
    total = (
        await db.execute(
            select(func.count()).select_from(TrainingArchive).where(*conditions)
        )
    ).scalar_one()
    stmt = (
        select(TrainingArchive)
        .where(*conditions)
        .order_by(TrainingArchive.hire_date.desc(), TrainingArchive.archive_no)
        .offset(offset)
        .limit(limit)
    )
    rows = (await db.execute(stmt)).scalars().all()
    return list(rows), int(total)


async def get_archive(db: AsyncSession, archive_id: uuid.UUID) -> TrainingArchive | None:
    stmt = select(TrainingArchive).where(
        TrainingArchive.id == archive_id, TrainingArchive.is_deleted.is_(False)
    )
    return (await db.execute(stmt)).scalar_one_or_none()


async def list_change_logs(
    db: AsyncSession, archive_id: uuid.UUID
) -> list[ArchiveChangeLog]:
    """取某档案的变更记录（时间正序）。"""
    stmt = (
        select(ArchiveChangeLog)
        .where(
            ArchiveChangeLog.archive_id == archive_id,
            ArchiveChangeLog.is_deleted.is_(False),
        )
        .order_by(ArchiveChangeLog.changed_at, ArchiveChangeLog.created_at)
    )
    return list((await db.execute(stmt)).scalars().all())
