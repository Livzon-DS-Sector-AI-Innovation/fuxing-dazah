"""L4：人脸核验的 HTTP 契约用例（每个新接口至少一条走 HTTP）。

假核验器经 ``app.dependency_overrides[get_face_verifier]`` 注入——HTTP 层
到服务层全程不碰真实腾讯云。
"""

from __future__ import annotations

import base64
from collections.abc import Iterator
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.safety.models import LearnEvent, LearnFaceProfile
from app.modules.safety.router_learn_worker import get_face_verifier
from app.modules.safety.service.learn_face.fake import (
    FakeFaceVerifier,
)
from tests.modules.safety.test_learn_face import (
    COMPARE_FAIL_IMAGE,
    GOOD_IMAGE,
)
from tests.modules.safety.test_learn_sessions import START, _course_with_lessons

B64_GOOD = base64.b64encode(GOOD_IMAGE).decode("ascii")
B64_FAIL = base64.b64encode(COMPARE_FAIL_IMAGE).decode("ascii")


@pytest.fixture
def fake_face_verifier() -> Iterator[FakeFaceVerifier]:
    """HTTP 用例注入假核验器（依赖覆盖；不依赖 db_client——那会把登录用户
    覆盖成无工号的测试用户，require_worker 直接 403）。"""
    from app.main import app

    fake = FakeFaceVerifier()
    app.dependency_overrides[get_face_verifier] = lambda: fake
    yield fake
    app.dependency_overrides.pop(get_face_verifier, None)


async def _assign_course(
    db_session: AsyncSession, employee_no: str
) -> tuple[Any, list[Any]]:
    from app.modules.safety.service import learn_assignments
    from app.modules.safety.service.change_log import Operator

    course, lessons = await _course_with_lessons(db_session, video_count=1, duration=7200.0)
    created = (
        await learn_assignments.assign_course(
            db_session, course=course, employee_nos=[employee_no], operator=Operator.system()
        )
    ).created
    assert len(created) == 1
    return created[0], lessons


async def test_face_consent_view_and_accept(
    worker_client: AsyncClient, worker_user: Any, db_session: AsyncSession
) -> None:
    """注册页首屏（文本＋版本＋未注册）与同意留痕，各一条走 HTTP。"""
    view = await worker_client.get("/api/v1/safety/learn/me/face/consent")
    assert view.status_code == 200, view.text
    data = view.json()["data"]
    assert data["consent"]["version"] == "face-consent/v1"
    assert data["enrolled"] is False
    assert data["face_mode"] == "required"

    accepted = await worker_client.post("/api/v1/safety/learn/me/face/consent", json={})
    assert accepted.status_code == 200, accepted.text
    await db_session.flush()
    event = (
        await db_session.execute(
            select(LearnEvent).where(
                LearnEvent.employee_no == worker_user.employee_no,
                LearnEvent.event_type == "face_consent_accepted",
            )
        )
    ).scalar_one()
    assert event.detail is not None and "face-consent/v1" in event.detail


async def test_face_enroll_over_http(
    worker_client: AsyncClient,
    worker_user: Any,
    db_session: AsyncSession,
    fake_face_verifier: FakeFaceVerifier,
    storage_root: Any,
) -> None:
    """注册（HTTP）→ 底照落库；重复注册 409；活体不过 422。"""
    res = await worker_client.post(
        "/api/v1/safety/learn/me/face/enroll",
        json={"image_base64": B64_GOOD, "content_type": "image/jpeg"},
    )
    assert res.status_code == 200, res.text
    assert res.json()["data"]["enrolled"] is True
    profile = (
        await db_session.execute(
            select(LearnFaceProfile).where(
                LearnFaceProfile.employee_no == worker_user.employee_no,
                LearnFaceProfile.is_deleted.is_(False),
            )
        )
    ).scalar_one()
    assert profile.photo_object_key.startswith("learn/face/")

    dup = await worker_client.post(
        "/api/v1/safety/learn/me/face/enroll",
        json={"image_base64": B64_GOOD, "content_type": "image/jpeg"},
    )
    assert dup.status_code == 409

    # 活体标记图在注册前就先拦（另一个请求身份不变，直接改核验器注不上——
    # 活体失败的分支由服务层用例覆盖；这里验证重复注册 409 已在上面的 dup）


