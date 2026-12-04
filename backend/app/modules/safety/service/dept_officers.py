"""部门安全员配置的读取与维护。

部门级培训师按「部门 → 分管安全员」取；这里维护这张配置表，
每个有变化的字段经 record_change 留一条变更记录。
"""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.hr.public_api import normalize_department, normalize_name
from app.modules.safety import repository
from app.modules.safety.models import DeptSafetyOfficer
from app.modules.safety.schemas import DeptOfficerIn, DeptOfficerOut
from app.modules.safety.service.change_log import (
    CONFIG_MAINTENANCE_REASON,
    ENTITY_DEPT_OFFICER,
    Operator,
    record_change,
)

_NAME_FIELDS: tuple[str, ...] = (
    "leader_name",
    "supervising_leader_name",
    "safety_officer_name",
)


async def list_dept_officers(
    db: AsyncSession, *, keyword: str | None = None
) -> list[DeptOfficerOut]:
    """列全部部门配置，可按部门名或任一姓名做关键字筛选（按部门名排序）。"""
    rows = list((await repository.load_dept_officer_map(db)).values())
    text = normalize_department(keyword)
    if text:
        rows = [
            row
            for row in rows
            if text in row.department_name
            or any(text in (getattr(row, field) or "") for field in _NAME_FIELDS)
        ]
    rows.sort(key=lambda row: row.department_name)
    return [DeptOfficerOut.model_validate(row) for row in rows]


async def upsert_dept_officer(
    db: AsyncSession, payload: DeptOfficerIn, *, operator: Operator
) -> DeptOfficerOut:
    """新增或覆盖一个部门的配置；只对有变化的字段留痕。"""
    department = normalize_department(payload.department_name)
    provided = payload.model_fields_set

    row = await repository.get_dept_officer(db, department)
    if row is None:
        row = DeptSafetyOfficer(department_name=department)
        db.add(row)
        await db.flush()

    changes: list[tuple[str, str | None, str | None]] = []
    for field in _NAME_FIELDS:
        if field not in provided:
            continue
        new_value = normalize_name(getattr(payload, field)) or None
        old_value = getattr(row, field)
        if new_value != old_value:
            setattr(row, field, new_value)
            changes.append((field, old_value, new_value))
    if row.is_deleted:
        # 重新启用一条被软删除的配置也是修改，同样留痕
        row.is_deleted = False
        revived = True
    else:
        revived = False
    await db.flush()

    for field, old_value, new_value in changes:
        await record_change(
            db,
            archive_id=None,
            entity=ENTITY_DEPT_OFFICER,
            entity_id=department,
            field_name=field,
            old_value=old_value,
            new_value=new_value,
            operator=operator,
            reason=CONFIG_MAINTENANCE_REASON,
        )

    if revived:
        await record_change(
            db,
            archive_id=None,
            entity=ENTITY_DEPT_OFFICER,
            entity_id=department,
            field_name="is_deleted",
            old_value=True,
            new_value=False,
            operator=operator,
            reason=CONFIG_MAINTENANCE_REASON,
        )

    # UPDATE 后重新查询
    fresh = await repository.get_dept_officer(db, department)
    return DeptOfficerOut.model_validate(fresh if fresh is not None else row)
