"""终审卡上的「确认归档」（M4，07 卡）：入档即固定。

硬条件：七个签字点全部取证通过（不满足拒绝并提示）。确认后：总状态「已归档」、
归档时间与操作人、逐字段留痕（操作人＝点按钮的人：安环科的姓名在点击事件里，
不走受众姓名映射——常量里没有它的映射，防 KeyError）；标中转表待更新；
结果卡发员工、三位培训师各一张无按钮通知；员工移出「签字人」角色（尽力而为）；
终审卡原地更新成「已归档」回执。在册异常不阻断归档，条数随留痕可见。

归档之后：更正接口、签字卡重发、重置签字点一律拒绝；一期没有撤销归档。
"""

from __future__ import annotations

import logging
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.time import now
from app.modules.safety import repository
from app.modules.safety.constants import (
    ACTION_CONFIRM_ARCHIVE,
    AUDIENCE_COMPANY_TRAINER,
    AUDIENCE_DEPT_TRAINER,
    AUDIENCE_EMPLOYEE,
    AUDIENCE_TEAM_TRAINER,
    CARD_CERT_RESULT,
    CARD_TRAINER_NOTICE,
    LEVEL_COMPLETED,
    LEVEL_NAMES,
    SIGN_CAPTURED,
    SIGN_LEVEL_WORK_CERT,
    SIGN_ROLE_EDUCATEE,
    SIGN_ROLE_EDUCATOR,
    SIGN_ROLE_MANAGER,
    STATUS_ARCHIVED,
    Level,
)
from app.modules.safety.feishu.cards import final_review_card
from app.modules.safety.feishu.ws_client import CardCallbackEvent
from app.modules.safety.models import SignRecord, TrainingArchive, TrainingLevelProgress
from app.modules.safety.service import base_access
from app.modules.safety.service.action_registry import action
from app.modules.safety.service.action_support import (
    Click,
    Fallback,
    find_click,
    show_card,
)
from app.modules.safety.service.card_events import EventOutcome
from app.modules.safety.service.change_log import (
    ENTITY_ARCHIVE,
    Operator,
    record_change,
)
from app.modules.safety.service.config import SafetySettings, load_settings
from app.modules.safety.service.outbox import enqueue_card
from app.modules.safety.service.progress import touch_transit
from app.modules.safety.service.transit_sync import SessionFactory

logger = logging.getLogger(__name__)

CONFIRM_ARCHIVED_MESSAGE = "已归档"
NOT_READY_MESSAGE = "应开的签字点还没有全部取证通过，不能归档"
ARCHIVE_REASON = "终审确认归档"

#: 七个签字点的展示顺序与名称（终审卡回执的「签字存证」一行）
_SIGN_POINT_ORDER: tuple[tuple[str, str], ...] = (
    (Level.COMPANY.value, "educatee"),
    (Level.COMPANY.value, "educator"),
    (Level.DEPARTMENT.value, "educatee"),
    (Level.DEPARTMENT.value, "educator"),
    (Level.TEAM.value, "educatee"),
    (Level.TEAM.value, "educator"),
    (SIGN_LEVEL_WORK_CERT, "manager"),
)
_POINT_LABELS: dict[tuple[str, str], str] = {
    ("company", "educatee"): "公司级受教育人",
    ("company", "educator"): "公司级教育人",
    ("department", "educatee"): "部门级受教育人",
    ("department", "educator"): "部门级教育人",
    ("team", "educatee"): "班组级受教育人",
    ("team", "educator"): "班组级教育人",
    (SIGN_LEVEL_WORK_CERT, "manager"): "上岗证",
}


def _sign_records_complete(
    records: list[SignRecord], levels: list[TrainingLevelProgress]
) -> bool:
    """应开的签字点全部取证通过。

    某一级开过签字记录（含已作废）→ 该级两个点都必须已取证；某一级没有任何
    签字记录且级次已完成 → M4 之前的存量（只开上岗证点、不补签六级），跳过；
    上岗证点必须有且已取证。
    """
    by_point = {(r.level_code, r.sign_role): r for r in records}
    work_cert = by_point.get((SIGN_LEVEL_WORK_CERT, SIGN_ROLE_MANAGER))
    if work_cert is None or work_cert.status != SIGN_CAPTURED:
        return False
    for level in Level:
        opened = any(r.level_code == level.value for r in records)
        row = next((r for r in levels if r.level_code == level.value), None)
        if not opened:
            if row is None or row.level_status != LEVEL_COMPLETED:
                return False
            continue
        for role in (SIGN_ROLE_EDUCATEE, SIGN_ROLE_EDUCATOR):
            record = by_point.get((level.value, role))
            if record is None or record.status != SIGN_CAPTURED:
                return False
    return True


def _signs_line_of(records: list[SignRecord]) -> str:
    by_point = {(r.level_code, r.sign_role): r for r in records}
    return "、".join(
        f"{_POINT_LABELS[point]}{by_point[point].status}"
        for point in _SIGN_POINT_ORDER
        if by_point.get(point) is not None
    )


def _trainer_levels_line(archive: TrainingArchive) -> str:
    """归档通知里培训师负责的级次（按档案上的姓名）。"""
    fields = {
        Level.COMPANY: "company_trainer_name",
        Level.DEPARTMENT: "department_trainer_name",
        Level.TEAM: "team_trainer_name",
    }
    return "、".join(
        f"{LEVEL_NAMES[level]}（培训师 {getattr(archive, field)}）"
        for level, field in fields.items()
        if getattr(archive, field)
    )


