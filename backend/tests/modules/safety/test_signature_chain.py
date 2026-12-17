"""签字固化事件链：追加以Genesis起链、逐行哈希相扣、触发器拦改删、验证能报断点。"""

from __future__ import annotations

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.safety.models import SignatureEvent
from app.modules.safety.service.signature_chain import (
    GENESIS_HASH,
    append_event,
    canonical_payload,
    chain_head,
    compute_row_hash,
    verify_chain,
)


async def _append_three(db: AsyncSession) -> list[SignatureEvent]:
    rows = []
    for i, etype in enumerate(("signature_observed", "archive_frozen", "day_anchored")):
        rows.append(
            await append_event(
                db,
                event_type=etype,
                payload={"n": i, "note": f"第{i}行"},
            )
        )
    await db.flush()
    return rows


async def test_append_links_from_genesis_and_verifies(db_session: AsyncSession) -> None:
    head = await chain_head(db_session)
    assert head == GENESIS_HASH

    rows = await _append_three(db_session)
    assert [r.seq for r in rows] == sorted(r.seq for r in rows)
    assert rows[0].prev_hash == GENESIS_HASH
    for prev, cur in zip(rows, rows[1:], strict=False):
        assert cur.prev_hash == prev.row_hash
    for row in rows:
        assert row.row_hash == compute_row_hash(
            row.prev_hash, row.event_type, row.payload
        )
    assert await chain_head(db_session) == rows[-1].row_hash

    report = await verify_chain(db_session)
    assert report.ok and report.total == 3


async def test_verify_detects_payload_tampering(db_session: AsyncSession) -> None:
    rows = await _append_three(db_session)
    # 触发器平时拦 UPDATE；验证「绕过触发器的篡改也能被发现」要临时禁掉它
    # （DDL 与数据同事务，teardown 回滚一并还原）
    await db_session.execute(
        text("ALTER TABLE safety.signature_events DISABLE TRIGGER trg_safety_signature_events_append_only")
    )
    await db_session.execute(
        text("UPDATE safety.signature_events SET payload = :p WHERE seq = :s"),
        {"p": '{"nn": 999}', "s": rows[1].seq},
    )
    # 身份映射缓存会回旧值，验证前先失效（M5 的教训）
    db_session.expire_all()
    report = await verify_chain(db_session)
    assert not report.ok
    assert report.broken_seq == rows[1].seq
    assert "row_hash" in report.reason or "prev_hash" in report.reason


async def test_trigger_blocks_update_and_delete(db_session: AsyncSession) -> None:
    rows = await _append_three(db_session)

    rows[0].row_hash = "x"
    with pytest.raises(DBAPIError):
        await db_session.flush()
    await db_session.rollback()

    # 回滚式会话不提交，报错还会中止当前 PG 事务（行数必然归零），
    # 所以这里只断言触发器把两种改删都拦下，不做行数断言
    rows2 = await _append_three(db_session)
    with pytest.raises(DBAPIError):
        await db_session.execute(
            text("DELETE FROM safety.signature_events WHERE seq = :s"),
            {"s": rows2[0].seq},
        )
    await db_session.rollback()


async def test_canonical_payload_is_stable(db_session: AsyncSession) -> None:
    """同内容不同键序/空白算同一条：链的哈希口径只有一种。"""
    assert canonical_payload({"b": 1, "a": "中"}) == canonical_payload({"a": "中", "b": 1})
    assert "\n" not in canonical_payload({"a": [1, 2]})
    assert "中" in canonical_payload({"a": "中"})
