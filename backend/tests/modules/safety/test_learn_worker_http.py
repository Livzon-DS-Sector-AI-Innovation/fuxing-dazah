"""工人端会话接口的 HTTP 契约用例（心跳／点按通过／继续学习／结束）。

L4 验收发现这几个接口此前只有服务层用例：心跳载荷少字段、点按超时靠抛异常传结果
（生产事务下被回滚），都要走真实路由才看得出来。路由里的时钟是真实时间（没有可注入的
moment），需要推进的量直接改会话行。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.safety.models import LearnSession
from app.modules.safety.service import learn_assignments
from app.modules.safety.service.change_log import Operator
from tests.modules.safety.test_learn_sessions import _course_with_lessons

ME = "/api/v1/safety/learn/me"


async def _start(
    client: AsyncClient, db_session: AsyncSession, employee_no: str
) -> dict[str, Any]:
    """建一门单节视频课指派给这个人，走 HTTP 开会话，返回会话视图。"""
    course, lessons = await _course_with_lessons(db_session, video_count=1, duration=7200.0)
    created = (
        await learn_assignments.assign_course(
            db_session, course=course, employee_nos=[employee_no], operator=Operator.system()
        )
    ).created
    assert len(created) == 1
    await db_session.flush()
    res = await client.post(
        f"{ME}/assignments/{created[0].id}/lessons/{lessons[0].id}/sessions"
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert isinstance(body, dict)
    return dict(body["data"])


async def _row(db_session: AsyncSession, token: str) -> LearnSession:
    return (
        await db_session.execute(
            select(LearnSession)
            .where(LearnSession.session_token == token)
            .execution_options(populate_existing=True)
        )
    ).scalar_one()


async def _force_challenge(db_session: AsyncSession, token: str) -> None:
    """把会话行推到「下一拍必发点按验证」：进度过阈值、上一拍在 20 秒前。"""
    row = await _row(db_session, token)
    row.challenge_progress_seconds = 999.0
    row.challenge_threshold_seconds = 10.0
    row.last_heartbeat_at = datetime.now(UTC) - timedelta(seconds=20)
    await db_session.flush()


async def test_tap_challenge_issued_and_passed_over_http(
    worker_client: AsyncClient, worker_user: Any, db_session: AsyncSession
) -> None:
    """心跳发出点按验证的载荷带 challenge_type；等验证的 409 把验证带回去；点「我在」通过。"""
    view = await _start(worker_client, db_session, worker_user.employee_no)
    token = view["session_token"]
    assert view["challenge"] is None

    await _force_challenge(db_session, token)
    issued = await worker_client.post(f"{ME}/sessions/{token}/heartbeat", json={"position": 5.0})
    assert issued.status_code == 200, issued.text
    data = issued.json()["data"]
    assert data["session_status"] == "awaiting_challenge"
    assert data["challenge"] is not None and data["challenge"]["challenge_type"] == "tap"
    challenge_id = data["challenge"]["challenge_id"]

    # 等验证期间：不计时；409 的 data 里带当前验证（页面漏掉发出那一拍时据此补出遮罩）
    waiting = await worker_client.post(f"{ME}/sessions/{token}/heartbeat", json={"position": 6.0})
    assert waiting.status_code == 409
    waiting_body = waiting.json()
    assert waiting_body["message"] == "请先完成屏幕上的验证"
    assert waiting_body["data"]["recorded_seconds"] == 0.0
    challenge = waiting_body["data"]["challenge"]
    assert challenge["challenge_id"] == challenge_id and challenge["challenge_type"] == "tap"
    assert challenge["remaining_seconds"] > 0

    passed = await worker_client.post(f"{ME}/challenges/{challenge_id}/pass")
    assert passed.status_code == 200, passed.text
    assert passed.json()["data"] == {"session_token": token, "status": "active"}

    # 同一个验证再点一次：通过后验证 id 已清掉，按「找不到验证」404
    again = await worker_client.post(f"{ME}/challenges/{challenge_id}/pass")
    assert again.status_code == 404

    # 通过后照常计时（位置只推进一点：间隔很短，推多了会被判成跳看）
    beat = await worker_client.post(f"{ME}/sessions/{token}/heartbeat", json={"position": 7.5})
    assert beat.status_code == 200, beat.text
    assert beat.json()["data"]["recorded_seconds"] > 0, beat.text


async def test_tap_timeout_then_resume_over_http(
    worker_client: AsyncClient, worker_user: Any, db_session: AsyncSession
) -> None:
    """超时后才点「我在」：接口回 409 且会话已转暂停；之后心跳 409 提示继续学习；
    /resume 恢复后照常计时；/end 之后心跳 409 已结束、不能再恢复。"""
    view = await _start(worker_client, db_session, worker_user.employee_no)
    token = view["session_token"]
    await _force_challenge(db_session, token)
    issued = await worker_client.post(f"{ME}/sessions/{token}/heartbeat", json={"position": 5.0})
    challenge_id = issued.json()["data"]["challenge"]["challenge_id"]

    row = await _row(db_session, token)
    row.challenge_deadline_at = datetime.now(UTC) - timedelta(seconds=1)
    await db_session.flush()

    # 业务结果走返回值：接口 409，暂停写在会话行上（不靠异常，异常会被 get_db 回滚）
    late = await worker_client.post(f"{ME}/challenges/{challenge_id}/pass")
    assert late.status_code == 409, late.text
    assert "超时" in late.json()["message"]
    assert late.json()["data"]["status"] == "paused"
    row = await _row(db_session, token)
    assert row.status == "paused" and row.challenge_timeout == 1 and row.challenge_id is None

    waiting = await worker_client.post(f"{ME}/sessions/{token}/heartbeat", json={"position": 6.0})
    assert waiting.status_code == 409
    assert waiting.json()["data"]["session_status"] == "paused"
    assert "继续学习" in waiting.json()["message"]

    resumed = await worker_client.post(f"{ME}/sessions/{token}/resume")
    assert resumed.status_code == 200, resumed.text
    assert resumed.json()["data"]["status"] == "active"
    assert resumed.json()["data"]["challenge"] is None

    row = await _row(db_session, token)
    row.last_heartbeat_at = datetime.now(UTC) - timedelta(seconds=10)
    await db_session.flush()
    beat = await worker_client.post(f"{ME}/sessions/{token}/heartbeat", json={"position": 15.0})
    assert beat.status_code == 200, beat.text
    assert beat.json()["data"]["recorded_seconds"] > 0

    ended = await worker_client.post(f"{ME}/sessions/{token}/end")
    assert ended.status_code == 200, ended.text
    after = await worker_client.post(f"{ME}/sessions/{token}/heartbeat", json={"position": 16.0})
    assert after.status_code == 409
    assert after.json()["data"]["session_status"] == "ended"
    refused = await worker_client.post(f"{ME}/sessions/{token}/resume")
    assert refused.status_code == 409