async def _notify_after_archive(
    db: AsyncSession, found: Click, settings: SafetySettings, approved_date_text: str
) -> None:
    """归档后的卡：员工结果卡（带「查看我的档案」）＋三位培训师各一张无按钮通知。"""
    archive = found.archive
    payload: dict[str, object] = {
        "approved_date": approved_date_text,
        "recipient": archive.feishu_user_id or "",
    }
    if archive.feishu_user_id:
        await enqueue_card(
            db,
            archive_id=archive.id,
            card_type=CARD_CERT_RESULT,
            audience=AUDIENCE_EMPLOYEE,
            dedupe_key=f"cert_result:{archive.id}",
            payload=payload,
        )
    for audience in (AUDIENCE_COMPANY_TRAINER, AUDIENCE_DEPT_TRAINER, AUDIENCE_TEAM_TRAINER):
        await enqueue_card(
            db,
            archive_id=archive.id,
            card_type=CARD_TRAINER_NOTICE,
            audience=audience,
            dedupe_key=f"trainer_notice:{archive.id}:{audience}",
            payload={"levels_line": _trainer_levels_line(archive)},
        )


async def _drop_employee_from_signers(
    client: Any, settings: SafetySettings, account: str | None
) -> None:
    """员工移出「签字人」角色；没有凭证或失败都只记日志（尽力而为）。"""
    if not account:
        return
    await base_access.drop_signer_membership(client, settings, account)


@action(ACTION_CONFIRM_ARCHIVE)
async def confirm_archive(
    sessions: SessionFactory, event: CardCallbackEvent
) -> EventOutcome:
    """终审卡「确认归档」：硬条件＋入档即固定＋归档后的卡＋移出签字人。"""
    moment = now()
    client = None
    async with sessions() as db:
        found = await find_click(db, event)
        if isinstance(found, EventOutcome):
            return found
        archive = found.archive
        if archive.overall_status == STATUS_ARCHIVED:
            return EventOutcome.done(CONFIRM_ARCHIVED_MESSAGE)
        records = await repository.list_sign_records(db, archive.id)
        levels = await repository.list_level_progress(db, archive.id)
        if not _sign_records_complete(records, levels):
            return EventOutcome.rejected(NOT_READY_MESSAGE)
        settings = await load_settings(db)

        try:
            from app.modules.safety.feishu.bitable_client import open_bitable

            client = open_bitable()
        except Exception as exc:  # noqa: BLE001 — 未配凭证（测试）时跳过移出
            logger.info("safety 归档后移出「签字人」跳过（没有可用客户端）：%s", exc)

        # 安环科不在受众姓名映射里（防 KeyError 是 M3 的坑）：操作人姓名查身份库
        operator_name = found.operator_name
        if operator_name == found.operator_feishu_user_id:
            identity_rows = await repository.load_identity_rows(db)
            operator_name = next(
                (
                    row.name
                    for row in identity_rows
                    if row.feishu_user_id == found.operator_feishu_user_id
                ),
                found.operator_feishu_user_id,
            )
        operator = Operator.from_feishu(operator_name, found.operator_feishu_user_id)
        old_status = archive.overall_status
        archive.overall_status = STATUS_ARCHIVED
        archive.archived_at = moment
        archive.archived_by_name = operator_name
        archive.archived_by_user_id = found.operator_feishu_user_id
        await record_change(
            db,
            archive_id=archive.id,
            entity=ENTITY_ARCHIVE,
            entity_id=str(archive.id),
            field_name="overall_status",
            old_value=old_status,
            new_value=STATUS_ARCHIVED,
            operator=operator,
            reason=ARCHIVE_REASON
            + (f"（在册异常 {len(archive.issues or [])} 项一并留痕）" if archive.issues else ""),
        )
        await record_change(
            db,
            archive_id=archive.id,
            entity=ENTITY_ARCHIVE,
            entity_id=str(archive.id),
            field_name="archived_at",
            old_value=None,
            new_value=moment.isoformat(),
            operator=operator,
            reason=ARCHIVE_REASON,
        )
        await record_change(
            db,
            archive_id=archive.id,
            entity=ENTITY_ARCHIVE,
            entity_id=str(archive.id),
            field_name="archived_by_name",
            old_value=None,
            new_value=operator_name,
            operator=operator,
            reason=ARCHIVE_REASON,
        )
        touch_transit(archive, moment)
        approved = archive.approved_work_date
        await _notify_after_archive(
            db, found, settings, approved.isoformat() if approved else ""
        )
        await db.commit()

    if client is not None:
        try:
            await _drop_employee_from_signers(client, settings, archive.feishu_user_id)
        except Exception as exc:  # noqa: BLE001 — 尽力而为
            logger.warning("safety 归档后移出「签字人」失败：%s", exc)

    card = final_review_card(
        employee=archive.name,
        archive_no=archive.archive_no,
        levels_line=_signs_line_of(records),
        signs_line="7/7 已取证",
        issues_lines=[],
        archived=True,
    )
    await show_card(
        sessions,
        found,
        event,
        card,
        fallback=Fallback(
            f"已归档：{archive.name}",
            [
                f"员工：{archive.name}（{archive.archive_no}）",
                f"批准上岗日期：{approved.isoformat() if approved else '（未填，按签字日）'}",
                f"归档时间：{moment.strftime('%Y-%m-%d %H:%M')}",
                f"操作人：{found.operator_name}",
            ],
        ),
    )
    return EventOutcome.done(CONFIRM_ARCHIVED_MESSAGE)
