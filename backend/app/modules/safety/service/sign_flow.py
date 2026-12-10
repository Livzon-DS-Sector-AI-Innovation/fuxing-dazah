"""签字闸门与签字行（M4）：开点、建行、授权、排签字卡。

v8 §5.2 每级四拍：约课 → 培训完成 → 考试 → 签字。M2/M3 做到「点完成／考试合格
即本级完成并放行」，本模块把第四拍接上：两个入口（考试合格、开关关的培训完成）
都改成停在「待签字」（begin_signing），等本人与培训师在签字表签齐、平台取证
通过后才放行（放行逻辑在 sign_capture）。签字点开启时快照应签人；重复触发不重复开点。

调度步 build_sign_rows：待建行的记录到签字表建行 → 应签人授权（04 卡）→ 排签字卡，
顺序不能倒（卡上的深链要跳到已建好、已授权的行）。上岗证段兜底：三级都完成
（含 M4 之前的存量档案）却没开上岗证点的，在这里开点，不补签六级（拍板⑦）。
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppException
from app.core.time import now
from app.modules.safety import repository
from app.modules.safety.constants import (
    AUDIENCE_COMPANY_TRAINER,
    AUDIENCE_DEPT_MANAGER,
    AUDIENCE_DEPT_TRAINER,
    AUDIENCE_EMPLOYEE,
    AUDIENCE_TEAM_TRAINER,
    CARD_SIGN,
    CARD_WORK_CERT,
    LEVEL_COMPLETED,
    LEVEL_NAMES,
    LEVEL_PENDING_SIGN,
    SIGN_LEVEL_WORK_CERT,
    SIGN_PENDING_SIGN,
    SIGN_ROLE_EDUCATEE,
    SIGN_ROLE_EDUCATOR,
    SIGN_ROLE_MANAGER,
    SIGN_ROLE_NAMES,
    SIGN_ROW_PENDING,
    Issue,
    Level,
    sign_issue_field,
)
from app.modules.safety.feishu.bitable_client import BitableClient, open_bitable
from app.modules.safety.feishu.client import FeishuError
from app.modules.safety.models import SignRecord, TrainingArchive, TrainingLevelProgress
from app.modules.safety.service import base_access
from app.modules.safety.service.base_access import ensure_signer_grant
from app.modules.safety.service.change_log import (
    ENTITY_ARCHIVE,
    ENTITY_LEVEL_PROGRESS,
    ENTITY_SIGN_RECORD,
    Operator,
    record_change,
)
from app.modules.safety.service.config import SafetySettings, load_settings
from app.modules.safety.service.outbox import enqueue_card, sign_card_key, work_cert_key
from app.modules.safety.service.person_resolution import refresh_issue
from app.modules.safety.service.progress import _PLANNED_TRAINER_FIELD, touch_transit
from app.modules.safety.service.transit_sync import SessionFactory

logger = logging.getLogger(__name__)

#: 各级培训师的飞书账号在档案上的字段（与 progress._PLANNED_TRAINER_FIELD 同构）
TRAINER_ACCOUNT_FIELD: dict[str, str] = {
    Level.COMPANY.value: "company_trainer_feishu_user_id",
    Level.DEPARTMENT.value: "department_trainer_feishu_user_id",
    Level.TEAM.value: "team_trainer_feishu_user_id",
}

SIGN_GATE_REASON = "考核环节结束，进签字闸门"
WORK_CERT_OPEN_REASON = "三级培训完成，开上岗证签字点"
BEGIN_SIGNING_NOTICE = "接下来等{employee}与培训师在签字表签字，签齐后自动放行下一级。"

#: 建行/授权的重试上限（口径同中转表授权）
SIGN_MAX_ATTEMPTS = 5


def _trainer_account_of(archive: TrainingArchive, level_code: str) -> str:
    return str(getattr(archive, TRAINER_ACCOUNT_FIELD.get(level_code, ""), "") or "")


async def begin_signing(
    db: AsyncSession,
    *,
    archive: TrainingArchive,
    row: TrainingLevelProgress,
    levels: list[TrainingLevelProgress],
    at: datetime,
    operator: Operator | None = None,
    reason: str = SIGN_GATE_REASON,
    status_already_set: bool = False,
) -> str:
    """级次置「待签字」并开启本级两个签字点（幂等），不放行下一级。

    status_already_set：调用方已在自己的字段批次里把级次写成「待签字」并留痕
    （任务卡「培训已完成」的路径），这里不再重复写状态。
    """
    if not status_already_set and row.level_status != LEVEL_PENDING_SIGN:
        old_status = row.level_status
        row.level_status = LEVEL_PENDING_SIGN
        await record_change(
            db,
            archive_id=archive.id,
            entity=ENTITY_LEVEL_PROGRESS,
            entity_id=str(row.id),
            field_name="level_status",
            old_value=old_status,
            new_value=LEVEL_PENDING_SIGN,
            operator=operator or Operator.system(),
            reason=reason,
        )

    trainer_name_snapshot = row.trainer_confirmed_name or getattr(
        archive, _PLANNED_TRAINER_FIELD[Level(row.level_code)], None
    )
    await _open_point(
        db,
        archive,
        level_code=row.level_code,
        sign_role=SIGN_ROLE_EDUCATEE,
        signee_name=archive.name,
        signee_user_id=archive.feishu_user_id,
        at=at,
        operator=operator,
        reason=reason,
    )
    await _open_point(
        db,
        archive,
        level_code=row.level_code,
        sign_role=SIGN_ROLE_EDUCATOR,
        signee_name=trainer_name_snapshot,
        signee_user_id=_trainer_account_of(archive, row.level_code),
        at=at,
        operator=operator,
        reason=reason,
    )
    touch_transit(archive, at)
    return BEGIN_SIGNING_NOTICE.format(employee=archive.name)


async def open_work_cert_point(
    db: AsyncSession,
    archive: TrainingArchive,
    *,
    at: datetime,
    reason: str = WORK_CERT_OPEN_REASON,
) -> bool:
    """开上岗证签字点（幂等）：应签人是部门经理；开了返回 True。"""
    existing = await repository.get_sign_record(
        db, archive.id, SIGN_LEVEL_WORK_CERT, SIGN_ROLE_MANAGER
    )
    if existing is not None:
        return False
    await _open_point(
        db,
        archive,
        level_code=SIGN_LEVEL_WORK_CERT,
        sign_role=SIGN_ROLE_MANAGER,
        signee_name=archive.department_manager_name,
        signee_user_id=archive.department_manager_feishu_user_id,
        at=at,
        operator=Operator.system(),
        reason=reason,
    )
    touch_transit(archive, at)
    return True


async def _open_point(
    db: AsyncSession,
    archive: TrainingArchive,
    *,
    level_code: str,
    sign_role: str,
    signee_name: str | None,
    signee_user_id: str | None,
    at: datetime,
    operator: Operator | None,
    reason: str,
) -> None:
    """开一个签字点：没有活行才建（幂等），建行留痕。"""
    existing = await repository.get_sign_record(db, archive.id, level_code, sign_role)
    if existing is not None:
        return
    record = SignRecord(
        archive_id=archive.id,
        level_code=level_code,
        sign_role=sign_role,
        signee_name=signee_name or None,
        signee_feishu_user_id=signee_user_id or None,
        status=SIGN_ROW_PENDING,
    )
    db.add(record)
    await db.flush()
    await record_change(
        db,
        archive_id=archive.id,
        entity=ENTITY_SIGN_RECORD,
        entity_id=str(record.id),
        field_name="status",
        old_value=None,
        new_value=SIGN_ROW_PENDING,
        operator=operator or Operator.system(),
        reason=reason,
    )


# ── 调度步「建签字行」──


@dataclass(slots=True)
class SignBuildStats:
    """一轮建签字行的统计。"""

    points_opened: int = 0  # 兜底开启的上岗证点
    rows_built: int = 0
    cards_queued: int = 0
    failed: int = 0
    exhausted: int = 0
    breaker_tripped: bool = False
    skipped_reason: str = ""

    def as_dict(self) -> dict[str, object]:
        return asdict(self)


def _audience_of(record: SignRecord) -> str:
    """签字卡的收件人受众：上岗证点给部门经理，教育人给该级培训师。"""
    if record.sign_role == SIGN_ROLE_MANAGER:
        return AUDIENCE_DEPT_MANAGER
    if record.sign_role == SIGN_ROLE_EDUCATOR:
        return {
            Level.COMPANY.value: AUDIENCE_COMPANY_TRAINER,
            Level.DEPARTMENT.value: AUDIENCE_DEPT_TRAINER,
            Level.TEAM.value: AUDIENCE_TEAM_TRAINER,
        }.get(record.level_code, AUDIENCE_EMPLOYEE)
    return AUDIENCE_EMPLOYEE


async def _fallback_account(db: AsyncSession, archive: TrainingArchive, record: SignRecord) -> str:
    """应签人快照为空时按档案现取一次并补上快照（还没人签过，补快照不伤证据）。"""
    if record.sign_role == SIGN_ROLE_EDUCATEE:
        account = archive.feishu_user_id or ""
    elif record.sign_role == SIGN_ROLE_MANAGER:
        account = archive.department_manager_feishu_user_id or ""
    else:
        account = _trainer_account_of(archive, record.level_code)
    if account:
        record.signee_feishu_user_id = account
        await db.flush()
    return account


async def build_sign_rows(
    session_factory: SessionFactory,
    client: BitableClient | None = None,
    settings: SafetySettings | None = None,
    *,
    clock: Callable[[], datetime] | None = None,
    limit: int = 50,
) -> SignBuildStats:
    """调度步：建行 → 授权 → 排签字卡。

    建行、授权、排卡是三个动作，一个签字点往往要进出本函数多次才能走完；
    每轮重扫待推进的记录，直到某一轮没有任何进展（都卡住或都走完）为止。
    凭证缺失时整步跳过（不外呼），下一轮再看。
    """
    stats = SignBuildStats()
    if settings is None:
        async with session_factory() as db:
            settings = await load_settings(db)
    assert settings is not None
    if client is None:
        try:
            client = open_bitable()
        except AppException as exc:
            stats.skipped_reason = exc.message
            return stats
    async with session_factory() as db:
        await _open_pending_work_cert_points(db, settings, stats)
        await db.commit()
    while True:
        async with session_factory() as db:
            pending = await repository.list_sign_records_for_build(
                db, max_attempts=SIGN_MAX_ATTEMPTS, limit=limit
            )
        if not pending:
            return stats
        progressed = False
        for record in pending:
            outcome = await _build_one(session_factory, client, settings, record.id)
            if outcome in ("row_built", "queued"):
                progressed = True
                if outcome == "row_built":
                    stats.rows_built += 1
                else:
                    stats.cards_queued += 1
            elif outcome in ("failed", "exhausted"):
                stats.failed += 1
                if outcome == "exhausted":
                    stats.exhausted += 1
            elif outcome == "breaker":
                stats.breaker_tripped = True
                logger.warning("safety 建签字行熔断，本轮停止")
                return stats
        if not progressed:
            return stats


async def _open_pending_work_cert_points(
    db: AsyncSession, settings: SafetySettings, stats: SignBuildStats
) -> None:
    """三级都完成却没开上岗证点的档案（含 M4 之前的存量）：开点，不补签六级。"""
    archives = await repository.list_archives_pending_work_cert(
        db, departments=settings.gray_departments, limit=50
    )
    for archive in archives:
        if await open_work_cert_point(db, archive, at=now()):
            stats.points_opened += 1


async def _build_one(
    session_factory: SessionFactory,
    client: BitableClient,
    settings: SafetySettings,
    record_id: uuid.UUID,
) -> str:
    """一个签字点的建行→授权→排卡。返回 built/row_built/queued/failed/exhausted/skipped/breaker。

    出口值用最小粒度方便统计；一轮里多次进入（先建行、授权到了再排卡）靠
    repository.list_sign_records_for_build 的条件推进。
    """
    async with session_factory() as db:
        record = await repository.get_sign_record_by_id(db, record_id)
        if record is None or (
            record.granted_at is not None and record.card_edition > 0
        ):
            return "skipped"  # 行、授权、卡都齐了
        if record.attempts >= SIGN_MAX_ATTEMPTS:
            return "exhausted"
        archive = await repository.get_archive(db, record.archive_id)
        if archive is None:
            return "skipped"
        issue_field = sign_issue_field(record.level_code, record.sign_role)
        account = record.signee_feishu_user_id or ""
        if not account:
            account = await _fallback_account(db, archive, record)
            await db.commit()  # 快照回写（若有）落库
        if not account:
            return "skipped"  # 账号还没解析（补正回填会补）；不算失败

    if record.bitable_record_id is None:
        # 重试幂等：请求可能已发出但响应丢了，先按（档案、级次、签字点）查一次，
        # 已有行直接复用——否则签字表会多出一行孤儿行
        adopted = await _adopt_existing_row(client, settings, archive, record)
        if adopted is not None:
            await _record_row_built(session_factory, record_id, adopted)
            return "row_built"
        fields = {
            "档案编号": archive.archive_no,
            "姓名": archive.name,
            "级次": "上岗证"
            if record.level_code == SIGN_LEVEL_WORK_CERT
            else LEVEL_NAMES[Level(record.level_code)],
            "签字点": SIGN_ROLE_NAMES.get(record.sign_role, record.sign_role),
            "应签人": [{"id": account}],
        }
        try:
            row_id = await client.create_record(
                settings.bitable_app_token,
                settings.bitable_table_ids["sign"],
                fields,
                user_id_type="user_id",
            )
        except FeishuError as exc:
            return await _record_build_failure(session_factory, record_id, issue_field, exc)
        await _record_row_built(session_factory, record_id, row_id)
        return "row_built"

    if not settings.push_enabled:
        return "skipped"  # 推送开关＝产生外部效果的总开关：关着时不授权、不排卡
    grant = await ensure_signer_grant(session_factory, client, settings, record_id)
    if grant == base_access.BREAKER:
        return "breaker"
    if grant == base_access.EXHAUSTED:
        return "exhausted"
    if grant != base_access.GRANTED:
        return "skipped"  # 授权没过也不重试计数（ensure_signer_grant 自己记账）

    async with session_factory() as db:
        queued = await queue_sign_card(db, record_id)
        return "queued" if queued else "skipped"


async def queue_sign_card(
    db: AsyncSession, record_id: uuid.UUID, *, reason: str | None = None
) -> bool:
    """给一个签字点排下一版卡（建行＋授权之后才调）；已有新版入队则不动。

    版次＝card_edition+1：首版与手动重发、作废重建各占一版，去重键各管各的。
    reason 非空时写进卡片参数（退回卡＝签字卡加一行原因）。
    函数自己提交事务。
    """
    record = await repository.get_sign_record_by_id(db, record_id)
    if (
        record is None
        or record.bitable_record_id is None
        or record.granted_at is None
    ):
        await db.commit()
        return False
    edition = record.card_edition + 1
    payload: dict[str, object] = {
        "sign_record_id": str(record.id),
        "record_id": record.bitable_record_id,
        "level_code": record.level_code,
        "sign_role": record.sign_role,
    }
    if reason:
        payload["reason"] = reason
    if record.level_code == SIGN_LEVEL_WORK_CERT:
        # 上岗证卡：培训师、起止日期、三级考核结果在这里快照（排卡时算，回执不再变）
        archive = await repository.get_archive(db, record.archive_id)
        if archive is None:
            await db.commit()
            return False
        payload.update(await _work_cert_summary(db, archive))
        card_type, dedupe = CARD_WORK_CERT, work_cert_key(record.archive_id, edition)
    else:
        card_type, dedupe = CARD_SIGN, sign_card_key(
            record.archive_id, record.level_code, record.sign_role, edition
        )
    queued = await enqueue_card(
        db,
        archive_id=record.archive_id,
        card_type=card_type,
        audience=_audience_of(record),
        dedupe_key=dedupe,
        payload=payload,
    )
    if queued.created:
        record.card_edition = edition
    await db.commit()
    return queued.created


async def _work_cert_summary(db: AsyncSession, archive: TrainingArchive) -> dict[str, str]:
    """上岗证卡的汇总：三位培训师、培训起止日期、三级考核结果。"""
    from app.modules.safety.service.progress import trainer_name

    levels = await repository.list_level_progress(db, archive.id)
    by_code = {row.level_code: row for row in levels}
    trainers: list[str] = []
    for level in Level:
        row = by_code.get(level.value)
        name = trainer_name(archive, row) if row is not None else None
        if name:
            trainers.append(f"{LEVEL_NAMES[level]}：{name}")
    starts = [row.training_start_date for row in levels if row.training_start_date]
    ends = [row.training_end_date for row in levels if row.training_end_date]
    period = (
        f"{min(starts).isoformat()} ~ {max(ends).isoformat()}" if starts and ends else ""
    )
    results: list[str] = []
    for level in Level:
        row = by_code.get(level.value)
        if row is None or row.level_status != LEVEL_COMPLETED:
            continue
        sessions = await repository.list_exam_sessions(db, archive.id, level_code=level.value)
        scored = [s for s in sessions if s.score is not None]
        if scored:
            latest = scored[-1]
            results.append(f"{LEVEL_NAMES[level]} {latest.score:g}分，{latest.result}")
        else:
            results.append(f"{LEVEL_NAMES[level]} 已完成（未启用考试）")
    return {
        "trainers_line": "；".join(trainers),
        "period_line": period,
        "results_line": "；".join(results),
    }


def _as_text(value: object) -> str:
    """search 返回的文本字段是富文本数组，单条 GET 是纯字符串；两种都兼容。"""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return "".join(
            item.get("text", "") if isinstance(item, dict) else str(item) for item in value
        )
    return str(value)


def _signee_ids(fields: dict[str, Any]) -> list[str]:
    """「应签人」字段里的 id 列表（search 与单条 GET 的形状都兼容）。"""
    signees = fields.get("应签人")
    if isinstance(signees, dict):
        signees = [signees]
    if not isinstance(signees, list):
        return []
    return [str(item.get("id") or "") for item in signees if isinstance(item, dict)]


async def _adopt_existing_row(
    client: BitableClient,
    settings: SafetySettings,
    archive: TrainingArchive,
    record: SignRecord,
) -> str | None:
    """按（档案编号、级次、签字点）带过滤、翻页查签字表，四字段全相符才复用。

    整改 #5：原来不带过滤、只查第一页——表过 100 行后幂等静默失效；命中也不核对
    「应签人」，旧行删行失败留在表里时，新签字人的记录会把旧行认过来（取证时判
    「应签人被改」卡人工）。应签人不符的行不复用、记 warning 留排查线索。查询失败
    按「无已有行」处理，走正常建行（下一轮重试还会再查）。
    """
    expected_level = (
        "上岗证"
        if record.level_code == SIGN_LEVEL_WORK_CERT
        else LEVEL_NAMES[Level(record.level_code)]
    )
    expected_point = SIGN_ROLE_NAMES.get(record.sign_role, record.sign_role)
    expected_signer = record.signee_feishu_user_id or ""
    filter_info: dict[str, Any] = {
        "conjunction": "and",
        "conditions": [
            {"field_name": "档案编号", "operator": "is", "value": [archive.archive_no]},
            {"field_name": "级次", "operator": "is", "value": [expected_level]},
            {"field_name": "签字点", "operator": "is", "value": [expected_point]},
        ],
    }
    try:
        page_token: str | None = None
        while True:
            data = await client.search_records(
                settings.bitable_app_token,
                settings.bitable_table_ids["sign"],
                filter_info=filter_info,
                page_token=page_token,
            )
            for item in data.get("items") or []:
                record_id = str(item.get("record_id") or "")
                if not record_id:
                    continue
                fields = item.get("fields") or {}
                if (
                    _as_text(fields.get("档案编号")) != archive.archive_no
                    or _as_text(fields.get("级次")) != expected_level
                    or _as_text(fields.get("签字点")) != expected_point
                ):
                    continue
                row_signers = _signee_ids(fields)
                if expected_signer not in row_signers:
                    # 应签人对不上就不复用——记录本身账号还没解析到（空串）时
                    # 同样偏保守不复用：宁可重试建行，不认领一行的归属说不清
                    logger.warning(
                        "safety 签字表已有行的应签人不符，不复用"
                        "（档案 %s，%s/%s，应签 %s，行上 %s）",
                        archive.id,
                        record.level_code,
                        record.sign_role,
                        expected_signer or "未设置",
                        "、".join(row_signers) or "未设置",
                    )
                    continue
                return record_id
            if not data.get("has_more") or not data.get("page_token"):
                return None
            page_token = str(data["page_token"])
    except FeishuError as exc:
        logger.warning("safety 建行查重失败，按无已有行处理：%s", exc)
        return None


async def _record_row_built(
    session_factory: SessionFactory, record_id: uuid.UUID, bitable_record_id: str
) -> None:
    async with session_factory() as db:
        record = await repository.get_sign_record_by_id(db, record_id)
        if record is None:
            return
        record.bitable_record_id = bitable_record_id
        record.status = SIGN_PENDING_SIGN
        record.row_built_at = now()
        record.attempts = 0
        record.error = None
        await db.commit()


async def _record_build_failure(
    session_factory: SessionFactory,
    record_id: uuid.UUID,
    issue_field: str,
    exc: FeishuError,
) -> str:
    """建行失败记账：传输类熔断不计次；业务码计次，用尽标档案异常。"""
    async with session_factory() as db:
        record = await repository.get_sign_record_by_id(db, record_id)
        if record is None:
            return "failed"
        record.error = str(exc)
        if exc.code is None:
            await db.commit()
            return "breaker"
        record.attempts += 1
        outcome = "failed"
        if record.attempts >= SIGN_MAX_ATTEMPTS:
            outcome = "exhausted"
            archive = await repository.get_archive(db, record.archive_id)
            if archive is not None:
                old = archive.issues or []
                issues = refresh_issue(
                    old,
                    [Issue.SIGN_ROW_NOT_BUILT],
                    Issue.SIGN_ROW_NOT_BUILT,
                    issue_field,
                )
                if issues != old:
                    archive.issues = issues or None
                    await record_change(
                        db,
                        archive_id=archive.id,
                        entity=ENTITY_ARCHIVE,
                        entity_id=str(archive.id),
                        field_name="issues",
                        old_value=old,
                        new_value=issues or None,
                        operator=Operator.system(),
                        reason="签字表建行失败",
                    )
        await db.commit()
        return outcome
