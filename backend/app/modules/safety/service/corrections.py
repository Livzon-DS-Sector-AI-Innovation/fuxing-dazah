"""档案更正：入档即固定的唯一出口。

不开放补录；确需更正时由安环科在后台操作，必须填原因，系统保留原值、新值、
操作人、时间和原因。可更正的字段是白名单：三位培训师与部门经理的姓名、
员工的飞书 user_id；从 HR 带来的关键信息（姓名、部门、岗位等）不在这里改。
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.hr import public_api as hr
from app.modules.hr.public_api import HrEmployeeBrief, normalize_name
from app.modules.safety import repository
from app.modules.safety.constants import Issue, make_issue
from app.modules.safety.schemas import ArchiveCorrectionIn, ArchiveDetailOut
from app.modules.safety.service import archive_query
from app.modules.safety.service.change_log import (
    ENTITY_ARCHIVE,
    Operator,
    record_change,
)
from app.modules.safety.service.identity import IdentityResolver
from app.modules.safety.service.trainers import (
    index_employees_by_name,
    resolve_named_person,
)

EMPLOYEE_ID_FIELD = "feishu_user_id"


@dataclass(frozen=True, slots=True)
class _NameFieldSpec:
    """一个「姓名」字段对应的账号字段与异常标记。"""

    id_field: str
    #: 姓名为空时记的异常；None 表示允许为空（如班组级负责人在确认前就是空的）
    missing_issue: Issue | None
    unresolved_issue: Issue


#: 允许更正的姓名字段
NAME_FIELDS: dict[str, _NameFieldSpec] = {
    "company_trainer_name": _NameFieldSpec(
        "company_trainer_feishu_user_id",
        Issue.COMPANY_TRAINER_UNSET,
        Issue.COMPANY_TRAINER_FEISHU_UNRESOLVED,
    ),
    "department_trainer_name": _NameFieldSpec(
        "department_trainer_feishu_user_id",
        Issue.DEPT_OFFICER_MISSING,
        Issue.DEPT_OFFICER_FEISHU_UNRESOLVED,
    ),
    "team_trainer_name": _NameFieldSpec(
        "team_trainer_feishu_user_id", None, Issue.TEAM_TRAINER_FEISHU_UNRESOLVED
    ),
    "department_manager_name": _NameFieldSpec(
        "department_manager_feishu_user_id",
        Issue.DEPT_MANAGER_MISSING,
        Issue.DEPT_MANAGER_FEISHU_UNRESOLVED,
    ),
}


def _refresh_issue(
    issues: list[dict[str, Any]],
    codes: Iterable[Issue | None],
    present: Issue | None,
    field: str,
) -> list[dict[str, Any]]:
    """把某一组异常标记换成当前应有的那一条（没有就移除）。"""
    code_values = {code.value for code in codes if code is not None}
    kept = [issue for issue in issues if issue.get("code") not in code_values]
    if present is not None:
        kept.append(make_issue(present, field))
    return kept


class _AccountLookup:
    """按姓名找飞书账号；首次用到时才读 HR 在岗员工与身份账号。"""

    def __init__(self, db: AsyncSession) -> None:
        self._db = db
        self._resolver = IdentityResolver([])
        self._by_name: dict[str, list[HrEmployeeBrief]] = {}
        self._loaded = False

    async def resolve(
        self, name: str | None, *, fallback_department: str | None
    ) -> str | None:
        if not name:
            return None
        if not self._loaded:
            employees = await hr.list_employees(self._db, statuses=hr.ACTIVE_STATUSES)
            self._resolver = IdentityResolver(await repository.load_identity_rows(self._db))
            self._by_name = index_employees_by_name(employees)
            self._loaded = True
        return resolve_named_person(
            self._resolver, self._by_name, name=name, fallback_department=fallback_department
        )


async def correct_archive(
    db: AsyncSession,
    archive_id: uuid.UUID,
    payload: ArchiveCorrectionIn,
    *,
    operator: Operator,
) -> ArchiveDetailOut | None:
    """按白名单更正档案字段并逐字段留痕；档案不存在返回 None。"""
    archive = await repository.get_archive(db, archive_id)
    if archive is None:
        return None
    provided = payload.fields.model_fields_set
    changes: list[tuple[str, object, object]] = []
    issues: list[dict[str, Any]] = [dict(issue) for issue in archive.issues or []]

    lookup = _AccountLookup(db)

    for field in provided:
        new_value = normalize_name(getattr(payload.fields, field)) or None
        old_value = getattr(archive, field)
        if new_value != old_value:
            setattr(archive, field, new_value)
            changes.append((field, old_value, new_value))

        spec = NAME_FIELDS.get(field)
        if spec is not None:
            old_id = getattr(archive, spec.id_field)
            # 姓名变了，或账号还空着，才重新解析；姓名没变且账号已有则不动
            if new_value != old_value or old_id is None:
                new_id = await lookup.resolve(new_value, fallback_department=archive.department)
                if new_id != old_id:
                    setattr(archive, spec.id_field, new_id)
                    changes.append((spec.id_field, old_id, new_id))
            if new_value is None:
                present = spec.missing_issue
            else:
                present = (
                    spec.unresolved_issue
                    if getattr(archive, spec.id_field) is None
                    else None
                )
            issues = _refresh_issue(
                issues,
                (spec.missing_issue, spec.unresolved_issue),
                present,
                field,
            )
        elif field == EMPLOYEE_ID_FIELD:
            issues = _refresh_issue(
                issues,
                (Issue.EMPLOYEE_FEISHU_UNRESOLVED,),
                None if new_value else Issue.EMPLOYEE_FEISHU_UNRESOLVED,
                field,
            )

    old_issues = archive.issues or []
    if not changes and issues == old_issues:
        return await archive_query.get_archive_detail(db, archive_id)

    if issues != old_issues:
        archive.issues = issues or None
        changes.append(("issues", old_issues, issues or None))
    await db.flush()

    for name, before, after in changes:
        await record_change(
            db,
            archive_id=archive_id,
            entity=ENTITY_ARCHIVE,
            entity_id=str(archive_id),
            field_name=name,
            old_value=before,
            new_value=after,
            operator=operator,
            reason=payload.reason,
        )
    return await archive_query.get_archive_detail(db, archive_id)

