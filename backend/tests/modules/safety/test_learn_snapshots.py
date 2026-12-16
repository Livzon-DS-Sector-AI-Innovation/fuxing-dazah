"""L4-04：抓拍审计与留存——列表筛选、图片权限与留痕、到期清理。"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.safety.models import LearnEvent, LearnSnapshot
from app.modules.safety.service import learn_media_store, learn_snapshots
from tests.modules.safety.test_learn_face import GOOD_IMAGE

NOW = datetime(2026, 12, 15, 9, 0, tzinfo=UTC)


async def _mk_snapshot(
    db_session: AsyncSession,
    *,
    employee_no: str,
    result: str = "passed",
    with_image: bool = True,
    created_at: datetime = NOW,
) -> LearnSnapshot:
    return await learn_snapshots.record_snapshot(
        db_session,
        employee_no=employee_no,
        kind="verify",
        result=result,
        score=95.0 if result == "passed" else None,
        image=GOOD_IMAGE if with_image else None,
        moment=created_at,
    )


async def test_snapshot_list_filters_and_pagination(
    db_client: AsyncClient, db_session: AsyncSession
) -> None:
    """审计列表（HTTP）：按结果筛选、分页；姓名经 HR 批量带出。"""
    from tests.modules.safety.conftest import add_hr_employee, unique_tag

    employee_no = await add_hr_employee(
        db_session,
        department=f"L4TEST-车间{unique_tag()}",
        number=f"L4T-{unique_tag()}",
        name=f"L4TEST-张{unique_tag()}",
    )
    await _mk_snapshot(db_session, employee_no=employee_no, result="passed")
    await _mk_snapshot(db_session, employee_no=employee_no, result="failed")
    await _mk_snapshot(db_session, employee_no=employee_no, result="passed")
    await db_session.flush()

    res = await db_client.get(
        "/api/v1/safety/learn/snapshots",
        params={"result": "passed", "keyword": employee_no, "page_size": 10},
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["meta"]["total"] == 2
    assert all(row["result"] == "passed" for row in body["data"])
    assert body["data"][0]["employee_name"].startswith("L4TEST-张")


async def test_snapshot_image_permissions_and_audit(
    db_client: AsyncClient,
    db_session: AsyncSession,
    storage_root: Any,
    worker_user: Any,
) -> None:
    """图片接口（manage 放行）：200＋no-store＋每次查看留痕；没图的行 404。"""
    row = await _mk_snapshot(db_session, employee_no=worker_user.employee_no)
    await db_session.flush()
    assert row.object_key is not None

    ok = await db_client.get(f"/api/v1/safety/learn/snapshots/{row.id}/image")
    assert ok.status_code == 200
    assert ok.headers["cache-control"] == "no-store"
    assert ok.content == GOOD_IMAGE
    viewed = (
        await db_session.execute(
            select(LearnEvent).where(LearnEvent.event_type == "face_snapshot_viewed")
        )
    ).scalar_one()
    assert str(row.id) in (viewed.detail or "")

    bare = await _mk_snapshot(
        db_session, employee_no=worker_user.employee_no, with_image=False
    )
    missing = await db_client.get(f"/api/v1/safety/learn/snapshots/{bare.id}/image")
    assert missing.status_code == 404


async def test_snapshot_image_requires_manage_permission(
    db_client: AsyncClient,
    db_session: AsyncSession,
    storage_root: Any,
    worker_user: Any,
    no_safety_permissions: None,
) -> None:
    """没有 safety 权限（更没有 manage）：403。"""
    row = await _mk_snapshot(db_session, employee_no=worker_user.employee_no)
    await db_session.flush()
    forbidden = await db_client.get(f"/api/v1/safety/learn/snapshots/{row.id}/image")
    assert forbidden.status_code == 403


async def test_snapshot_cleanup_expired_and_not_yet(
    db_session: AsyncSession, storage_root: Any, worker_user: Any
) -> None:
    """到期清理：到期删对象＋打标记；未到期不动；0 天不清理。"""
    old = await _mk_snapshot(db_session, employee_no=worker_user.employee_no)
    fresh = await _mk_snapshot(db_session, employee_no=worker_user.employee_no)
    old.created_at = NOW - timedelta(days=10)  # record_snapshot 的 created_at 是真实时钟
    await db_session.flush()
    assert old.object_key and fresh.object_key

    cleaned = await learn_snapshots.cleanup_expired(db_session, retention_days=7, moment=NOW)
    await db_session.flush()
    assert cleaned == 1
    refreshed = (
        await db_session.execute(
            select(LearnSnapshot)
            .where(LearnSnapshot.id == old.id)
            .execution_options(populate_existing=True)
        )
    ).scalar_one()
    assert refreshed.object_deleted_at is not None
    fresh_row = (
        await db_session.execute(
            select(LearnSnapshot)
            .where(LearnSnapshot.id == fresh.id)
            .execution_options(populate_existing=True)
        )
    ).scalar_one()
    assert fresh_row.object_deleted_at is None

    assert (
        await learn_snapshots.cleanup_expired(db_session, retention_days=0, moment=NOW)
    ) == 0


async def test_snapshot_cleanup_failed_keys_not_marked(
    db_session: AsyncSession,
    storage_root: Any,
    worker_user: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """删对象失败：不打标记，下一轮重试。"""
    old = await _mk_snapshot(db_session, employee_no=worker_user.employee_no)
    old.created_at = NOW - timedelta(days=10)
    await db_session.flush()
    assert old.object_key

    async def _fail(keys: list[str]) -> list[str]:
        return list(keys)

    monkeypatch.setattr(learn_media_store, "delete_keys", _fail)
    cleaned = await learn_snapshots.cleanup_expired(db_session, retention_days=7, moment=NOW)
    assert cleaned == 0
    refreshed = (
        await db_session.execute(
            select(LearnSnapshot)
            .where(LearnSnapshot.id == old.id)
            .execution_options(populate_existing=True)
        )
    ).scalar_one()
    assert refreshed.object_deleted_at is None

    # 恢复删除能力后下一轮清掉
    monkeypatch.undo()
    cleaned2 = await learn_snapshots.cleanup_expired(
        db_session, retention_days=7, moment=NOW + timedelta(hours=1)
    )
    assert cleaned2 == 1


async def test_snapshot_cleanup_keeps_result_rows(
    db_session: AsyncSession, storage_root: Any, worker_user: Any
) -> None:
    """结果记录永远保留：对象删掉后行还在（审计查得到）。"""
    old = await _mk_snapshot(db_session, employee_no=worker_user.employee_no)
    old.created_at = NOW - timedelta(days=400)
    await db_session.flush()
    await learn_snapshots.cleanup_expired(db_session, retention_days=365, moment=NOW)
    await db_session.flush()
    rows = (
        (
            await db_session.execute(
                select(LearnSnapshot).where(LearnSnapshot.employee_no == worker_user.employee_no)
            )
        )
        .scalars()
        .all()
    )
    assert len(rows) == 1 and rows[0].id == old.id
    assert rows[0].object_deleted_at is not None
