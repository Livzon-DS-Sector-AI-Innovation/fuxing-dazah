"""班组级培训负责人确认卡上的按钮：从候选里确认，或指定他人。

系统只给候选、人来定人：部门级培训师在这张卡上定了负责人，系统写入姓名、解析账号，
并给这位负责人排一张班组级任务卡。解析不到账号就标异常，任务卡照常排队。
"""

from __future__ import annotations

from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.time import now
from app.modules.hr.public_api import HrEmployeeBrief, normalize_name
from app.modules.safety.constants import (
    ACTION_ASSIGN_TEAM,
    ACTION_CONFIRM_TEAM,
    AUDIENCE_TEAM_TRAINER,
    CARD_TASK,
    Issue,
)
from app.modules.safety.feishu.cards import candidate_key
from app.modules.safety.feishu.ws_client import CardCallbackEvent
from app.modules.safety.service.action_registry import action
from app.modules.safety.service.action_support import Fallback, find_click, show_card
from app.modules.safety.service.card_builder import team_confirm_card_for
from app.modules.safety.service.card_events import EventOutcome
from app.modules.safety.service.change_log import (
    ENTITY_ARCHIVE,
    Operator,
    record_change,
)
from app.modules.safety.service.outbox import enqueue_card, task_key
from app.modules.safety.service.person_resolution import AccountLookup, refresh_issue
from app.modules.safety.service.progress import touch_transit
from app.modules.safety.service.transit_sync import SessionFactory

CONFIRM_REASON = "部门级培训师确认班组级培训负责人"
STALE_MESSAGE = "这一步已处理"
NO_LEVEL_MESSAGE = "找不到班组级的培训记录"
NO_CHOICE_MESSAGE = "请选择或填写班组级培训负责人"
NAME_NOT_FOUND_MESSAGE = "在岗员工里找不到这个姓名（或有多位同名者），请核对后重填"
CANDIDATE_GONE_MESSAGE = "这位候选人已不在岗，请改选或指定他人"

#: 负责人定下来之后就不再适用的异常标记
CANDIDATE_ISSUES = (
    Issue.TEAM_CANDIDATES_NOT_FOUND,
    Issue.TEAM_CANDIDATE_FALLBACK_MANAGER,
    Issue.DIRECT_MANAGER_AMBIGUOUS,
    Issue.TEAM_TRAINER_FEISHU_UNRESOLVED,
)


async def _pick_trainer(
    db: AsyncSession,
    event: CardCallbackEvent,
    candidates: list[dict[str, Any]],
    *,
    department: str,
) -> tuple[HrEmployeeBrief, str | None] | str:
    """读确认卡上的选择，在在岗员工里找到这个人并解析账号。

    下拉里选了就按候选找；只有一个候选时没填也算选他；填了姓名（或点的是「指定他人」）
    就按姓名找。找不到人时返回给操作人看的提示文字。
    """
    lookup = AccountLookup(db)
    by_key = {candidate_key(candidate): candidate for candidate in candidates}
    chosen = str(event.form_value.get("trainer") or "")
    typed = str(event.form_value.get("other_name") or "").strip()
    if event.action_name == ACTION_ASSIGN_TEAM or (typed and not chosen):
        if not typed:
            return NO_CHOICE_MESSAGE
        employee = await lookup.find_employee(
            name=normalize_name(typed), department=department
        )
        if employee is None:
            return NAME_NOT_FOUND_MESSAGE
    else:
        if not chosen and len(by_key) == 1:
            chosen = next(iter(by_key))
        candidate = by_key.get(chosen)
        if candidate is None:
            return NO_CHOICE_MESSAGE
        employee = await lookup.find_employee(
            employee_number=candidate.get("employee_number") or None,
            name=candidate.get("name"),
            department=department,
        )
        if employee is None:
            return CANDIDATE_GONE_MESSAGE
    return employee, lookup.account_of(employee)


@action(ACTION_CONFIRM_TEAM)
@action(ACTION_ASSIGN_TEAM)
async def confirm_team_trainer(
    sessions: SessionFactory, event: CardCallbackEvent
) -> EventOutcome:
    """定班组级培训负责人：写姓名、解析账号、留痕，并排一张班组级任务卡。"""
    moment = now()
    notice: str | None = None
    fallback: Fallback | None = None
    async with sessions() as db:
        found = await find_click(db, event)
        if isinstance(found, EventOutcome):
            return found
        row = found.row
        archive = found.archive
        if row is None:
            return EventOutcome.rejected(NO_LEVEL_MESSAGE)
        if archive.team_trainer_name:
            # 已经确认过（连点、或重发的旧卡）：不动
            outcome = EventOutcome.rejected(STALE_MESSAGE)
            notice = STALE_MESSAGE
        else:
            picked = await _pick_trainer(
                db, event, row.trainer_candidates or [], department=archive.department
            )
            if isinstance(picked, str):
                outcome = EventOutcome.rejected(picked)
                notice = picked
            else:
                employee, account = picked
                operator = Operator.from_feishu(
                    found.operator_name, found.operator_feishu_user_id
                )
                old_issues = archive.issues or []
                issues = refresh_issue(
                    old_issues,
                    CANDIDATE_ISSUES,
                    Issue.TEAM_TRAINER_FEISHU_UNRESOLVED if account is None else None,
                    "team_trainer_name",
                )
                old_name = archive.team_trainer_name
                old_account = archive.team_trainer_feishu_user_id
                archive.team_trainer_name = employee.name
                archive.team_trainer_feishu_user_id = account
                for field, old, new in (
                    ("team_trainer_name", old_name, employee.name),
                    ("team_trainer_feishu_user_id", old_account, account),
                ):
                    await record_change(
                        db,
                        archive_id=archive.id,
                        entity=ENTITY_ARCHIVE,
                        entity_id=str(archive.id),
                        field_name=field,
                        old_value=old,
                        new_value=new,
                        operator=operator,
                        reason=CONFIRM_REASON,
                    )
                if issues != old_issues:
                    archive.issues = issues or None
                    await record_change(
                        db,
                        archive_id=archive.id,
                        entity=ENTITY_ARCHIVE,
                        entity_id=str(archive.id),
                        field_name="issues",
                        old_value=old_issues,
                        new_value=issues or None,
                        operator=operator,
                        reason=CONFIRM_REASON,
                    )
                touch_transit(archive, moment)
                await enqueue_card(
                    db,
                    archive_id=archive.id,
                    card_type=CARD_TASK,
                    audience=AUDIENCE_TEAM_TRAINER,
                    dedupe_key=task_key(archive.id, row.level_code),
                    level_code=row.level_code,
                )
                outcome = EventOutcome.done(f"班组级培训负责人：{employee.name}")
                fallback = Fallback(
                    "班组级培训负责人已确认",
                    [
                        f"员工：{archive.name}（{archive.department}）",
                        f"班组级培训负责人：{employee.name}",
                    ],
                )
        await db.commit()
    await show_card(
        sessions,
        found,
        event,
        team_confirm_card_for(found.delivery, archive, row, notice=notice),
        fallback=fallback,
    )
    return outcome
