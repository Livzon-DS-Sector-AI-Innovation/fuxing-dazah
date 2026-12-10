"""签字取证（M4，06 卡）：轮询签字表、下载签名图、三道校验、退回或放行。

- 本级两个签字点都取证通过 → 级次「已完成」（完成日＝后签那天）→ 放行下一级；
- 上岗证点取证 → 读批准上岗日期（空＝签字日）写档案 → 终审卡给安环科；
- 判为输入签字：留图（退回记录）→ 清签名 → 回待签 → 退回卡；连续退回到上限
  标异常、不再发卡（待补正卡由 08 卡的触发扫到）；
- 修改人不是应签人／行内容被改：平台不动这一行，标「不一致」＋异常，本人重签
  （修改人变回本人）后下一轮自动重新校验。

取证顺序：先下载存图（无论校验过不过，图都在平台手里），再做三道校验。
同一条签名（file_token＋修改人＋最后更新时间）只处理一次；修改人或时间变了
视为重签，重新取证。下载限速 5 次/秒；单条失败不拖垮一轮；传输类失败熔断。
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass
from datetime import datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core import file_storage
from app.core.exceptions import AppException
from app.core.time import APP_TZ, now
from app.modules.safety import repository
from app.modules.safety.constants import (
    AUDIENCE_SAFETY_OFFICE,
    CARD_FINAL,
    LEVEL_COMPLETED,
    LEVEL_NAMES,
    SIGN_CAPTURED,
    SIGN_LEVEL_WORK_CERT,
    SIGN_MISMATCHED,
    SIGN_PENDING_SIGN,
    SIGN_ROLE_MANAGER,
    SIGN_ROLE_NAMES,
    SIGN_VOIDED,
    STATUS_PENDING_WORK_CERT,
    Issue,
    Level,
    sign_issue_field,
)
from app.modules.safety.constants import (
    TIME_FLOOR as _TIME_FLOOR,
)
from app.modules.safety.feishu.bitable_client import BitableClient, open_bitable
from app.modules.safety.feishu.client import FeishuError
from app.modules.safety.models import (
    SignatureReturn,
    SignRecord,
    TrainingArchive,
    TrainingLevelProgress,
)
from app.modules.safety.service.change_log import (
    ENTITY_ARCHIVE,
    ENTITY_LEVEL_PROGRESS,
    ENTITY_SIGN_RECORD,
    Operator,
    record_change,
)
from app.modules.safety.service.config import SafetySettings, load_settings
from app.modules.safety.service.outbox import enqueue_card, final_key
from app.modules.safety.service.person_resolution import refresh_issue
from app.modules.safety.service.progress import refresh_overall_status, touch_transit
from app.modules.safety.service.sign_detect import judge_signature
from app.modules.safety.service.sign_flow import (
    SIGN_MAX_ATTEMPTS,
    _open_point,
    queue_sign_card,
)
from app.modules.safety.service.task_card_actions import release_next_level
from app.modules.safety.service.transit_sync import SessionFactory

logger = logging.getLogger(__name__)

CAPTURE_COMPLETE_REASON = "签字取证通过，本级完成"

#: 下载限速：飞书 5 次/秒，间隔留余量
DOWNLOAD_INTERVAL_SECONDS = 0.21

_ROW_LABELS: dict[str, str] = {}


def _row_labels() -> dict[str, str]:
    """级次 code → 签字表「级次」列应写的值（上岗证点写「上岗证」）。"""
    if not _ROW_LABELS:
        for level in Level:
            _ROW_LABELS[level.value] = LEVEL_NAMES[level]
        _ROW_LABELS[SIGN_LEVEL_WORK_CERT] = "上岗证"
    return _ROW_LABELS


def _flatten_text(value: Any) -> str:
    """单条 GET 的文本字段是纯字符串，search 是富文本数组；两种都兼容。"""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return "".join(
            item.get("text", "") if isinstance(item, dict) else str(item) for item in value
        )
    return str(value)


def _modifier_of(fields: dict[str, Any]) -> tuple[str, str]:
    """「修改人」：单条 GET 是单个对象，search 是数组；返回 (id, 姓名)。"""
    modifier = fields.get("修改人")
    if isinstance(modifier, list):
        modifier = modifier[0] if modifier else None
    if not isinstance(modifier, dict):
        return "", ""
    return str(modifier.get("id") or ""), str(modifier.get("name") or "")


def _signee_ids(fields: dict[str, Any]) -> list[str]:
    """「应签人」字段里的 id 列表（单条 GET 是对象数组）。"""
    signees = fields.get("应签人")
    if isinstance(signees, dict):
        signees = [signees]
    if not isinstance(signees, list):
        return []
    return [str(item.get("id") or "") for item in signees if isinstance(item, dict)]


def _ms_to_datetime(raw: Any) -> datetime | None:
    try:
        return datetime.fromtimestamp(int(raw) / 1000, tz=APP_TZ)
    except (TypeError, ValueError, OSError):
        return None


def _row_content_problem(
    record: SignRecord, fields: dict[str, Any], *, archive_no: str
) -> str | None:
    """行上该是平台写进去的内容被改过：返回问题说明，没改返回 None。"""
    expected_level = _row_labels().get(record.level_code, "")
    expected_point = SIGN_ROLE_NAMES.get(record.sign_role, record.sign_role)
    problems: list[str] = []
    if archive_no and _flatten_text(fields.get("档案编号")) != archive_no:
        problems.append("档案编号被改")
    if _flatten_text(fields.get("级次")) != expected_level:
        problems.append("级次被改")
    if _flatten_text(fields.get("签字点")) != expected_point:
        problems.append("签字点被改")
    if record.signee_feishu_user_id and record.signee_feishu_user_id not in _signee_ids(fields):
        problems.append("应签人被改")
    return "；".join(problems) if problems else None


@dataclass(slots=True)
class CaptureStats:
    """一轮取证的统计。"""

    checked: int = 0
    captured: int = 0
    returned: int = 0
    mismatched: int = 0
    levels_completed: int = 0
    work_certs_signed: int = 0
    errors: int = 0
    breaker_tripped: bool = False
    skipped_reason: str = ""
    watch_date_updates: int = 0  # 上岗证盯行：批准上岗日期跟档案同步了几次
    watch_mismatches: int = 0  # 上岗证盯行：修改人不是经理标不一致几次
    final_retries: int = 0  # 终审卡补发：读失败扣发过的档案这轮补上了几张

    def as_dict(self) -> dict[str, object]:
        return asdict(self)


async def complete_signed_level(
    db: AsyncSession,
    *,
    archive: TrainingArchive,
    row: TrainingLevelProgress,
    levels: list[TrainingLevelProgress],
    at: datetime,
    client: BitableClient | None = None,
    session_factory: SessionFactory | None = None,
    reason: str = CAPTURE_COMPLETE_REASON,
) -> None:
    """本级两个签字点都取证通过：级次「已完成」（完成日记签字齐那天）→ 放行下一级。

    班组级走到这里＝三级齐：放行发现没有下一级，开上岗证签字点（部门经理），
    总状态随推进到「待签上岗证」。上岗证卡由建签字行的调度步骤排发（05 卡）。
    client＋session_factory 用于终审卡重发前的六点复核；缺席时跳过复核照发（尽力而为）。
    """
    if row.level_status != LEVEL_COMPLETED:
        old_status = row.level_status
        old_completed = row.level_completed_date
        row.level_status = LEVEL_COMPLETED
        row.level_completed_date = at.date()
        await record_change(
            db,
            archive_id=archive.id,
            entity=ENTITY_LEVEL_PROGRESS,
            entity_id=str(row.id),
            field_name="level_status",
            old_value=old_status,
            new_value=LEVEL_COMPLETED,
            operator=Operator.system(),
            reason=reason,
        )
        await record_change(
            db,
            archive_id=archive.id,
            entity=ENTITY_LEVEL_PROGRESS,
            entity_id=str(row.id),
            field_name="level_completed_date",
            old_value=old_completed,
            new_value=at.date(),
            operator=Operator.system(),
            reason=reason,
        )
    await release_next_level(db, archive, row, operator=Operator.system())
    if row.level_code == Level.TEAM.value:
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
    await refresh_overall_status(db, archive, levels, at=at, reason=reason)
    touch_transit(archive, at)
    # 更正换人后该级重新完成时，重发终审卡（拍板④：处理完会重新发卡）：
    # 总状态已在「待签上岗证」且发过终审卡的，按既有张数升版次再排一张。
    if archive.overall_status == STATUS_PENDING_WORK_CERT:
        await _reissue_final_if_sent(db, session_factory, client, archive, at=at)


async def _reissue_final_if_sent(
    db: AsyncSession,
    session_factory: SessionFactory | None,
    client: BitableClient | None,
    archive: TrainingArchive,
    *,
    at: datetime,
) -> None:
    """更正重签后回到「待签上岗证」且发过终审卡：复核后升版次重排（收件人重新解析）。"""
    existing = [
        card
        for card in await repository.list_card_deliveries(db, archive.id)
        if card.card_type == CARD_FINAL
    ]
    if not existing:
        return  # 从没发过终审卡：上岗证点取证时自然会排首张
    await _try_issue_final(db, session_factory, client, archive, at=at)


async def capture_signatures(
    session_factory: SessionFactory,
    client: BitableClient | None = None,
    settings: SafetySettings | None = None,
    *,
    clock: Callable[[], datetime] | None = None,
    sleeper: Callable[[float], Awaitable[None]] | None = None,
    limit: int = 50,
) -> CaptureStats:
    """调度步「取证」：逐条读待签记录对应的行，签名非空则下载存图、三道校验。

    凭证缺失时整步跳过（不外呼），下一轮再看。
    """
    stats = CaptureStats()
    now_fn = clock or now
    do_sleep = sleeper or _sleep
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
    sign_table = settings.bitable_table_ids.get("sign") or ""
    if not sign_table:
        stats.skipped_reason = "签字表未配置"
        return stats

    # 先盯一遍已取证的上岗证行（第零节第 11 条）：批准上岗日期变了跟档案同步，
    # 修改人不是经理标不一致。已归档的档案不在监控清单里（入档即固定）。
    await _watch_captured_work_certs(session_factory, client, settings, stats)
    # 终审卡还没排出去的档案每轮补跑一次发放（整改 #2）：复核时飞书读失败
    # 被扣发的，从这里拿回，不再永远停在待终审。
    await _retry_pending_final_cards(session_factory, client, settings, stats)

    while True:
        async with session_factory() as db:
            pending = await repository.list_sign_records_for_capture(db, limit=limit)
        if not pending:
            return stats
        progressed = False
        for record in pending:
            outcome = await _capture_one(
                session_factory,
                client,
                settings,
                record,
                sign_table=sign_table,
                now_fn=now_fn,
                sleeper=do_sleep,
            )
            if outcome in ("captured", "returned", "mismatched", "completed", "work_cert"):
                progressed = True
                if outcome in ("captured", "completed", "work_cert"):
                    stats.captured += 1  # 取证通过（completed/work_cert 是它的后续推进）
                if outcome == "returned":
                    stats.returned += 1
                elif outcome == "mismatched":
                    stats.mismatched += 1
                elif outcome == "completed":
                    stats.levels_completed += 1
                elif outcome == "work_cert":
                    stats.work_certs_signed += 1
            elif outcome == "breaker":
                stats.errors += 1
                stats.breaker_tripped = True
                logger.warning("safety 签字取证熔断，本轮停止")
                return stats
            elif outcome == "unchanged_mismatch":
                pass  # 与上一轮相同的不一致：不算进展
            elif outcome == "error":
                stats.errors += 1
            # no_signature / same_signature：记录的状态没变，不算进展（避免空转）
        if not progressed:
            return stats


async def _sleep(seconds: float) -> None:
    await asyncio.sleep(seconds)


async def _capture_one(
    session_factory: SessionFactory,
    client: BitableClient,
    settings: SafetySettings,
    record: SignRecord,
    *,
    sign_table: str,
    now_fn: Callable[[], datetime],
    sleeper: Callable[[float], Awaitable[None]],
) -> str:
    """一个签字点的取证。返回 captured/returned/mismatched/completed/work_cert/same/no_signature/error/breaker。"""
    moment = now_fn()
    assert record.bitable_record_id is not None
    try:
        row = await client.get_record(settings.bitable_app_token, sign_table, record.bitable_record_id)
    except FeishuError as exc:
        if exc.code is None:
            return "breaker"
        return await _record_capture_error(session_factory, record, exc)
    fields = row.get("fields") or {}
    attachments = fields.get("签字")
    if not attachments:
        return "no_signature"
    attachment = attachments[0] if isinstance(attachments[0], dict) else {}
    modifier_id, modifier_name = _modifier_of(fields)
    updated_ms = fields.get("最后更新时间")
    file_token = str(attachment.get("file_token") or "")
    if (
        file_token == record.file_token
        and modifier_id == (record.signer_user_id or "")
        and _ms_to_datetime(updated_ms) == record.signed_at
    ):
        return "same_signature"  # 同一条签名：处理过（或被判退回等重签），不重复处理

    # 先存图再校验：无论校验过不过，图都在平台手里
    try:
        png = await client.download_media(
            settings.bitable_app_token, file_token, record_url=str(attachment.get("url") or "") or None
        )
    except FeishuError as exc:
        if exc.code is None:
            return "breaker"
        return await _record_capture_error(session_factory, record, exc)
    await sleeper(DOWNLOAD_INTERVAL_SECONDS)
    sha = hashlib.sha256(png).hexdigest()
    storage_key = f"signatures/{record.archive_id}/{record.id}/{file_token}.png"
    try:
        file_storage.store_object("safety", storage_key, png, "image/png")
    except ValueError as exc:
        logger.error("safety 签名图存储键不安全：%s", exc)
        return "error"

    # 三道校验：①修改人＝应签人 ②行内容一致 ③非输入签字
    signee_id = record.signee_feishu_user_id or ""
    if not modifier_id or modifier_id != signee_id:
        return await _mark_mismatched(
            session_factory,
            record,
            reason=f"修改人不是应签人（应签 {signee_id or '未设置'}，实际 {modifier_id or '空'}）",
            modifier_name=modifier_name,
            file_token=file_token,
            storage_key_of_mismatch=storage_key,
            at=moment,
        )
    async with session_factory() as db:
        archive_row = await repository.get_archive(db, record.archive_id)
    row_problem = _row_content_problem(
        record, fields, archive_no=archive_row.archive_no if archive_row else ""
    )
    if row_problem is not None:
        return await _mark_mismatched(
            session_factory,
            record,
            reason=row_problem,
            modifier_name=modifier_name,
            file_token=file_token,
            storage_key_of_mismatch=storage_key,
            at=moment,
        )

    try:
        verdict = judge_signature(
            png,
            threshold=settings.typed_stroke_threshold,
            uncertain_band=settings.typed_uncertain_band,
        )
    except Exception as exc:  # noqa: BLE001 — 图片损坏/超限：按取证失败记账，不拖垮本轮
        return await _record_analysis_failure(
            session_factory,
            record,
            exc,
            file_token=file_token,
            modifier_id=modifier_id,
            signed_at=_ms_to_datetime(updated_ms),
            storage_key=storage_key,
            sha=sha,
        )
    if verdict.is_typed:
        return await _reject_typed(
            session_factory,
            client,
            settings,
            record,
            file_token=file_token,
            modifier_id=modifier_id,
            updated_ms=updated_ms,
            storage_key=storage_key,
            sha=sha,
            verdict=verdict,
            at=moment,
        )

    async with session_factory() as db:
        stored = await repository.get_sign_record_by_id(db, record.id)
        if stored is None:
            return "error"
        stored.file_token = file_token
        stored.storage_key = storage_key
        stored.sha256 = sha
        stored.file_size = len(png)
        stored.signer_user_id = modifier_id
        stored.signer_name = modifier_name or None
        stored.signed_at = _ms_to_datetime(updated_ms)
        stored.captured_at = moment
        previous_status = stored.status
        stored.status = SIGN_CAPTURED
        stored.uncertain = verdict.uncertain
        stored.features = dict(verdict.features)
        stored.error = None
        archive = await repository.get_archive(db, stored.archive_id)
        if archive is not None:
            await _clear_sign_issues(db, archive, stored, at=moment)
            touch_transit(archive, moment)
        await record_change(
            db,
            archive_id=stored.archive_id,
            entity=ENTITY_SIGN_RECORD,
            entity_id=str(stored.id),
            field_name="status",
            old_value=previous_status,
            new_value=SIGN_CAPTURED,
            operator=Operator.system(),
            reason="签字取证通过" + ("（判定不确定，待安环科复核）" if verdict.uncertain else ""),
        )
        await db.commit()

    # 取证通过：该点手里的签字卡原地更新成「已签字（时间）」（验收第 3 条），
    # 更新不了只记日志；上岗证卡不在此列（走终审联动）
    await _mark_sign_card_captured(session_factory, stored)
    if stored.level_code == SIGN_LEVEL_WORK_CERT:
        await _after_work_cert(session_factory, client, stored, fields, moment)
        return "work_cert"
    if await _complete_level_if_both_captured(session_factory, client, stored, moment):
        return "completed"
    await _maybe_issue_final_after_recapture(session_factory, client, stored, moment)
    return "captured"


async def _mark_sign_card_captured(
    session_factory: SessionFactory, stored: SignRecord
) -> None:
    """该点手里最新的已发卡原地更新成「已签字」，按钮消失。

    培训签字卡与上岗证卡都更新（M5 顺手修 4；上岗证卡此前只在终审联动里动）。
    更新不了（没配凭证、卡片过期）只记日志，不影响取证推进。
    """
    from app.modules.safety.constants import CARD_SIGN, CARD_WORK_CERT, DELIVERY_SENT
    from app.modules.safety.service import action_support
    from app.modules.safety.service.card_builder import (
        sign_card_captured_for,
        work_cert_card_captured_for,
    )
    from app.modules.safety.service.outbox import sign_card_key

    is_work_cert = stored.level_code == SIGN_LEVEL_WORK_CERT
    card_type = CARD_WORK_CERT if is_work_cert else CARD_SIGN
    prefix = None if is_work_cert else sign_card_key(
        stored.archive_id, stored.level_code, stored.sign_role
    )
    async with session_factory() as db:
        copies = [
            card
            for card in await repository.list_card_deliveries(db, stored.archive_id)
            if card.card_type == card_type
            and card.status == DELIVERY_SENT
            and card.message_id
            and (
                prefix is None
                or card.dedupe_key == prefix
                or card.dedupe_key.startswith(prefix + ":")
            )
        ]
        archive = await repository.get_archive(db, stored.archive_id)
    if not copies or archive is None:
        return
    latest = max(copies, key=lambda card: (card.sent_at or _TIME_FLOOR, card.created_at))
    message_id = latest.message_id
    if not message_id:
        return
    signed_at_text = (
        stored.signed_at.astimezone(APP_TZ).strftime("%Y-%m-%d %H:%M")
        if stored.signed_at
        else ""
    )
    if is_work_cert:
        view = work_cert_card_captured_for(latest, archive, signed_at_text=signed_at_text)
    else:
        view = sign_card_captured_for(latest, archive, signed_at_text=signed_at_text)
    try:
        await action_support.open_card_client().update_card(message_id, view)
    except AppException as exc:
        logger.info("safety 没有卡片凭证，签字卡原地更新不了：%s", exc.message)
    except Exception as exc:  # noqa: BLE001 — 更新不了只记日志（验收第 3 条口径）
        logger.warning("safety 签字卡原地更新失败：%s", exc)


async def _mark_mismatched(
    session_factory: SessionFactory,
    record: SignRecord,
    *,
    reason: str,
    modifier_name: str,
    file_token: str,
    storage_key_of_mismatch: str,
    at: datetime,
) -> str:
    """修改人不是应签人／行内容被改：平台不动这一行，标异常待安环科处理。"""
    async with session_factory() as db:
        stored = await repository.get_sign_record_by_id(db, record.id)
        if stored is None:
            return "error"
        previous = stored.status
        changed = previous != SIGN_MISMATCHED
        stored.status = SIGN_MISMATCHED
        stored.error = reason
        # 现场留证：先存的图挂到记录上（拍板③），恢复/复核都看得到
        stored.storage_key = storage_key_of_mismatch
        # 同签名护栏：记下这次的 file_token，下一轮不再重复下载与校验（重签是新 token）
        stored.file_token = file_token
        archive = await repository.get_archive(db, stored.archive_id)
        if archive is not None:
            old = archive.issues or []
            issues = refresh_issue(
                old,
                [Issue.SIGN_MISMATCHED],
                Issue.SIGN_MISMATCHED,
                sign_issue_field(stored.level_code, stored.sign_role),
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
                    reason="签字与应签人不一致",
                )
            touch_transit(archive, at)
        if changed:
            await record_change(
                db,
                archive_id=stored.archive_id,
                entity=ENTITY_SIGN_RECORD,
                entity_id=str(stored.id),
                field_name="status",
                old_value=previous,
                new_value=SIGN_MISMATCHED,
                operator=Operator.system(),
                reason=reason + (f"（修改人 {modifier_name}）" if modifier_name else ""),
            )
        await db.commit()
        if not changed:
            return "unchanged_mismatch"  # 还是那个不一致：不重复计数、不算进展
        logger.warning(
            "safety 签字不一致（档案 %s，签字点 %s/%s）：%s",
            stored.archive_id,
            stored.level_code,
            stored.sign_role,
            reason,
        )
        return "mismatched"


async def _reject_typed(
    session_factory: SessionFactory,
    client: BitableClient,
    settings: SafetySettings,
    record: SignRecord,
    *,
    file_token: str,
    modifier_id: str,
    updated_ms: Any,
    storage_key: str,
    sha: str,
    verdict: Any,
    at: datetime,
) -> str:
    """判为输入签字：清签名 → 留图（退回记录）→ 记退回 → 回待签 → 发退回卡。

    先清远端、清成功才落库记账（护栏才认这条签名）——清除失败时下一轮原样重试，
    不会因为护栏提前落库而死锁。连续退回到上限：标异常、发待补正卡（08 卡的
    触发会扫到它），不再发退回卡。
    """
    reason = "判定为输入签字（印刷体），平台已清除，请本人手写重签"
    try:
        await client.update_record_fields(
            settings.bitable_app_token,
            settings.bitable_table_ids.get("sign") or "",
            record.bitable_record_id or "",
            {"签字": None},
            action="清除输入签字",
        )
    except FeishuError as exc:
        if exc.code is None:
            return "breaker"
        return await _record_clear_failure(
            session_factory,
            record,
            exc,
            file_token=file_token,
            modifier_id=modifier_id,
            signed_at=_ms_to_datetime(updated_ms),
        )
    limit_reached = False
    async with session_factory() as db:
        stored = await repository.get_sign_record_by_id(db, record.id)
        if stored is None:
            return "error"
        db.add(
            SignatureReturn(
                sign_record_id=stored.id,
                returned_at=at,
                reason=reason,
                removed_storage_key=storage_key,
                removed_sha256=sha,
                features=dict(verdict.features),
            )
        )
        stored.return_count += 1
        stored.last_returned_at = at
        stored.file_token = file_token
        stored.storage_key = None  # 正式签名图才算数；被清除的那张留在退回记录里
        stored.sha256 = None
        stored.file_size = None
        stored.status = SIGN_PENDING_SIGN
        stored.features = dict(verdict.features)
        stored.error = None  # 上一轮清除失败的记账清掉
        stored.attempts = 0  # 清成功：失败重试计数清零
        limit_reached = stored.return_count >= settings.sign_max_returns
        if limit_reached:
            archive = await repository.get_archive(db, stored.archive_id)
            if archive is not None:
                old = archive.issues or []
                issues = refresh_issue(
                    old,
                    [Issue.SIGN_TYPED_REJECTED],
                    Issue.SIGN_TYPED_REJECTED,
                    sign_issue_field(stored.level_code, stored.sign_role),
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
                        reason="输入签字连续退回达到上限",
                    )
        await record_change(
            db,
            archive_id=stored.archive_id,
            entity=ENTITY_SIGN_RECORD,
            entity_id=str(stored.id),
            field_name="return_count",
            old_value=stored.return_count - 1,
            new_value=stored.return_count,
            operator=Operator.system(),
            reason=reason,
        )
        await db.commit()
    if not limit_reached:
        async with session_factory() as db:
            await queue_sign_card(db, record.id, reason=reason)
            await db.commit()
    return "returned"


async def _record_analysis_failure(
    session_factory: SessionFactory,
    record: SignRecord,
    exc: Exception,
    *,
    file_token: str,
    modifier_id: str,
    signed_at: datetime | None,
    storage_key: str,
    sha: str,
) -> str:
    """签名图解码/分析失败（损坏、超限）：记账并记住这条签名，同轮其余点照常。

    护栏三要素（file_token、修改人、更新时间）都落库，下一轮不再重复下载；
    坏图留在平台存储里当证据（与不一致同口径）。本人重签是新 token，护栏
    自然失效、重新取证。
    """
    async with session_factory() as db:
        stored = await repository.get_sign_record_by_id(db, record.id)
        if stored is None:
            return "error"
        stored.error = f"签名图解码/分析失败：{exc}"
        stored.attempts += 1
        stored.file_token = file_token
        stored.signer_user_id = modifier_id
        stored.signed_at = signed_at
        stored.storage_key = storage_key
        stored.sha256 = sha
        # 挂档案异常（整改 #3）：坏图的点不能静默卡住——待补正卡只认档案异常，
        # 页面也只显示档案异常；本人重签取证通过时由 _clear_sign_issues 摘掉
        archive = await repository.get_archive(db, stored.archive_id)
        if archive is not None:
            old = archive.issues or []
            field = sign_issue_field(stored.level_code, stored.sign_role)
            issues = refresh_issue(
                old, [Issue.SIGN_IMAGE_UNREADABLE], Issue.SIGN_IMAGE_UNREADABLE, field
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
                    reason="签名图无法读取",
                )
        await db.commit()
    logger.warning(
        "safety 签名图分析失败（档案 %s，签字点 %s/%s）：%s",
        record.archive_id,
        record.level_code,
        record.sign_role,
        exc,
    )
    return "error"


async def _record_clear_failure(
    session_factory: SessionFactory,
    record: SignRecord,
    exc: FeishuError,
    *,
    file_token: str,
    modifier_id: str,
    signed_at: datetime | None,
) -> str:
    """清除输入签字失败：按失败记账、下一轮原样重试；重试用尽标异常并停住。

    不落护栏（同一条签名下一轮还会被判输入签字、再次尝试清除）；用尽时把
    这条签名记进护栏、标异常——待补正卡由 08 卡的触发扫到，安环科重置签字点
    （或本人手写重签，新 token 护栏失效）后恢复处理。
    """
    async with session_factory() as db:
        stored = await repository.get_sign_record_by_id(db, record.id)
        if stored is None:
            return "error"
        stored.error = f"清除输入签字失败：{exc}"
        stored.attempts += 1
        exhausted = stored.attempts >= SIGN_MAX_ATTEMPTS
        if exhausted:
            await _mark_typed_clear_exhausted(
                db, stored, file_token=file_token, modifier_id=modifier_id, signed_at=signed_at
            )
        await db.commit()
    logger.warning("safety 清除输入签字失败：%s", exc)
    return "error"


async def _mark_typed_clear_exhausted(
    db: AsyncSession,
    stored: SignRecord,
    *,
    file_token: str,
    modifier_id: str,
    signed_at: datetime | None,
) -> None:
    """清除重试用尽：标异常（留痕）＋记住这条签名（护栏三要素落库，不再每轮重试）。"""
    stored.file_token = file_token
    stored.signer_user_id = modifier_id
    stored.signed_at = signed_at
    archive = await repository.get_archive(db, stored.archive_id)
    if archive is None:
        return
    old = archive.issues or []
    field = sign_issue_field(stored.level_code, stored.sign_role)
    issues = refresh_issue(old, [Issue.SIGN_TYPED_REJECTED], Issue.SIGN_TYPED_REJECTED, field)
    if issues == old:
        return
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
        reason="输入签字清除失败，重试用尽",
    )


async def _record_capture_error(
    session_factory: SessionFactory, record: SignRecord, exc: FeishuError
) -> str:
    async with session_factory() as db:
        stored = await repository.get_sign_record_by_id(db, record.id)
        if stored is not None:
            stored.error = str(exc)
            await db.commit()
    logger.warning("safety 签字取证失败：%s", exc)
    return "error"


async def _clear_sign_issues(
    db: AsyncSession, archive: TrainingArchive, stored: SignRecord, *, at: datetime
) -> None:
    """取证通过：摘掉这个签字点上的异常标记（不一致/退回上限/坏图）。"""
    old = archive.issues or []
    field = sign_issue_field(stored.level_code, stored.sign_role)
    issues = [
        issue
        for issue in old
        if not (
            issue.get("code")
            in (
                Issue.SIGN_MISMATCHED.value,
                Issue.SIGN_TYPED_REJECTED.value,
                Issue.SIGN_IMAGE_UNREADABLE.value,
            )
            and issue.get("field") == field
        )
    ]
    if issues == old:
        return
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
        reason="签字取证通过",
    )


async def _complete_level_if_both_captured(
    session_factory: SessionFactory,
    client: BitableClient | None,
    stored: SignRecord,
    at: datetime,
) -> bool:
    """本级两个签字点都取证：级次「已完成」（完成日＝后签那天）、放行下一级。"""
    async with session_factory() as db:
        archive = await repository.get_archive(db, stored.archive_id)
        if archive is None:
            return False
        records = await repository.list_sign_records(
            db, stored.archive_id, level_code=stored.level_code
        )
        live = [r for r in records if r.status != SIGN_VOIDED]  # 作废的旧记录不算数
        if not live or any(r.status != SIGN_CAPTURED for r in live):
            return False
        levels = await repository.list_level_progress(db, stored.archive_id)
        row = next((r for r in levels if r.level_code == stored.level_code), None)
        if row is None or row.level_status == LEVEL_COMPLETED:
            return False
        signed_dates = [r.signed_at for r in live if r.signed_at is not None]
        completion = max(signed_dates) if signed_dates else at
        await complete_signed_level(
            db,
            archive=archive,
            row=row,
            levels=levels,
            at=completion,
            client=client,
            session_factory=session_factory,
        )
        await db.commit()
        return True


async def _watch_captured_work_certs(
    session_factory: SessionFactory,
    client: BitableClient,
    settings: SafetySettings,
    stats: CaptureStats,
) -> None:
    """上岗证点取证后的只读监控（第零节第 11 条）：批准上岗日期变了跟档案同步并留痕，
    修改人不是部门经理标「不一致」。已归档的档案不在监控清单里（入档即固定）。"""
    sign_table = settings.bitable_table_ids.get("sign") or ""
    async with session_factory() as db:
        records = await repository.list_captured_work_cert_records(db, limit=50)
    for record in records:
        if record.bitable_record_id is None:
            continue
        try:
            row = await client.get_record(
                settings.bitable_app_token, sign_table, record.bitable_record_id
            )
        except FeishuError as exc:
            logger.warning("safety 上岗证盯行读取失败（档案 %s）：%s", record.archive_id, exc)
            continue
        fields = row.get("fields") or {}
        modifier_id, modifier_name = _modifier_of(fields)
        async with session_factory() as db:
            stored = await repository.get_sign_record_by_id(db, record.id)
            archive = await repository.get_archive(db, record.archive_id)
            if stored is None or archive is None or stored.status != SIGN_CAPTURED:
                continue
            approved = _ms_to_datetime(fields.get("批准上岗日期"))
            if approved is not None and approved.date() != archive.approved_work_date:
                old_date = archive.approved_work_date
                archive.approved_work_date = approved.date()
                await record_change(
                    db,
                    archive_id=archive.id,
                    entity=ENTITY_ARCHIVE,
                    entity_id=str(archive.id),
                    field_name="approved_work_date",
                    old_value=old_date.isoformat() if old_date else None,
                    new_value=approved.date().isoformat(),
                    operator=Operator.system(),
                    reason="部门经理在签字记录上更新了批准上岗日期",
                )
                touch_transit(archive, now())
                stats.watch_date_updates += 1
            await db.commit()
        if modifier_id and modifier_id != (stored.signer_user_id or ""):
            outcome = await _mark_mismatched(
                session_factory,
                stored,
                reason=(
                    f"上岗证盯行：修改人不是应签人"
                    f"（应签 {stored.signer_user_id or '未设置'}，实际 {modifier_id}）"
                ),
                modifier_name=modifier_name,
                file_token=stored.file_token or "",
                storage_key_of_mismatch=stored.storage_key or "",
                at=now(),
            )
            if outcome == "mismatched":
                stats.watch_mismatches += 1


async def _try_issue_final(
    db: AsyncSession,
    session_factory: SessionFactory | None,
    client: BitableClient | None,
    archive: TrainingArchive,
    *,
    at: datetime,
) -> bool:
    """终审卡发放的唯一入口（首张与升版重发）：先复核六个培训签字点，全一致才发。

    复核发现问题的点标「不一致」＋异常（待补正卡由触发扫到），终审卡扣发；
    复核遇到飞书读失败不算问题——本轮不发、不标异常，下一轮从
    `_retry_pending_final_cards` 补跑（整改 #2）。本人重签取证通过后，复核会
    再走一遍、通过即发。client 缺席时跳过复核照发（尽力而为，日志说明）。
    归档之后没有发放路径（入档即固定）。
    """
    settings = await load_settings(db)
    if client is not None and session_factory is not None:
        problems, read_failed = await _recheck_six_points(
            session_factory, client, settings, archive
        )
        if problems:
            logger.warning(
                "safety 终审前复核未通过，终审卡暂不发（档案 %s）：%s",
                archive.id,
                "；".join(problems),
            )
            return False
        if read_failed:
            logger.info(
                "safety 终审前复核遇到签字表读取失败，本轮不发终审卡、下一轮重试（档案 %s）",
                archive.id,
            )
            return False
    else:
        logger.info("safety 没有可用的签字表客户端，终审前复核跳过（档案 %s）", archive.id)
    levels = await repository.list_level_progress(db, archive.id)
    records = await repository.list_sign_records(db, archive.id)
    levels_line = "、".join(
        f"{LEVEL_NAMES[level]}{row.level_status}"
        for level in Level
        for row in [next((r for r in levels if r.level_code == level.value), None)]
        if row is not None
    )
    signs_line = (
        f"{sum(1 for r in records if r.status == SIGN_CAPTURED)}/{len(records)} 已取证"
    )
    issues_lines = [
        f"{issue.get('message')}（{issue.get('field') or '整体'}）"
        for issue in archive.issues or []
    ]
    from app.modules.safety.service.correction_cards import office_recipient

    recipient = await office_recipient(db, settings, session_factory=session_factory)
    final_count = sum(
        1 for card in await repository.list_card_deliveries(db, archive.id)
        if card.card_type == CARD_FINAL
    )
    await enqueue_card(
        db,
        archive_id=archive.id,
        card_type=CARD_FINAL,
        audience=AUDIENCE_SAFETY_OFFICE,
        dedupe_key=final_key(archive.id, final_count + 1),
        payload={
            "levels_line": levels_line,
            "signs_line": signs_line,
            "issues_lines": issues_lines,
            "recipient": recipient or "",
        },
    )
    return True


async def _recheck_six_points(
    session_factory: SessionFactory,
    client: BitableClient,
    settings: SafetySettings,
    archive: TrainingArchive,
) -> tuple[list[str], bool]:
    """发终审卡前逐条复核六个培训签字点：签名图、修改人、最后更新时间与存证一致。

    不一致的点标「不一致」＋异常并计入问题；还没取证的点也拦。返回
    （问题清单，是否有读取失败）：读失败与不一致分开——读失败不标异常、
    不留痕，本轮由调用方扣发，下一轮重试（整改 #2）。存量档案没有签字
    记录的点无行可读，跳过（入档即固定）。
    """
    problems: list[str] = []
    read_failed = False
    async with session_factory() as db:
        records = await repository.list_sign_records(db, archive.id)
    sign_table = settings.bitable_table_ids.get("sign") or ""
    for record in records:
        if record.level_code == SIGN_LEVEL_WORK_CERT or record.status == SIGN_VOIDED:
            continue
        label = f"{record.level_code}/{record.sign_role}"
        if record.status != SIGN_CAPTURED or not record.bitable_record_id:
            problems.append(f"{label}：签字点还没取证完成")
            continue
        try:
            row = await client.get_record(
                settings.bitable_app_token, sign_table, record.bitable_record_id
            )
        except FeishuError as exc:
            # 读失败≠不一致：飞书抖一下不该把档案钉死在待终审，下一轮重试
            read_failed = True
            logger.warning(
                "safety 终审前复核读取失败（档案 %s，%s）：%s", archive.id, label, exc
            )
            continue
        fields = row.get("fields") or {}
        attachments = fields.get("签字")
        attachment = attachments[0] if isinstance(attachments, list) and attachments and isinstance(attachments[0], dict) else {}
        token = str(attachment.get("file_token") or "")
        modifier_id, _modifier_name = _modifier_of(fields)
        updated = _ms_to_datetime(fields.get("最后更新时间"))
        problem: str | None = None
        if token != (record.file_token or ""):
            problem = "签名与存证不一致（签名被换过）"
        elif modifier_id and modifier_id != (record.signer_user_id or ""):
            problem = (
                f"修改人不是签字人"
                f"（存证 {record.signer_user_id or '未设置'}，实际 {modifier_id}）"
            )
        elif updated is not None and updated != record.signed_at:
            problem = "最后更新时间与存证不一致"
        if problem is not None:
            problems.append(f"{label}：{problem}")
            await _mark_mismatched(
                session_factory,
                record,
                reason=f"终审前复核：{problem}",
                modifier_name="",
                file_token=token,
                storage_key_of_mismatch=record.storage_key or "",
                at=now(),
            )
    return problems, read_failed


async def _retry_pending_final_cards(
    session_factory: SessionFactory,
    client: BitableClient,
    settings: SafetySettings,
    stats: CaptureStats,
) -> None:
    """终审卡从没排出去过的档案每轮补跑一次发放（整改 #2）。

    上岗证取证那一刻复核遇到飞书读失败被扣发的，档案会停在待终审——三个
    原有触发点（更正重签、重签取证、上岗证取证）都不会再走到。这里每轮
    重跑 `_try_issue_final`：去重键按已发张数排、出口表有唯一索引，不会
    多发；读飞书的量可控，只有真卡住的档案才读六行。
    """
    async with session_factory() as db:
        archives = await repository.list_archives_awaiting_final(db, limit=50)
    for archive in archives:
        # 单档案异常隔离（审查 P2）：一份坏数据不该炸掉整轮取证
        try:
            async with session_factory() as db:
                stored = await repository.get_archive(db, archive.id)
                if stored is None or stored.overall_status != STATUS_PENDING_WORK_CERT:
                    continue
                issued = await _try_issue_final(db, session_factory, client, stored, at=now())
                await db.commit()
        except Exception as exc:  # noqa: BLE001 — 单份失败记日志，继续下一份
            logger.warning(
                "safety 终审卡补发失败，下一轮再试（档案 %s）：%s", archive.id, exc, exc_info=exc
            )
            continue
        if issued:
            stats.final_retries += 1
            logger.info("safety 终审卡补发成功（档案 %s）", archive.id)


async def _maybe_issue_final_after_recapture(
    session_factory: SessionFactory,
    client: BitableClient | None,
    stored: SignRecord,
    at: datetime,
) -> None:
    """非上岗证点重签取证后、总状态已在「待签上岗证」：复核后（重）发终审卡。

    终审前复核扣发过的，本人重签恢复从这里拿回首张；已发过的升版重排。
    正常推进不走这里——级次完成的走 complete_signed_level，上岗证的走 _after_work_cert。
    """
    if stored.level_code == SIGN_LEVEL_WORK_CERT:
        return
    async with session_factory() as db:
        archive = await repository.get_archive(db, stored.archive_id)
        if archive is None or archive.overall_status != STATUS_PENDING_WORK_CERT:
            return
        await _try_issue_final(db, session_factory, client, archive, at=at)
        await db.commit()


async def _after_work_cert(
    session_factory: SessionFactory,
    client: BitableClient | None,
    stored: SignRecord,
    fields: dict[str, Any],
    at: datetime,
) -> None:
    """上岗证点取证：读批准上岗日期（空＝签字日）写档案，复核六点后发终审卡。"""
    async with session_factory() as db:
        archive = await repository.get_archive(db, stored.archive_id)
        if archive is None:
            return
        approved = _ms_to_datetime(fields.get("批准上岗日期"))
        approved_date = approved.date() if approved else (stored.signed_at or at).date()
        old_date = archive.approved_work_date
        archive.approved_work_date = approved_date
        await record_change(
            db,
            archive_id=archive.id,
            entity=ENTITY_ARCHIVE,
            entity_id=str(archive.id),
            field_name="approved_work_date",
            old_value=old_date.isoformat() if old_date else None,
            new_value=approved_date.isoformat(),
            operator=Operator.system(),
            reason="上岗证签字取证通过",
        )
        touch_transit(archive, at)
        await _try_issue_final(db, session_factory, client, archive, at=at)
        await db.commit()