async def test_start_session_face_challenge_over_http(
    worker_client: AsyncClient,
    worker_user: Any,
    db_session: AsyncSession,
    fake_face_verifier: FakeFaceVerifier,
    storage_root: Any,
) -> None:
    """注册 → 开会话（HTTP）→ 响应带 face 挑战；提交核验照通过。"""
    enroll = await worker_client.post(
        "/api/v1/safety/learn/me/face/enroll",
        json={"image_base64": B64_GOOD, "content_type": "image/jpeg"},
    )
    assert enroll.status_code == 200
    assignment, lessons = await _assign_course(db_session, worker_user.employee_no)
    started = await worker_client.post(
        f"/api/v1/safety/learn/me/assignments/{assignment.id}/lessons/{lessons[0].id}/sessions"
    )
    assert started.status_code == 200, started.text
    view = started.json()["data"]
    assert view["challenge"] is not None
    assert view["challenge"]["challenge_type"] == "face"
    challenge_id = view["challenge"]["challenge_id"]

    beat = await worker_client.post(
        f"/api/v1/safety/learn/me/sessions/{view['session_token']}/heartbeat",
        json={"position": 10.0},
    )
    assert beat.status_code == 409  # 等验证不计时
    assert beat.json()["message"] == "请拍照完成人脸核验"

    passed = await worker_client.post(
        f"/api/v1/safety/learn/me/challenges/{challenge_id}/face",
        json={"image_base64": B64_GOOD},
    )
    assert passed.status_code == 200, passed.text
    assert passed.json()["data"]["status"] == "active"


async def test_start_session_without_base_photo_degrades_over_http(
    worker_client: AsyncClient,
    worker_user: Any,
    db_session: AsyncSession,
    fake_face_verifier: FakeFaceVerifier,
) -> None:
    """必做模式无底照（照片库未上传、也未自拍注册）：开会话不拦，走点按。"""
    assignment, lessons = await _assign_course(db_session, worker_user.employee_no)
    started = await worker_client.post(
        f"/api/v1/safety/learn/me/assignments/{assignment.id}/lessons/{lessons[0].id}/sessions"
    )
    assert started.status_code == 200, started.text
    body = started.json()["data"]
    assert body["status"] == "active"
    assert body["challenge"] is None  # 没有底照：不发人脸


async def test_face_challenge_retry_then_pause_over_http(
    worker_client: AsyncClient,
    worker_user: Any,
    db_session: AsyncSession,
    fake_face_verifier: FakeFaceVerifier,
    storage_root: Any,
) -> None:
    """提交比对不过：422 可重试；第 3 次 409 暂停（HTTP 全程）。"""
    from app.modules.safety.constants import FACE_MAX_ATTEMPTS  # noqa: PLC0415
    from app.modules.safety.repository import upsert_raw_settings  # noqa: PLC0415
    from app.modules.safety.service.config import load_settings  # noqa: PLC0415
    from app.modules.safety.service.learn_enroll import (
        enroll as do_enroll,  # noqa: PLC0415
    )

    await do_enroll(
        db_session,
        employee_no=worker_user.employee_no,
        employee_name=worker_user.name or "worker",
        image=GOOD_IMAGE,
        content_type="image/jpeg",
        id_name=None,
        id_number=None,
        settings=await load_settings(db_session),
        moment=START,
        verifier=FakeFaceVerifier(),
    )
    await upsert_raw_settings(db_session, {"correction.recipient_employee_no": worker_user.employee_no})
    await db_session.flush()
    assignment, lessons = await _assign_course(db_session, worker_user.employee_no)
    started = await worker_client.post(
        f"/api/v1/safety/learn/me/assignments/{assignment.id}/lessons/{lessons[0].id}/sessions"
    )
    challenge_id = started.json()["data"]["challenge"]["challenge_id"]
    for attempt in range(FACE_MAX_ATTEMPTS):
        failed = await worker_client.post(
            f"/api/v1/safety/learn/me/challenges/{challenge_id}/face",
            json={"image_base64": B64_FAIL},
        )
        if attempt < FACE_MAX_ATTEMPTS - 1:
            assert failed.status_code == 422
        else:
            assert failed.status_code == 409
            assert "多次未通过" in failed.json()["message"]
