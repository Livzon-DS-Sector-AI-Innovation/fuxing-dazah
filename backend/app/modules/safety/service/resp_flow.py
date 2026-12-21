"""责任书建行调度（safety-resp）：待建行的签署记录 → 传附件 → 建行 → 授权 → 排签署卡。

照 sign_flow.build_sign_rows 的模式：轮询待推进的记录，逐批做四步，顺序不可倒
（卡上的深链要跳到已建好、已授权的行）；一步失败留在原状态带 error，下一轮重入，
不重复建行、不重复排卡。采集端是独立 Base「责任书签署」的签字表：平台只建行
不回写，附件在建行 payload 里一并写入（设计文档 §4 铁律）。

每条记录的几个动作往往要进出本函数多次才能走完（授权没就绪时先等一等），
所以扫描条件同时覆盖「还没建行的」与「已建行、待签但还没排过卡的」。
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import Select, and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppException
from app.core.file_storage import read_object
from app.modules.safety.constants import (
    ACCESS_MAX_ATTEMPTS,
    AUDIENCE_EMPLOYEE,
    CARD_RESP_SIGN,
    RESP_FIELD_ATTACHMENT,
    RESP_FIELD_DEPARTMENT,
    RESP_FIELD_NAME,
    RESP_FIELD_RESP_NO,
    RESP_FIELD_SIGNER,
    RESP_FIELD_TEMPLATE_VERSION,
    RESP_FIELD_YEAR,
    RESP_STATUS_PENDING_SIGN,
    RESP_STATUS_ROW_PENDING,
    RESP_STATUS_VOIDED,
)
from app.modules.safety.feishu.bitable_client import BitableClient, open_bitable
from app.modules.safety.feishu.client import FeishuError
from app.modules.safety.models import RespSignature, RespTask, RespTemplate
from app.modules.safety.service import resp_access
from app.modules.safety.service.config import SafetySettings, load_settings
from app.modules.safety.service.outbox import enqueue_card, resp_sign_card_key
from app.modules.safety.service.transit_sync import SessionFactory

logger = logging.getLogger(__name__)

Clock = Callable[[], datetime]
Sleeper = Callable[[float], Awaitable[None]]

#: 建行/授权的重试上限（口径同授权：建行与授权共用这一个计数）
RESP_MAX_ATTEMPTS = ACCESS_MAX_ATTEMPTS

#: 一次 batch_create 最多建多少行（照 batch_create 实测的批量上限）
RESP_CREATE_BATCH_SIZE = 60

#: 逐条外呼之间的间隔（秒）；与取证轮同款节奏
RESP_ROW_INTERVAL_SECONDS = 0.21

#: 总开关关着时的跳过原因
RESP_DISABLED_REASON = "责任书签发开关未打开"

#: 责任书 Base 没做 bootstrap 时的跳过原因
RESP_NOT_READY_REASON = "责任书签字表未初始化"


async def _sleep(seconds: float) -> None:
    await asyncio.sleep(seconds)


@dataclass(slots=True)
class RespBuildStats:
    """一轮建行调度的统计。"""

    rows_built: int = 0
    cards_queued: int = 0
    failed: int = 0
    exhausted: int = 0
    void_rows_deleted: int = 0
    breaker_tripped: bool = False
    skipped_reason: str = ""

    def as_dict(self) -> dict[str, object]:
        return {
            "rows_built": self.rows_built,
            "cards_queued": self.cards_queued,
            "failed": self.failed,
            "exhausted": self.exhausted,
            "void_rows_deleted": self.void_rows_deleted,
            "breaker_tripped": self.breaker_tripped,
            "skipped_reason": self.skipped_reason,
        }


@dataclass(slots=True)
class _PreparedRow:
    """准备建行的一条：签字表一行的字段值（编号/应签人/姓名/部门/年度/模板版本/附件）。"""

    signature_id: uuid.UUID
    fields: dict[str, object]
    file_token: str


def _pending_stmt(max_attempts: int, limit: int) -> Select[tuple[RespSignature]]:
    """待推进的签署记录：还没建行的；或已建行、待签但还没排过卡的（按创建顺序）。

    指向已删任务的孤儿记录不进批次——它们永远建不出来，只会占名额。
    """
    alive_tasks = select(RespTask.id).where(RespTask.is_deleted.is_(False))
    return (
        select(RespSignature)
        .where(
            RespSignature.is_deleted.is_(False),
            RespSignature.attempts < max_attempts,
            RespSignature.task_id.in_(alive_tasks),
            or_(
                RespSignature.status == RESP_STATUS_ROW_PENDING,
                and_(
                    RespSignature.status == RESP_STATUS_PENDING_SIGN,
                    RespSignature.bitable_record_id.is_not(None),
                    RespSignature.card_edition == 0,
                ),
            ),
        )
        .order_by(RespSignature.created_at)
        .limit(limit)
    )


async def _cleanup_void_rows(
    session_factory: SessionFactory,
    client: BitableClient,
    settings: SafetySettings,
    stats: RespBuildStats,
    *,
    limit: int = 50,
) -> None:
    """作废记录的飞书行清理：删行后清 record_id，工人旧卡深链落空自然失效。

    每轮限量；单条失败留 error 下轮再试（删除是幂等的：行不在了飞书侧按
    404/不存在处理，重试无害）。
    """
    async with session_factory() as db:
        voided = list(
            (
                await db.scalars(
                    select(RespSignature)
                    .where(
                        RespSignature.status == RESP_STATUS_VOIDED,
                        RespSignature.bitable_record_id.is_not(None),
                        RespSignature.is_deleted.is_(False),
                    )
                    .order_by(RespSignature.updated_at)
                    .limit(limit)
                )
            ).all()
        )
        for record in voided:
            try:
                await client.delete_record(
                    settings.resp_base_app_token,
                    settings.resp_table_id,
                    record.bitable_record_id or "",
                )
            except Exception as exc:  # noqa: BLE001 — 单条失败留档下轮再试
                logger.warning(
                    "safety 责任书作废行删除失败（%s）：%s", record.resp_no, exc
                )
                record.error = f"作废行删除失败：{exc}"
                continue
            record.bitable_record_id = None
            stats.void_rows_deleted += 1
        if voided:
            await db.flush()


async def build_resp_rows(
    session_factory: SessionFactory,
    client: BitableClient | None = None,
    settings: SafetySettings | None = None,
    *,
    clock: Clock | None = None,
    sleeper: Sleeper | None = None,
    limit: int = RESP_CREATE_BATCH_SIZE,
) -> RespBuildStats:
    """调度步：传附件 → 建行 → 授权 → 排签署卡，顺序不可倒。

    resp_enabled 关着整步空转；Base 没做 bootstrap、或凭证缺失时整步跳过（不外呼），
    下一轮再看。clock 是本步骤的时钟注入点（与建签字行/取证轮同款约定）。
    """
    stats = RespBuildStats()
    if settings is None:
        async with session_factory() as db:
            settings = await load_settings(db)
    assert settings is not None
    if not settings.resp_enabled:
        stats.skipped_reason = RESP_DISABLED_REASON
        return stats
    if not settings.resp_base_app_token or not settings.resp_table_id:
        stats.skipped_reason = RESP_NOT_READY_REASON
        return stats
    if client is None:
        try:
            client = open_bitable()
        except AppException as exc:
            stats.skipped_reason = exc.message
            return stats
    do_sleep = sleeper or _sleep
    await _cleanup_void_rows(session_factory, client, settings, stats)
    while True:
        async with session_factory() as db:
            pending = list(
                (await db.execute(_pending_stmt(RESP_MAX_ATTEMPTS, limit))).scalars()
            )
        if not pending:
            return stats
        building_ids = {
            row.id
            for row in pending
            if row.status == RESP_STATUS_ROW_PENDING and row.bitable_record_id is None
        }
        to_build = [row for row in pending if row.id in building_ids]
        to_grant = [row for row in pending if row.id not in building_ids]
        progressed = False
        for start in range(0, len(to_build), RESP_CREATE_BATCH_SIZE):
            batch_progressed = await _build_batch(
                session_factory,
                client,
                settings,
                to_build[start : start + RESP_CREATE_BATCH_SIZE],
                stats,
                do_sleep,
            )
            if batch_progressed:
                progressed = True
            else:
                break  # 这一批毫无进展（都失败或熔断）：再扫也是原地打转
        for row in to_grant:
            outcome = await _grant_and_queue(session_factory, client, settings, row.id)
            if outcome == "breaker":
                stats.breaker_tripped = True
                logger.warning("safety 责任书授权熔断，本轮停止")
                return stats
            if _absorb(stats, outcome):
                progressed = True
            await do_sleep(RESP_ROW_INTERVAL_SECONDS)
        if not progressed:
            return stats


def _absorb(stats: RespBuildStats, outcome: str) -> bool:
    """把一条记录的推进结果记进统计；有进展（建了行/排了卡）返回 True。"""
    if outcome == "row_built":
        stats.rows_built += 1
        return True
    if outcome == "queued":
        stats.cards_queued += 1
        return True
    if outcome == "failed":
        stats.failed += 1
    elif outcome == "exhausted":
        stats.exhausted += 1
    return False


# ── ①②③ 读模板、传附件、建行 ──


async def _build_batch(
    session_factory: SessionFactory,
    client: BitableClient,
    settings: SafetySettings,
    batch: list[RespSignature],
    stats: RespBuildStats,
    do_sleep: Sleeper,
) -> bool:
    """一批（≤RESP_CREATE_BATCH_SIZE）记录的传附件→建行→授权→排卡。返回有没有进展。

    传附件逐条做（模板文件与哈希校验是记录级的，一条失败只记账在那条上）；
    建行一次 batch_create 写全部平台侧字段；行建好的记录接着逐条授权、排卡。
    """
    progressed = False
    prepared: list[_PreparedRow] = []
    for record in batch:
        outcome, row = await _prepare_row(session_factory, client, settings, record.id)
        if row is not None:
            prepared.append(row)
            await do_sleep(RESP_ROW_INTERVAL_SECONDS)
        elif outcome == "breaker":
            stats.breaker_tripped = True
            logger.warning("safety 责任书附件上传熔断，本轮停止")
            return progressed
        else:
            if _absorb(stats, outcome):
                progressed = True
    if not prepared:
        return progressed
    outcome, built = await _create_rows(session_factory, client, settings, prepared)
    if outcome == "breaker":
        stats.breaker_tripped = True
        logger.warning("safety 责任书建行熔断，本轮停止")
        return progressed
    for signature_id in built:
        stats.rows_built += 1
        progressed = True
        grant_outcome = await _grant_and_queue(session_factory, client, settings, signature_id)
        if grant_outcome == "breaker":
            stats.breaker_tripped = True
            logger.warning("safety 责任书授权熔断，本轮停止")
            return progressed
        if _absorb(stats, grant_outcome):
            progressed = True
        await do_sleep(RESP_ROW_INTERVAL_SECONDS)
    return progressed


async def _prepare_row(
    session_factory: SessionFactory,
    client: BitableClient,
    settings: SafetySettings,
    signature_id: uuid.UUID,
) -> tuple[str, _PreparedRow | None]:
    """一条记录的①读模板（含哈希校验）与②传附件。返回 (结果, 准备好的行)。

    结果为 prepared 时才带第二个值；failed/exhausted 已把出错信息记在记录上
    （留在原状态，下一轮重试），breaker 是传输类失败（不烧次数，整轮停止）。
    """
    failure = ""
    pdf = b""
    template: RespTemplate | None = None
    year = 0
    signature: RespSignature | None = None
    async with session_factory() as db:
        signature = await db.get(RespSignature, signature_id)
        if signature is None or signature.is_deleted:
            return "skipped", None
        if signature.status != RESP_STATUS_ROW_PENDING or signature.bitable_record_id:
            return "skipped", None  # 已推进（多半是别的轮次建的行）：交给授权段
        task = await db.get(RespTask, signature.task_id)
        if task is not None and not task.is_deleted:
            template = await db.get(RespTemplate, task.template_id)
            year = task.year
        if template is None or template.is_deleted:
            failure = "任务或模板不在了，建不了行"
        else:
            stored = read_object("safety", template.storage_key)
            if stored is None:
                failure = f"模板文件读取失败：{template.storage_key}"
            else:
                pdf = stored[0]
                sha = hashlib.sha256(pdf).hexdigest()
                if sha != template.sha256:
                    failure = "模板文件哈希与登记值不一致，先核对模板再重试"
                elif signature.attachment_sha256 and sha != signature.attachment_sha256:
                    failure = "模板文件哈希与记录快照不一致，先核对模板再重试"
    if failure:
        return await _record_build_error(session_factory, signature_id, failure), None
    assert signature is not None and template is not None
    try:
        file_token = await client.upload_media(
            settings.resp_base_app_token,
            file_name=f"{template.name}-v{template.version}.pdf",
            data=pdf,
        )
    except FeishuError as exc:
        if exc.code is None:
            # 传输类失败：出错信息留下、不烧次数，整轮停止（下一轮原样重试）
            await _record_build_error(session_factory, signature_id, str(exc), count_attempt=False)
            return "breaker", None
        return await _record_build_error(session_factory, signature_id, str(exc)), None
    fields: dict[str, object] = {
        RESP_FIELD_RESP_NO: signature.resp_no,
        RESP_FIELD_SIGNER: [{"id": signature.feishu_user_id}],
        RESP_FIELD_NAME: signature.employee_name,
        RESP_FIELD_DEPARTMENT: signature.department,
        RESP_FIELD_YEAR: str(year),
        RESP_FIELD_TEMPLATE_VERSION: f"{template.name} v{template.version}",
        RESP_FIELD_ATTACHMENT: [{"file_token": file_token}],
    }
    return "prepared", _PreparedRow(
        signature_id=signature_id, fields=fields, file_token=file_token
    )


async def _create_rows(
    session_factory: SessionFactory,
    client: BitableClient,
    settings: SafetySettings,
    prepared: list[_PreparedRow],
) -> tuple[str, list[uuid.UUID]]:
    """③一次 batch_create 建行（≤RESP_CREATE_BATCH_SIZE 行），回填 record_id/token 并推进到「待签」。

    返回 (结果, 建行成功的记录 id 列表)。整批失败时逐条记错、不炸轮；
    传输类失败熔断（不烧次数，下一轮原样重试）。
    """
    try:
        created = await client.batch_create_records(
            settings.resp_base_app_token,
            settings.resp_table_id,
            [row.fields for row in prepared],
            user_id_type="user_id",
        )
    except FeishuError as exc:
        transport = exc.code is None
        for row in prepared:
            await _record_build_error(
                session_factory, row.signature_id, str(exc), count_attempt=not transport
            )
        return ("breaker" if transport else "failed"), []
    built: list[uuid.UUID] = []
    for row, record in zip(prepared, created):
        record_id = str((record or {}).get("record_id") or "")
        if not record_id:
            await _record_build_error(session_factory, row.signature_id, "建行响应里没有 record_id")
            continue
        await _record_row_built(session_factory, row.signature_id, record_id, row.file_token)
        built.append(row.signature_id)
    for row in prepared[len(created) :]:
        await _record_build_error(session_factory, row.signature_id, "建行响应缺行，下一轮重试")
    return "created", built


async def _record_build_error(
    session_factory: SessionFactory,
    signature_id: uuid.UUID,
    message: str,
    *,
    count_attempt: bool = True,
) -> str:
    """记一次建行失败（留在原状态带 error，下一轮重试）；传输类失败不烧次数。"""
    async with session_factory() as db:
        signature = await db.get(RespSignature, signature_id)
        if signature is None or signature.is_deleted:
            return resp_access.FAILED
        signature.error = message
        outcome = resp_access.FAILED
        if count_attempt:
            signature.attempts += 1
            if signature.attempts >= RESP_MAX_ATTEMPTS:
                outcome = resp_access.EXHAUSTED
                logger.error("safety 责任书建行失败（已重试用尽）：%s", signature.resp_no)
        await db.commit()
        return outcome


async def _record_row_built(
    session_factory: SessionFactory,
    signature_id: uuid.UUID,
    record_id: str,
    file_token: str,
) -> None:
    """建行成功：回填行 id 与附件 token，推进到「待签」，清掉重试计数与出错信息。"""
    async with session_factory() as db:
        signature = await db.get(RespSignature, signature_id)
        if signature is None or signature.is_deleted:
            return
        signature.bitable_record_id = record_id
        signature.attachment_file_token = file_token
        signature.status = RESP_STATUS_PENDING_SIGN
        signature.attempts = 0
        signature.error = None
        await db.commit()


# ── ④ 授权、排卡 ──


async def _grant_and_queue(
    session_factory: SessionFactory,
    client: BitableClient,
    settings: SafetySettings,
    signature_id: uuid.UUID,
) -> str:
    """④授权成功后才排卡。返回 queued/failed/exhausted/skipped/breaker。

    没做责任书权限初始化时先等一等（不烧次数，初始化后的下一轮接着授）；
    授权早完成的（SKIPPED＝应签人已在「责任书签字人」角色里）也排卡。
    """
    async with session_factory() as db:
        signature = await db.get(RespSignature, signature_id)
        if signature is None or signature.is_deleted:
            return "skipped"
        if signature.status != RESP_STATUS_PENDING_SIGN or not signature.bitable_record_id:
            return "skipped"
        if not signature.feishu_user_id:
            # 数据问题：没有账号授权无从谈起，照业务失败记账（会用尽，等人工补账号）
            return await _record_build_error(
                session_factory, signature_id, "应签人没有飞书账号，授不了权"
            )
    if not settings.resp_signer_role_id or not settings.resp_base_app_token:
        return "skipped"  # 权限未初始化：授权环节没就绪
    grant = await resp_access.ensure_resp_signer_grant(
        session_factory, client, settings, signature_id
    )
    if grant in (resp_access.GRANTED, resp_access.SKIPPED):
        return await _queue_resp_card(session_factory, settings, signature_id)
    if grant == resp_access.EXHAUSTED:
        return "exhausted"
    if grant == resp_access.BREAKER:
        return "breaker"
    return "failed"


async def _queue_resp_card(
    session_factory: SessionFactory,
    settings: SafetySettings,
    signature_id: uuid.UUID,
) -> str:
    """给一条已建行、已授权的记录排签署卡；已有新版入队则不动（去重键防重发）。

    卡片参数在排卡时快照（任务名、姓名、部门、编号、模板版本），收件人在入队时
    就定好（签署卡与三级档案无关，archive_id 空）。函数自己提交事务。
    """
    async with session_factory() as db:
        signature = await db.get(RespSignature, signature_id)
        if signature is None or signature.is_deleted or not signature.bitable_record_id:
            await db.commit()
            return "skipped"
        queued = await queue_sign_card(db, signature)
        await db.commit()
        return "queued" if queued else "skipped"


async def queue_sign_card(db: AsyncSession, signature: RespSignature) -> bool:
    """给一条已建行的签署记录排签署卡（调用方会话，不提交事务）。

    去重键带 card_edition+1：首发、手动催签、每周催办同走这里，各升一版各发各的，
    重复入队（并发或同版次重跑）拿不到 created、不会刷屏。已授权的记录才排卡
    （card_edition≥1 的记录必然走完授权——建行轮「授权后才排卡」的顺序约束），
    行没建出来的（bitable_record_id 空）排不了深链卡。返回是否新入队。
    """
    if signature.is_deleted or not signature.bitable_record_id:
        return False
    task = await db.get(RespTask, signature.task_id)
    if task is None or task.is_deleted:
        return False
    template = await db.get(RespTemplate, task.template_id)
    template_label = (
        f"{template.name} v{task.template_version}"
        if template is not None and not template.is_deleted
        else f"v{task.template_version}"
    )
    payload: dict[str, object] = {
        "signature_id": str(signature.id),
        "record_id": signature.bitable_record_id,
        "task_title": task.title,
        "employee": signature.employee_name,
        "department": signature.department,
        "resp_no": signature.resp_no,
        "template_label": template_label,
    }
    edition = signature.card_edition + 1
    queued = await enqueue_card(
        db,
        archive_id=None,
        card_type=CARD_RESP_SIGN,
        audience=AUDIENCE_EMPLOYEE,
        dedupe_key=resp_sign_card_key(signature.id, edition),
        payload=payload,
        recipient_feishu_user_id=signature.feishu_user_id,
    )
    if queued.created:
        signature.card_edition = edition
    return queued.created
