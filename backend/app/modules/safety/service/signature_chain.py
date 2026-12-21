"""签字固化事件链：只追加的 SHA-256 哈希链（归档冻结与 TSA 锚定的底座）。

每行 row_hash＝SHA-256(prev_hash | event_type | 规范 payload JSON)，创世行
prev_hash 用全零。数据库层触发器（见迁移 c8d4a91e3f72）拦 UPDATE/DELETE，
应用层只提供 append 与验证；验证走链重算，任何一行被改（哪怕绕过触发器）
从那行起 hash 对不上。追加时对链尾行加行锁防并发分叉。
"""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.safety.models import SignatureEvent

logger = logging.getLogger(__name__)

#: 创世行的 prev_hash
GENESIS_HASH = "0" * 64

#: 事件类型：一个签字点在固化时被平台观测到
EVENT_SIGNATURE_OBSERVED = "signature_observed"
#: 事件类型：一份档案冻结出固化 PDF
EVENT_ARCHIVE_FROZEN = "archive_frozen"
#: 事件类型：链头哈希拿到 RFC3161 可信时间戳
EVENT_DAY_ANCHORED = "day_anchored"
#: 事件类型：一条责任书签署被平台观测到（R1 责任书）
EVENT_RESP_SIGNATURE_OBSERVED = "resp_signature_observed"
#: 事件类型：一份责任书固化出归档件（R1 责任书）
EVENT_RESP_FROZEN = "resp_frozen"


def canonical_payload(payload: Mapping[str, Any]) -> str:
    """哈希与验证共用的规范序列化：键排序、无空白、保中文。"""
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def compute_row_hash(prev_hash: str, event_type: str, payload: Mapping[str, Any]) -> str:
    """一行的事件摘要；append 与 verify 走同一实现。"""
    material = f"{prev_hash}|{event_type}|{canonical_payload(payload)}"
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


async def chain_head(db: AsyncSession) -> str:
    """当前链尾 row_hash；空链返回创世哈希。"""
    row_hash = (
        await db.execute(
            select(SignatureEvent.row_hash).order_by(SignatureEvent.seq.desc()).limit(1)
        )
    ).scalar_one_or_none()
    return row_hash if row_hash is not None else GENESIS_HASH


async def append_event(
    db: AsyncSession,
    *,
    event_type: str,
    payload: Mapping[str, Any],
    archive_id: Any = None,
) -> SignatureEvent:
    """往链尾追加一行并 flush（不 commit，随调用方事务原子生效）。

    对链尾行 SELECT FOR UPDATE：并发追加（不同事务）在此排队，杜绝同一
    prev_hash 出现两行的分叉。本仓库后端单进程部署，这是双保险。
    """
    tail = (
        await db.execute(
            select(SignatureEvent).order_by(SignatureEvent.seq.desc()).limit(1).with_for_update()
        )
    ).scalar_one_or_none()
    prev_hash = tail.row_hash if tail is not None else GENESIS_HASH
    event = SignatureEvent(
        event_type=event_type,
        archive_id=archive_id,
        prev_hash=prev_hash,
        row_hash=compute_row_hash(prev_hash, event_type, payload),
        payload=dict(payload),
    )
    db.add(event)
    await db.flush()
    return event


@dataclass(slots=True)
class ChainReport:
    """走链验证的结果：逐行重算 row_hash 并核对 prev_hash 链接。"""

    total: int
    ok: bool
    broken_seq: int | None = None
    reason: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "total": self.total,
            "ok": self.ok,
            "broken_seq": self.broken_seq,
            "reason": self.reason,
        }


async def verify_chain(db: AsyncSession) -> ChainReport:
    """从创世行走到链尾，逐行重算哈希；第一处不一致即报告断点。"""
    rows = (
        (await db.execute(select(SignatureEvent).order_by(SignatureEvent.seq)))
        .scalars()
        .all()
    )
    prev_hash = GENESIS_HASH
    for row in rows:
        if row.prev_hash != prev_hash:
            return ChainReport(
                len(rows), False, row.seq, f"prev_hash 断链（应为 {prev_hash[:16]}…）"
            )
        recomputed = compute_row_hash(row.prev_hash, row.event_type, row.payload)
        if row.row_hash != recomputed:
            return ChainReport(len(rows), False, row.seq, "row_hash 与重算不一致")
        prev_hash = row.row_hash
    return ChainReport(len(rows), True)
