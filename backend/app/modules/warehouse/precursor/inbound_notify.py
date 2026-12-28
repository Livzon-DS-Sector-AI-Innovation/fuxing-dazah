"""易制毒入库登记提醒：入库表的新记录七项填全、连续 2 分钟没有改动后，由仓储机器人私信通知人。

平台每 30 秒读一次入库表（运行参数里的坐标），和上一轮比对。权威数据在飞书表，平台只在
warehouse.precursor_inbound_watches 里记每条记录的提醒进度：

- 一条记录第一次出现时登记一行；服务上线那一刻已经在表里的记录直接记成「历史」，永不提醒
  （否则一上线就把几百条旧记录发出去）；
- 手工列的内容指纹变了，就当作这条记录刚被改过，「稳定起始时间」重新计时；
- 七项（备案证号/物料名称/级别/数量/单位/入库日期/供应商）都有值、内容已稳定满 2 分钟、
  还没提醒过 → 这一轮提醒。每条记录只提醒一次，之后再改不重复提醒；
- 没填全的记录（备案证号常常是当天新增、过几天才补）不作废，等多久都行：哪天补齐，
  就从补齐那一刻起算 2 分钟后提醒；
- 同一轮里有多条要提醒 → 合并成一张卡片（最多列 20 条），批量导入时不刷屏；
- 七项已填全、稳定超过 24 小时才轮到提醒的不再提醒（停机恢复后不补发旧消息）。

通知人取运行参数「易制毒入库登记通知人」（姓名/工号，逗号分隔），换成仓储应用作用域的
open_id 后经推送中心发出：推送日志里有记录，任务可在「推送任务」页整项停用。
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import time
from collections.abc import Awaitable, Callable, Collection, Iterable, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.time import APP_TZ
from app.modules.warehouse.models import WarehousePrecursorInboundWatch
from app.modules.warehouse.ops_config.runtime_store import runtime_store
from app.modules.warehouse.precursor.balance import fmt_qty
from app.modules.warehouse.precursor.errors import PrecursorConfigError
from app.modules.warehouse.precursor.feishu_reader import (
    KEY_NOTICE_NAMES,
    PrecursorFeishuReader,
    TableRef,
    resolve_coordinates,
)
from app.modules.warehouse.precursor.records import text_of, to_date, to_decimal
from app.modules.warehouse.precursor.sign_notify import BASE_URL, record_url

logger = logging.getLogger(__name__)

# 推送中心里的场景名（registry 的任务、events 的卡片渲染器都按它对应）
SCENE = "precursor_inbound_entry"
# 填全这七项才算一条完整的入库记录（列名以飞书入库表为准）
REQUIRED_FIELDS: tuple[str, ...] = (
    "备案证号", "物料名称", "级别", "数量", "单位", "入库日期", "供应商",
)
# 卡片上顺带列出来的列（有值才列）。「记录ID」列不列：那是工作流写进去的别的表的行 id
BATCH_NO_FIELD = "物料批号"
# 内容要稳定这么久才提醒
STABLE_SECONDS = 120
# 七项已填全、稳定太久（停机、断网）才轮到的不再补发；没填全的不受这个限制
EXPIRE_AFTER = timedelta(hours=24)
# 不参与「有没有改动」比对的列：公式列的值会随别的表变，附件的下载地址每次读都不一样，
# 关联列是别的表带出来的，创建人/时间/编号类列由飞书自己写——都不是有人在填这条记录
UNTRACKED_FIELD_TYPES: frozenset[int] = frozenset(
    {17, 18, 19, 20, 21, 1001, 1002, 1003, 1004, 1005}
)

STATUS_PENDING = "pending"
STATUS_SENT = "sent"
STATUS_SKIPPED_HISTORY = "skipped_history"
STATUS_EXPIRED = "expired"

FetchItems = Callable[[TableRef], Awaitable[list[dict[str, Any]]]]
FetchFieldMeta = Callable[[TableRef], Awaitable[list[dict[str, Any]]]]
ResolveTargets = Callable[[AsyncSession], Awaitable[tuple[str, ...]]]
ToOpenId = Callable[[AsyncSession, str], Awaitable[str]]
Push = Callable[
    [AsyncSession, dict[str, Any], tuple[str, ...], datetime], Awaitable[bool]
]

_NAME_SEPARATORS = re.compile(r"[,，、;；\s]+")

# 字段定义、通知人解析结果的进程内缓存（键 → (取到的时刻, 值)）
_tracked_cache: dict[tuple[str, str], tuple[float, tuple[str, ...]]] = {}
_targets_cache: dict[str, tuple[float, tuple[str, ...]]] = {}
_TRACKED_TTL_SECONDS = 3600.0
_TARGETS_TTL_SECONDS = 600.0
# 「没发出去」的原因最多 10 分钟提示一次，免得每 30 秒刷一行日志
_skip_note: list[tuple[float, str]] = []
_SKIP_NOTE_INTERVAL = 600.0


@dataclass
class Watch:
    """一条入库记录的提醒进度（和状态表一行对应）。"""

    record_id: str
    fingerprint: str
    stable_since: datetime
    status: str = STATUS_PENDING
    attempts: int = 0


@dataclass
class TickPlan:
    """一轮扫描的结论：要写回状态表的变化，和这一轮该提醒的记录（进度, 记录内容）。"""

    changed: list[Watch]
    ready: list[tuple[Watch, dict[str, Any]]]


def is_complete(fields: dict[str, Any]) -> bool:
    """七项是不是都填了（任何一项为空都算没填完）。"""
    return all(text_of(fields.get(name)) for name in REQUIRED_FIELDS)


def tracked_names(field_meta: Iterable[dict[str, Any]]) -> tuple[str, ...]:
    """飞书字段定义 → 参与「有没有改动」比对的列名（去掉公式/附件/关联/系统列）。"""
    return tuple(
        str(field["field_name"])
        for field in field_meta
        if field.get("field_name") and field.get("type") not in UNTRACKED_FIELD_TYPES
    )


def _canonical(value: Any) -> Any:
    """字段值 → 可稳定比较的形态（字典按键排序，列表保持顺序）。"""
    if isinstance(value, dict):
        return {
            str(key): _canonical(item)
            for key, item in sorted(value.items(), key=lambda pair: str(pair[0]))
        }
    if isinstance(value, (list, tuple)):
        return [_canonical(item) for item in value]
    return value


def fingerprint(fields: dict[str, Any], tracked: Collection[str]) -> str:
    """这条记录手工列的内容指纹：同一份内容指纹相同，任何一列变了指纹就变。

    ``tracked`` 为空（字段定义还没读到）时比对这一行的全部列，宁可多算改动也不漏算。
    """
    names = sorted(tracked) if tracked else sorted(fields)
    data = {name: _canonical(fields.get(name)) for name in names}
    return hashlib.sha1(
        json.dumps(
            data, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str
        ).encode("utf-8")
    ).hexdigest()


def plan_tick(
    items: Iterable[dict[str, Any]],
    existing: dict[str, Watch],
    tracked: Collection[str],
    now: datetime,
    *,
    stable_seconds: int = STABLE_SECONDS,
    expire_after: timedelta = EXPIRE_AFTER,
) -> TickPlan:
    """比对这一轮读到的记录和上一轮，定出哪些记录的状态变了、哪些这一轮该提醒。

    ``existing`` 是状态表里已有的进度（record_id → Watch），传入的 Watch 会被就地更新。
    状态表还是空的时候，表里已有的记录全部记成「历史」——那是服务上线前就在的。
    没填全的记录不作废：七项哪天补齐（算一次改动），就从那一刻起算 2 分钟后提醒。
    """
    first_run = not existing
    stable_after = timedelta(seconds=stable_seconds)
    changed: dict[str, Watch] = {}
    ready: list[tuple[Watch, dict[str, Any]]] = []
    for item in items:
        record_id = str(item.get("record_id") or "")
        fields = item.get("fields") or {}
        if not record_id:
            continue
        watch = existing.get(record_id)
        if watch is None:
            changed[record_id] = Watch(
                record_id=record_id,
                fingerprint=fingerprint(fields, tracked),
                stable_since=now,
                status=STATUS_SKIPPED_HISTORY if first_run else STATUS_PENDING,
            )
            continue
        complete = is_complete(fields)
        if watch.status == STATUS_EXPIRED and not complete:
            # 作废的记录如今没填全（含旧规则下「没填全放满 24 小时」被作废的）：回到等待，
            # 七项补齐算一次改动，从补齐那一刻重新计 2 分钟
            watch.status = STATUS_PENDING
            watch.fingerprint = fingerprint(fields, tracked)
            watch.stable_since = now
            changed[record_id] = watch
            continue
        if watch.status != STATUS_PENDING:
            continue  # 已经提醒过，或是不再提醒的记录
        current = fingerprint(fields, tracked)
        if current != watch.fingerprint:
            # 有人改了这条记录：重新开始计 2 分钟
            watch.fingerprint = current
            watch.stable_since = now
            changed[record_id] = watch
        age = now - watch.stable_since
        if complete and age >= expire_after:
            watch.status = STATUS_EXPIRED
            changed[record_id] = watch
        elif complete and age >= stable_after:
            ready.append((watch, fields))
    ready.sort(key=lambda pair: pair[0].stable_since)
    return TickPlan(changed=list(changed.values()), ready=ready)


def _date_text(value: Any) -> str:
    """入库日期：毫秒时间戳按北京时间成年月日，其它形态原样当文本。"""
    day = to_date(value)
    return day.isoformat() if day else text_of(value)


def _qty_text(value: Any) -> str:
    """数量：数值按易制毒的展示规则（最多 3 位小数、去掉多余的 0），不是数值的文本原样。"""
    number = to_decimal(value)
    return fmt_qty(number) if number is not None else text_of(value)


def build_payload(
    ready: Sequence[tuple[Watch, dict[str, Any]]], ref: TableRef
) -> dict[str, Any]:
    """这一轮要提醒的记录 → 卡片渲染要的数据（七项 + 批号 + 直达这条记录的链接）。"""
    table_url = f"{BASE_URL}/{ref.app_token}?table={ref.table_id}"
    records: list[dict[str, str]] = []
    for watch, fields in ready:
        record = {
            "name": text_of(fields.get("物料名称")),
            "cert": text_of(fields.get("备案证号")),
            "grade": text_of(fields.get("级别")),
            "qty": _qty_text(fields.get("数量")),
            "unit": text_of(fields.get("单位")),
            "date": _date_text(fields.get("入库日期")),
            "supplier": text_of(fields.get("供应商")),
            "batch_no": text_of(fields.get(BATCH_NO_FIELD)),
            "url": record_url(table_url, watch.record_id),
        }
        records.append(record)
    return {"records": records, "table_url": table_url}


def split_names(raw: str) -> tuple[str, ...]:
    """通知人文本 → 一个个姓名/工号（中英文逗号、顿号、分号、空白都算分隔）。"""
    return tuple(token for token in _NAME_SEPARATORS.split(raw.strip()) if token)


async def _user_ids_of(db: AsyncSession, token: str) -> list[str]:
    """平台同步的通讯录（identity.users）里，这个姓名或工号对应的飞书 user_id（去重）。"""
    rows = await db.execute(
        text(
            "select distinct feishu_user_id from identity.users "
            "where (name = :token or employee_no = :token) and is_deleted = false"
        ),
        {"token": token},
    )
    return sorted({str(value) for value in rows.scalars() if value})


async def lookup_notice_targets(
    db: AsyncSession, raw: str, *, to_open_id: ToOpenId | None = None
) -> tuple[str, ...]:
    """通知人文本（姓名/工号/open_id，逗号分隔）→ 仓储应用作用域的 open_id，保持先后、去重。

    姓名或工号先在平台同步的通讯录里找到飞书 user_id，再换成仓储应用的 open_id。重名、
    找不到人、换不出 open_id 的跳过并记日志，其余人照发。
    """
    from app.modules.warehouse.hardware.approval_channel import (  # noqa: SLF001
        _to_open_id,
    )

    resolve = to_open_id or _to_open_id
    targets: list[str] = []
    for token in split_names(raw):
        open_id = ""
        if token.startswith("ou_"):
            open_id = await resolve(db, token)
        else:
            user_ids = await _user_ids_of(db, token)
            if len(user_ids) == 1:
                open_id = await resolve(db, user_ids[0])
            else:
                logger.warning(
                    "易制毒入库登记通知人「%s」在通讯录里%s，跳过",
                    token,
                    "重名" if user_ids else "找不到",
                )
                continue
        if open_id:
            if open_id not in targets:
                targets.append(open_id)
        else:
            logger.warning("易制毒入库登记通知人「%s」换不出仓储机器人的 open_id，跳过", token)
    return tuple(targets)


async def resolve_notice_targets(db: AsyncSession) -> tuple[str, ...]:
    """运行参数「易制毒入库登记通知人」里的人 → open_id（解析结果缓存 10 分钟）。"""
    raw = str(runtime_store.get_value(KEY_NOTICE_NAMES) or "").strip()
    if not raw:
        return ()
    hit = _targets_cache.get(raw)
    if hit and time.monotonic() - hit[0] < _TARGETS_TTL_SECONDS:
        return hit[1]
    targets = await lookup_notice_targets(db, raw)
    _targets_cache[raw] = (time.monotonic(), targets)
    return targets


def _note_skipped(reason: str) -> None:
    """提醒没能发出的原因：同一个原因 10 分钟内只提示一次。"""
    hit = next((note for note in _skip_note if note[1] == reason), None)
    if hit and time.monotonic() - hit[0] < _SKIP_NOTE_INTERVAL:
        return
    _skip_note[:] = [(time.monotonic(), reason)]
    logger.warning("易制毒入库登记提醒没有发出：%s", reason)


async def push_inbound_entry(
    db: AsyncSession,
    payload: dict[str, Any],
    targets: tuple[str, ...],
    now: datetime,
) -> bool:
    """经推送中心发卡片（写推送日志、失败告警）。返回是否已经发出。

    「推送任务」页给这个任务配了目标就用配置的，否则用运行参数里的通知人。任务停用、
    或两边都没有目标时不发：记录留在等待状态，配好后下一轮再发。
    """
    from app.modules.warehouse.push_center.engine import (  # noqa: SLF001
        STATUS_EXECUTED,
        _lock_for,
    )
    from app.modules.warehouse.push_center.events import (  # noqa: SLF001
        _execute_event,
    )
    from app.modules.warehouse.push_center.store import push_store

    view = push_store.get_task_view(SCENE)
    if not view.enabled:
        _note_skipped("推送任务「易制毒入库登记提醒」已停用")
        return False
    targets = tuple(view.targets) or tuple(targets)
    if not targets:
        _note_skipped("没有可用的通知人（运行参数「易制毒入库登记通知人」为空或解析不到）")
        return False
    lock = _lock_for(view.task_name)
    if lock.locked():
        return False
    async with lock:
        result = await _execute_event(
            db, replace(view, targets=targets), payload, now, dry_run=None
        )
    return result.status == STATUS_EXECUTED


async def _load_rows(db: AsyncSession) -> dict[str, WarehousePrecursorInboundWatch]:
    """状态表里全部有效的进度行（record_id → 行）。"""
    rows = await db.execute(
        select(WarehousePrecursorInboundWatch).where(
            WarehousePrecursorInboundWatch.is_deleted.is_(False)
        )
    )
    return {row.record_id: row for row in rows.scalars()}


def _watch_of(row: WarehousePrecursorInboundWatch) -> Watch:
    """状态表一行 → 参与比对的进度。"""
    return Watch(
        record_id=row.record_id,
        fingerprint=row.fingerprint,
        stable_since=row.stable_since,
        status=row.status,
        attempts=row.attempts,
    )


def _sync_row(row: WarehousePrecursorInboundWatch, watch: Watch) -> None:
    """把比对的结论写回状态表行。"""
    row.fingerprint = watch.fingerprint
    row.stable_since = watch.stable_since
    row.status = watch.status
    row.attempts = watch.attempts


async def _tracked_names(
    ref: TableRef, fetch_field_meta: FetchFieldMeta | None
) -> tuple[str, ...]:
    """入库表里手工填的列；走默认读法时字段定义缓存一小时。"""
    if fetch_field_meta is not None:
        return tracked_names(await fetch_field_meta(ref))
    key = (ref.app_token, ref.table_id)
    hit = _tracked_cache.get(key)
    if hit and time.monotonic() - hit[0] < _TRACKED_TTL_SECONDS:
        return hit[1]
    names = tracked_names(await PrecursorFeishuReader().fetch_field_meta(ref))
    if names:
        _tracked_cache[key] = (time.monotonic(), names)
    return names


async def run_inbound_notice_tick(
    db: AsyncSession,
    *,
    now: datetime | None = None,
    fetch_items: FetchItems | None = None,
    fetch_field_meta: FetchFieldMeta | None = None,
    resolve_targets: ResolveTargets | None = None,
    push: Push | None = None,
) -> int:
    """一轮扫描：更新每条记录的稳定计时，把到点的记录发给通知人。返回这一轮提醒的记录条数。

    不 commit（调用方统一提交）。入库表坐标没配置时静默跳过；读表失败原样抛出，状态不动。
    """
    moment = now or datetime.now(APP_TZ)
    try:
        coordinates = resolve_coordinates()
    except PrecursorConfigError as exc:
        logger.info("易制毒入库登记提醒跳过：%s", exc)
        return 0
    ref = coordinates.inbound
    reader = PrecursorFeishuReader()
    items = await (fetch_items or reader.fetch_items)(ref)
    tracked = await _tracked_names(ref, fetch_field_meta)
    rows = await _load_rows(db)
    plan = plan_tick(
        items,
        {record_id: _watch_of(row) for record_id, row in rows.items()},
        tracked,
        moment,
    )
    for watch in plan.changed:
        row = rows.get(watch.record_id)
        if row is None:
            row = WarehousePrecursorInboundWatch(record_id=watch.record_id)
            rows[watch.record_id] = row
            db.add(row)
        _sync_row(row, watch)
    if not plan.ready:
        return 0

    targets = await (resolve_targets or resolve_notice_targets)(db)
    sent = await (push or push_inbound_entry)(
        db, build_payload(plan.ready, ref), targets, moment
    )
    for watch, _ in plan.ready:
        row = rows[watch.record_id]
        row.attempts = watch.attempts + 1
        if sent:
            row.status = STATUS_SENT
            row.notified_at = moment
            row.last_error = None
        else:
            row.last_error = "推送任务停用、没有可用的通知人或发送失败"
    logger.info(
        "易制毒入库登记提醒：%d 条%s", len(plan.ready), "已发出" if sent else "没发出"
    )
    return len(plan.ready) if sent else 0
