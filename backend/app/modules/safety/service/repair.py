"""补正回填：调度器每轮对灰度部门里带可补正异常的档案，把配置与账号重新解析一遍。

只读平台这一侧的配置与账号，不动飞书：员工账号、公司级培训师、部门级培训师、班组级
培训负责人。配置或账号后来补齐了，档案自动回填，排队的卡接着发给对的人。

回填产生的修改一律留痕（操作人「系统」，原因「配置或账号补全后自动回填」）。
任务卡已经发出去的级次不换人。
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Iterable, Sequence
from dataclasses import asdict, dataclass
from typing import Any

from app.core.time import now
from app.modules.hr.public_api import normalize_name
from app.modules.safety import repository
from app.modules.safety.constants import (
    LEVEL_PENDING_START,
    Issue,
    Level,
)
from app.modules.safety.models import (
    DeptSafetyOfficer,
    TrainingArchive,
    TrainingLevelProgress,
)
from app.modules.safety.service.change_log import (
    AUTO_REPAIR_REASON,
    ENTITY_ARCHIVE,
    Operator,
    record_change,
)
from app.modules.safety.service.config import SafetySettings, load_settings
from app.modules.safety.service.person_resolution import AccountLookup, refresh_issue
from app.modules.safety.service.progress import (
    MANAGED_OVERALL_STATUSES,
    level_row,
    touch_transit,
)
from app.modules.safety.service.transit_sync import SessionFactory

logger = logging.getLogger(__name__)

#: 一轮最多回填多少份档案
MAX_REPAIRS_PER_ROUND = 200
NO_GRAY_REASON = "未配置灰度部门名单"

#: 可补正的异常标记：带着其中任何一个的档案才会被重新解析
REPAIRABLE_ISSUES: frozenset[Issue] = frozenset(
    {
        Issue.EMPLOYEE_FEISHU_UNRESOLVED,
        Issue.COMPANY_TRAINER_UNSET,
        Issue.COMPANY_TRAINER_FEISHU_UNRESOLVED,
        Issue.DEPT_OFFICER_MISSING,
        Issue.DEPT_OFFICER_DELEGATED,
        Issue.DEPT_OFFICER_FEISHU_UNRESOLVED,
        Issue.TEAM_TRAINER_FEISHU_UNRESOLVED,
        Issue.DEPT_MANAGER_MISSING,
        Issue.DEPT_MANAGER_FEISHU_UNRESOLVED,
    }
)

#: 这些字段补上之后，档案里「无法触达」的卡可以马上再试
ACCOUNT_FIELDS = frozenset(
    {
        "feishu_user_id",
        "company_trainer_name",
        "company_trainer_feishu_user_id",
        "department_trainer_name",
        "department_trainer_feishu_user_id",
        "team_trainer_name",
        "team_trainer_feishu_user_id",
        "department_manager_name",
        "department_manager_feishu_user_id",
    }
)


@dataclass(slots=True)
class RepairStats:
    """一轮补正回填的统计。"""

    repaired: int = 0  # 这一轮真的回填了字段的档案数
    skipped_reason: str = ""

    def as_dict(self) -> dict[str, object]:
        return asdict(self)


def _same_issues(left: list[dict[str, Any]], right: list[dict[str, Any]]) -> bool:
    """两组异常标记是不是同一组（不看先后顺序）。"""

    def keys(items: list[dict[str, Any]]) -> list[tuple[str | None, ...]]:
        return sorted(
            (item.get("code"), item.get("message"), item.get("field")) for item in items
        )

    return keys(left) == keys(right)


class _Repair:
    """给一份档案做回填：攒下改了什么，最后由调用方统一留痕。"""

    def __init__(self, archive: TrainingArchive) -> None:
        self.archive = archive
        self.issues: list[dict[str, Any]] = [
            dict(issue) for issue in archive.issues or []
        ]
        self.changes: list[tuple[str, object, object]] = []

    def has(self, code: Issue) -> bool:
        return any(issue.get("code") == code.value for issue in self.issues)

    def set(self, field: str, value: object) -> None:
        old = getattr(self.archive, field)
        if value != old:
            setattr(self.archive, field, value)
            self.changes.append((field, old, value))

    def flag(
        self, codes: Iterable[Issue | None], present: Issue | None, field: str
    ) -> None:
        self.issues = refresh_issue(self.issues, codes, present, field)


async def _repair_person(
    repair: _Repair,
    lookup: AccountLookup,
    *,
    name_field: str,
    id_field: str,
    fallback_name: str | None,
    missing_issue: Issue | None,
    unresolved_issue: Issue,
) -> None:
    """一位培训师／负责人：姓名空着就用配置里的补上；有姓名没账号就再解析一次。"""
    archive = repair.archive
    name = getattr(archive, name_field) or fallback_name
    if name:
        repair.set(name_field, name)
        if getattr(archive, id_field) is None:
            repair.set(
                id_field,
                await lookup.by_name(name, fallback_department=archive.department),
            )
    if not name:
        present = missing_issue
    elif getattr(archive, id_field) is None:
        present = unresolved_issue
    else:
        present = None
    repair.flag((missing_issue, unresolved_issue), present, name_field)


async def _repair_dept_trainer(
    repair: _Repair,
    lookup: AccountLookup,
    officers: dict[str, DeptSafetyOfficer],
    settings: SafetySettings,
    levels: Sequence[TrainingLevelProgress],
) -> None:
    """部门级培训师：这一级还没开始（任务卡没发）时，部门配置里有了安全员就换成配置的人；
    配置仍然没有就按默认分管安全员代行。已经发出去的不换人，只补账号。"""
    archive = repair.archive
    officer = officers.get(archive.department)
    configured = (
        (normalize_name(officer.safety_officer_name) or None) if officer else None
    )
    current = archive.department_trainer_name
    name = current
    row = level_row(levels, Level.DEPARTMENT.value)
    if row is not None and row.level_status == LEVEL_PENDING_START:
        if configured:
            name = configured
        elif not current:
            name = settings.default_dept_officer_name or None

    account = archive.department_trainer_feishu_user_id
    if name and (account is None or name != current):
        # 换了人就按新人重新解析：旧人的账号不能沿用
        account = await lookup.by_name(name, fallback_department=archive.department)
    repair.set("department_trainer_name", name)
    repair.set("department_trainer_feishu_user_id", account)

    delegated = (
        not configured and bool(name) and name == settings.default_dept_officer_name
    )
    repair.flag(
        (Issue.DEPT_OFFICER_MISSING,),
        Issue.DEPT_OFFICER_MISSING if not name else None,
        "department_trainer_name",
    )
    repair.flag(
        (Issue.DEPT_OFFICER_DELEGATED,),
        Issue.DEPT_OFFICER_DELEGATED if delegated else None,
        "department_trainer_name",
    )
    repair.flag(
        (Issue.DEPT_OFFICER_FEISHU_UNRESOLVED,),
        Issue.DEPT_OFFICER_FEISHU_UNRESOLVED if name and not account else None,
        "department_trainer_name",
    )


async def _repair_one(
    session_factory: SessionFactory,
    lookup: AccountLookup,
    officers: dict[str, DeptSafetyOfficer],
    settings: SafetySettings,
    archive_id: uuid.UUID,
) -> bool:
    """回填一份档案；返回有没有改动（没改动就不留痕、不提交）。"""
    async with session_factory() as db:
        archive = await repository.get_archive(db, archive_id)
        if archive is None:
            return False
        repair = _Repair(archive)
        levels = await repository.list_level_progress(db, archive.id)

        if repair.has(Issue.EMPLOYEE_FEISHU_UNRESOLVED):
            employee = await lookup.find_employee(
                employee_number=archive.employee_number,
                name=archive.name,
                department=archive.department,
            )
            account = lookup.account_of(employee) if employee is not None else None
            if account:  # 只补空着的，不拿解析不到的结果冲掉已有的账号
                repair.set("feishu_user_id", account)
            repair.flag(
                (Issue.EMPLOYEE_FEISHU_UNRESOLVED,),
                Issue.EMPLOYEE_FEISHU_UNRESOLVED
                if not archive.feishu_user_id
                else None,
                "feishu_user_id",
            )
        if repair.has(Issue.COMPANY_TRAINER_UNSET) or repair.has(
            Issue.COMPANY_TRAINER_FEISHU_UNRESOLVED
        ):
            await _repair_person(
                repair,
                lookup,
                name_field="company_trainer_name",
                id_field="company_trainer_feishu_user_id",
                fallback_name=settings.company_trainer_name or None,
                missing_issue=Issue.COMPANY_TRAINER_UNSET,
                unresolved_issue=Issue.COMPANY_TRAINER_FEISHU_UNRESOLVED,
            )
        if any(
            repair.has(code)
            for code in (
                Issue.DEPT_OFFICER_MISSING,
                Issue.DEPT_OFFICER_DELEGATED,
                Issue.DEPT_OFFICER_FEISHU_UNRESOLVED,
            )
        ):
            await _repair_dept_trainer(repair, lookup, officers, settings, levels)
        if repair.has(Issue.TEAM_TRAINER_FEISHU_UNRESOLVED):
            await _repair_person(
                repair,
                lookup,
                name_field="team_trainer_name",
                id_field="team_trainer_feishu_user_id",
                fallback_name=None,
                missing_issue=None,
                unresolved_issue=Issue.TEAM_TRAINER_FEISHU_UNRESOLVED,
            )
        if repair.has(Issue.DEPT_MANAGER_MISSING) or repair.has(
            Issue.DEPT_MANAGER_FEISHU_UNRESOLVED
        ):
            # 部门经理：姓名来自 HR 部门负责人（缺失要线下补台账）；账号按姓名全公司解析
            await _repair_person(
                repair,
                lookup,
                name_field="department_manager_name",
                id_field="department_manager_feishu_user_id",
                fallback_name=None,
                missing_issue=Issue.DEPT_MANAGER_MISSING,
                unresolved_issue=Issue.DEPT_MANAGER_FEISHU_UNRESOLVED,
            )

        old_issues = archive.issues or []
        issues_changed = not _same_issues(repair.issues, old_issues)
        if not repair.changes and not issues_changed:
            return False

        moment = now()
        if issues_changed:
            archive.issues = repair.issues or None
            repair.changes.append(("issues", old_issues, repair.issues or None))
        await db.flush()
        for name, before, after in repair.changes:
            await record_change(
                db,
                archive_id=archive.id,
                entity=ENTITY_ARCHIVE,
                entity_id=str(archive.id),
                field_name=name,
                old_value=before,
                new_value=after,
                operator=Operator.system(),
                reason=AUTO_REPAIR_REASON,
            )
        if any(name in ACCOUNT_FIELDS for name, _before, _after in repair.changes):
            # 账号或培训师补上了：等着的卡不用再等 15 分钟的复查间隔
            await repository.retry_unreachable_cards(db, archive.id, at=moment)
        if any(name.endswith("_name") for name, _before, _after in repair.changes):
            touch_transit(
                archive, moment
            )  # 培训师姓名变了，中转表的「培训师」「待办提示」要跟上
        await db.commit()
        return True


async def repair_pending(
    session_factory: SessionFactory, *, limit: int = MAX_REPAIRS_PER_ROUND
) -> RepairStats:
    """给灰度部门里带可补正异常的档案重新解析配置与账号；每份各开各的会话、各自提交。"""
    async with session_factory() as db:
        settings = await load_settings(db)
        if not settings.gray_departments:
            return RepairStats(skipped_reason=NO_GRAY_REASON)
        candidates = await repository.list_archives_with_issues(
            db,
            departments=settings.gray_departments,
            codes=[code.value for code in REPAIRABLE_ISSUES],
            statuses=MANAGED_OVERALL_STATUSES,
            limit=limit,
        )
        if not candidates:
            return RepairStats()
        lookup = AccountLookup(db)
        await lookup.preload()
        officers = await repository.load_dept_officer_map(db)

    stats = RepairStats()
    for snapshot in candidates:
        try:
            if await _repair_one(
                session_factory, lookup, officers, settings, snapshot.id
            ):
                stats.repaired += 1
        except Exception:  # noqa: BLE001 — 一份回填出错不能拖垮本轮
            logger.exception("safety 补正回填出错：%s", snapshot.archive_no)
    return stats
