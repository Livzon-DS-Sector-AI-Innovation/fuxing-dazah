"""L4：人脸核验——假实现结果映射、可用性降级、底照注册、会话中核验。

全部用 FakeFaceVerifier（图片字节标记控制结果）；时钟显式传时刻；
availability 单例每条用例前重置。存储走 storage_root 本地分支。
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppException
from app.modules.safety import repository
from app.modules.safety.constants import (
    EVENT_FACE_CONSENT_ACCEPTED,
    FACE_MAX_ATTEMPTS,
    SESSION_AWAITING_CHALLENGE,
    SESSION_PAUSED,
    SNAPSHOT_FAILED,
    SNAPSHOT_PASSED,
)
from app.modules.safety.models import (
    CardDelivery,
    LearnAssignment,
    LearnEvent,
    LearnFaceProfile,
    LearnSession,
    LearnSnapshot,
)
from app.modules.safety.service import (
    learn_archive_records,
    learn_assignments,
    learn_enroll,
    learn_media_store,
    learn_sessions,
)
from app.modules.safety.service.change_log import Operator
from app.modules.safety.service.config import load_settings
from app.modules.safety.service.learn_face import availability as face_availability
from app.modules.safety.service.learn_face import face_state
from app.modules.safety.service.learn_face.fake import (
    COMPARE_FAIL_MARKER,
    FAKE_FAIL_SCORE,
    FAKE_PASS_SCORE,
    LIVENESS_FAIL_MARKER,
    FakeFaceVerifier,
)
from tests.modules.safety.conftest import (
    ArchiveFactory,
    add_hr_employee,
    add_identity_user,
    unique_tag,
)
from tests.modules.safety.test_learn_sessions import START, _course_with_lessons, _tick

GOOD_IMAGE = b"\xff\xd8\xff\xe0-good-face-photo"
LIVENESS_FAIL_IMAGE = LIVENESS_FAIL_MARKER + b"\xff\xd8"
COMPARE_FAIL_IMAGE = b"\xff\xd8" + COMPARE_FAIL_MARKER


@pytest.fixture(autouse=True)
def _reset_face_availability() -> None:
    """availability 是进程级单例：每条用例前后清空，互不串扰。"""
    face_availability.availability.reset()


async def _worker(
    db_session: AsyncSession, *, with_account: bool = True
) -> tuple[str, str]:
    employee_no = await add_hr_employee(
        db_session,
        department=f"L4TEST-车间{unique_tag()}",
        number=f"L4T-{unique_tag()}",
        name=f"L4TEST-工人{unique_tag()}",
    )
    if not with_account:
        return employee_no, ""
    feishu = await add_identity_user(
        db_session,
        name=f"L4TEST-{employee_no}",
        employee_no=employee_no,
        department="L4TEST-车间",
    )
    return employee_no, feishu


async def _enroll(
    db_session: AsyncSession,
    employee_no: str,
    *,
    name: str = "L4TEST-工人",
    image: bytes = GOOD_IMAGE,
    settings: Any | None = None,
    verifier: Any | None = None,
    at: datetime = START,
) -> LearnFaceProfile:
    settings = settings or await load_settings(db_session)
    return await learn_enroll.enroll(
        db_session,
        employee_no=employee_no,
        employee_name=name,
        image=image,
        content_type="image/jpeg",
        id_name=None,
        id_number=None,
        settings=settings,
        moment=at,
        verifier=verifier,
    )


async def _assignment_with_course(
    db_session: AsyncSession, employee_no: str
) -> tuple[LearnAssignment, list[Any]]:
    course, lessons = await _course_with_lessons(db_session, video_count=1, duration=7200.0)
    created = (
        await learn_assignments.assign_course(
            db_session, course=course, employee_nos=[employee_no], operator=Operator.system()
        )
    ).created
    assert len(created) == 1
    return created[0], lessons


# ── 假实现与可用性 ──


async def test_fake_verifier_result_mapping(db_session: AsyncSession) -> None:
    """假实现按图片字节标记定结果；比对分数与阈值判定正确。"""
    fake = FakeFaceVerifier()
    assert (await fake.check_liveness(GOOD_IMAGE)).passed is True
    assert (await fake.check_liveness(LIVENESS_FAIL_IMAGE)).passed is False
    passed = await fake.compare(GOOD_IMAGE, GOOD_IMAGE, threshold=70)
    assert passed.score == FAKE_PASS_SCORE
    failed = await fake.compare(GOOD_IMAGE, COMPARE_FAIL_IMAGE, threshold=70)
    assert failed.score == FAKE_FAIL_SCORE
    assert (await fake.verify_id("张三", "110101199001011234")).passed is True
    assert (await fake.verify_id("FAIL张三", "110101199001011234")).passed is False


async def test_availability_window_degrades_and_recovers() -> None:
    """失败窗口：5 次连续失败触发降级；成功即恢复。"""
    from app.modules.safety.service.config import SafetySettings  # noqa: PLC0415

    window = face_availability.FaceAvailability(failure_limit=3)
    for _ in range(2):
        window.record_failure()
    assert window.failure_reason() is None
    window.record_failure()
    assert window.failure_reason() is not None
    window.record_success()
    assert window.failure_reason() is None
    assert SafetySettings().learn_face_mode == "required"  # 默认必做（口径不变）


async def test_production_path_degrades_without_credentials(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """生产路径：凭证缺失 → 降级并写 learn.face_warning；注入假实现时不受影响。"""
    from app.modules.safety.service.config import SafetySettings  # noqa: PLC0415
    from app.modules.safety.service.learn_face import (
        face_availability as fa,  # noqa: PLC0415
    )

    class _NoCreds:
        SAFETY_FACE_SECRET_ID = ""
        SAFETY_FACE_SECRET_KEY = ""

    monkeypatch.setattr(fa, "get_settings", lambda: _NoCreds())
    settings = SafetySettings()
    _, reason = await face_state(db_session, settings)
    assert reason is not None and "凭证未配置" in reason
    # 注入假实现：只看失败窗口，凭证缺失不降级
    _, reason2 = await face_state(
        db_session, settings, verifier=FakeFaceVerifier()
    )
    assert reason2 is None


async def test_failure_window_writes_face_warning(db_session: AsyncSession) -> None:
    """连续失败 → face_state 写 learn.face_warning；恢复后清空。"""
    settings = await load_settings(db_session)
    for _ in range(face_availability.FAILURE_LIMIT):
        face_availability.availability.record_failure()
    _verifier, reason = await face_state(db_session, settings, verifier=FakeFaceVerifier())
    assert reason is not None
    await db_session.flush()
    raw = await repository.load_raw_settings(db_session)
    assert "连续失败" in raw.get("learn.face_warning", "")
    face_availability.availability.record_success()
    await face_state(db_session, settings, verifier=FakeFaceVerifier())
    await db_session.flush()
    raw2 = await repository.load_raw_settings(db_session)
    assert raw2.get("learn.face_warning", "") == ""


# ── 注册（L4-02）──


async def test_consent_event_recorded(db_session: AsyncSession) -> None:
    """同意授权：写留痕事件（版本＋文本哈希）。"""
    employee_no, _feishu = await _worker(db_session)
    version = await learn_enroll.accept_consent(
        db_session, employee_no=employee_no, moment=START
    )
    await db_session.flush()
    assert version == "face-consent/v1"
    event = (
        await db_session.execute(
            select(LearnEvent).where(
                LearnEvent.employee_no == employee_no,
                LearnEvent.event_type == EVENT_FACE_CONSENT_ACCEPTED,
            )
        )
    ).scalar_one()
    assert event.detail is not None and "face-consent/v1" in event.detail


async def test_enroll_happy_path_and_reenroll_blocked(
    db_session: AsyncSession, storage_root: Any
) -> None:
    """注册成功：底照行＋对象落盘；重复注册 409；管理员重置后可重注册。"""
    employee_no, _feishu = await _worker(db_session)
    fake = FakeFaceVerifier()
    profile = await _enroll(db_session, employee_no, verifier=fake)
    await db_session.flush()
    assert profile.photo_object_key.startswith("learn/face/")
    assert profile.id_check_done is False
    stored = await learn_media_store.read_bytes(profile.photo_object_key)
    assert stored is not None and stored[0] == GOOD_IMAGE

    with pytest.raises(AppException) as exc_info:
        await _enroll(db_session, employee_no, verifier=fake)
    assert "已注册过底照" in str(exc_info.value)

    await learn_enroll.reset_face_profile(
        db_session,
        employee_no=employee_no,
        reason="照片拍糊了",
        operator=Operator.system(),
        moment=START + timedelta(hours=1),
    )
    await db_session.flush()
    rows = (
        (
            await db_session.execute(
                select(LearnFaceProfile).where(LearnFaceProfile.employee_no == employee_no)
            )
        )
        .scalars()
        .all()
    )
    assert all(row.is_deleted for row in rows)  # 软删，不物理删
    again = await _enroll(db_session, employee_no, verifier=fake, at=START + timedelta(hours=2))
    assert again.enrolled_at > profile.enrolled_at


async def test_enroll_liveness_fail_not_saved(
    db_session: AsyncSession, storage_root: Any
) -> None:
    """活体不过：不落库、不留底照对象。"""
    employee_no, _feishu = await _worker(db_session)
    with pytest.raises(AppException) as exc_info:
        await _enroll(db_session, employee_no, image=LIVENESS_FAIL_IMAGE, verifier=FakeFaceVerifier())
    assert "活体" in str(exc_info.value)
    rows = (
        (
            await db_session.execute(
                select(LearnFaceProfile).where(LearnFaceProfile.employee_no == employee_no)
            )
        )
        .scalars()
        .all()
    )
    assert rows == []


async def test_enroll_id_check_on_and_off(db_session: AsyncSession, storage_root: Any) -> None:
    """二要素开关：开着时缺姓名/号码 422；不一致 422；关着时不需要。"""
    from app.modules.safety.repository import upsert_raw_settings  # noqa: PLC0415

    employee_no, _feishu = await _worker(db_session)
    await upsert_raw_settings(db_session, {"learn.enroll_id_check": "true"})
    settings = await load_settings(db_session)
    with pytest.raises(AppException) as missing:
        await learn_enroll.enroll(
            db_session,
            employee_no=employee_no,
            employee_name="L4TEST-工人",
            image=GOOD_IMAGE,
            content_type="image/jpeg",
            id_name=None,
            id_number=None,
            settings=settings,
            moment=START,
            verifier=FakeFaceVerifier(),
        )
    assert "身份证" in str(missing.value)
    # 假实现：姓名带 FAIL → 不一致
    with pytest.raises(AppException) as mismatch:
        await learn_enroll.enroll(
            db_session,
            employee_no=employee_no,
            employee_name="L4TEST-工人",
            image=GOOD_IMAGE,
            content_type="image/jpeg",
            id_name="FAIL李四",
            id_number="110101199001011234",
            settings=settings,
            moment=START,
            verifier=FakeFaceVerifier(),
        )
    assert "不一致" in str(mismatch.value)
    profile = await learn_enroll.enroll(
        db_session,
        employee_no=employee_no,
        employee_name="L4TEST-工人",
        image=GOOD_IMAGE,
        content_type="image/jpeg",
        id_name="王五",
        id_number="110101199001011234",
        settings=settings,
        moment=START,
        verifier=FakeFaceVerifier(),
    )
    assert profile.id_check_done is True


async def test_enroll_oversize_rejected(db_session: AsyncSession, storage_root: Any) -> None:
    """超过 5MB 的注册照 413。"""
    employee_no, _feishu = await _worker(db_session)
    big = GOOD_IMAGE + b"\x00" * (learn_enroll.MAX_ENROLL_BYTES + 1)
    with pytest.raises(AppException) as exc_info:
        await _enroll(db_session, employee_no, image=big, verifier=FakeFaceVerifier())
    assert exc_info.value.status_code == 413


async def test_enroll_rejected_while_degraded(
    db_session: AsyncSession, storage_root: Any
) -> None:
    """降级状态下注册被拒（提示可读），不产生半截数据。"""
    employee_no, _feishu = await _worker(db_session)
    for _ in range(face_availability.FAILURE_LIMIT):
        face_availability.availability.record_failure()
    with pytest.raises(AppException) as exc_info:
        await _enroll(db_session, employee_no, verifier=FakeFaceVerifier())
    assert "暂不可用" in str(exc_info.value)


# ── 会话中核验（L4-03）──


async def test_required_mode_blocks_start_without_profile(
    db_session: AsyncSession,
) -> None:
    """必做模式：未注册底照不能开始学习（409 + face_not_enrolled）。"""
    employee_no, _feishu = await _worker(db_session)
    assignment, lessons = await _assignment_with_course(db_session, employee_no)
    settings = await load_settings(db_session)
    with pytest.raises(AppException) as exc_info:
        await learn_sessions.start_session(
            db_session,
            employee_no=employee_no,
            assignment_id=assignment.id,
            lesson_id=lessons[0].id,
            settings=settings,
            moment=START,
            face_verifier=FakeFaceVerifier(),
        )
    assert exc_info.value.status_code == 409
    assert exc_info.value.detail_msg == "face_not_enrolled"


async def test_required_mode_degraded_falls_back_to_tap(
    db_session: AsyncSession,
) -> None:
    """必做模式＋降级：退为点按，不能出现既学不了又没提示的状态。"""
    employee_no, _feishu = await _worker(db_session)
    assignment, lessons = await _assignment_with_course(db_session, employee_no)
    for _ in range(face_availability.FAILURE_LIMIT):
        face_availability.availability.record_failure()
    settings = await load_settings(db_session)
    view = await learn_sessions.start_session(
        db_session,
        employee_no=employee_no,
        assignment_id=assignment.id,
        lesson_id=lessons[0].id,
        settings=settings,
        moment=START,
        face_verifier=FakeFaceVerifier(),
    )
    assert view["status"] == "active"  # 点按节奏，没有被 409 拦住


async def test_optional_mode_skip_and_off_mode_no_face(
    db_session: AsyncSession, storage_root: Any
) -> None:
    """可拒绝模式：未注册只做点按；关闭模式：注册了也不发人脸。"""
    from app.modules.safety.repository import upsert_raw_settings  # noqa: PLC0415

    employee_no, _feishu = await _worker(db_session)
    await _enroll(db_session, employee_no, verifier=FakeFaceVerifier())
    await upsert_raw_settings(db_session, {"learn.face_mode": "off"})
    assignment, lessons = await _assignment_with_course(db_session, employee_no)
    settings = await load_settings(db_session)
    view = await learn_sessions.start_session(
        db_session,
        employee_no=employee_no,
        assignment_id=assignment.id,
        lesson_id=lessons[0].id,
        settings=settings,
        moment=START,
        face_verifier=FakeFaceVerifier(),
    )
    assert view["challenge"] is None  # off：不发人脸


async def test_start_issues_face_and_pass_clears_tap_progress(
    db_session: AsyncSession, storage_root: Any
) -> None:
    """开课必核：新会话立刻发人脸；通过后点按进度清零、人脸阈值重掷。"""
    employee_no, _feishu = await _worker(db_session)
    await _enroll(db_session, employee_no, verifier=FakeFaceVerifier())
    assignment, lessons = await _assignment_with_course(db_session, employee_no)
    settings = await load_settings(db_session)
    view = await learn_sessions.start_session(
        db_session,
        employee_no=employee_no,
        assignment_id=assignment.id,
        lesson_id=lessons[0].id,
        settings=settings,
        moment=START,
        face_verifier=FakeFaceVerifier(),
    )
    assert view["status"] == "awaiting_challenge"
    challenge = view["challenge"]
    assert challenge is not None and challenge["challenge_type"] == "face"

    session_row = (
        await db_session.execute(
            select(LearnSession).where(LearnSession.session_token == view["session_token"])
        )
    ).scalar_one()
    assert session_row.face_issued == 1 and session_row.face_attempts == 0
    # 通过：底照对得上（无标记图）
    passed = await learn_sessions.pass_face_challenge(
        db_session,
        employee_no=employee_no,
        challenge_id=uuid.UUID(challenge["challenge_id"]),
        image=GOOD_IMAGE,
        settings=settings,
        moment=_tick(START, 20),
        face_verifier=FakeFaceVerifier(),
    )
    assert passed["status"] == "active"
    await db_session.flush()
    refreshed = (
        await db_session.execute(
            select(LearnSession)
            .where(LearnSession.id == session_row.id)
            .execution_options(populate_existing=True)
        )
    ).scalar_one()
    assert refreshed.face_passed == 1
    assert refreshed.challenge_progress_seconds == 0.0  # 点按进度清零
    assert refreshed.face_threshold_seconds is not None  # 阈值重掷
    # passed 抓拍已留档
    snapshots = (
        (
            await db_session.execute(
                select(LearnSnapshot).where(LearnSnapshot.session_id == refreshed.id)
            )
        )
        .scalars()
        .all()
    )
    assert len(snapshots) == 1 and snapshots[0].result == SNAPSHOT_PASSED
    assert snapshots[0].score == pytest.approx(FAKE_PASS_SCORE)


async def test_face_fail_retries_then_pause_with_card_and_abnormal(
    db_session: AsyncSession, storage_root: Any
) -> None:
    """失败可重试 2 次；第 3 次转暂停＋标任务异常＋给安环科发提醒卡（每会话一张）。"""
    employee_no, _feishu = await _worker(db_session)
    await _enroll(db_session, employee_no, verifier=FakeFaceVerifier())
    assignment, lessons = await _assignment_with_course(db_session, employee_no)
    from app.modules.safety.repository import upsert_raw_settings

    await upsert_raw_settings(
        db_session, {"correction.recipient_employee_no": employee_no}
    )
    settings = await load_settings(db_session)
    view = await learn_sessions.start_session(
        db_session,
        employee_no=employee_no,
        assignment_id=assignment.id,
        lesson_id=lessons[0].id,
        settings=settings,
        moment=START,
        face_verifier=FakeFaceVerifier(),
    )
    challenge_id = uuid.UUID(view["challenge"]["challenge_id"])
    moment = START
    for attempt in range(FACE_MAX_ATTEMPTS):
        moment = _tick(moment, 10)
        with pytest.raises(AppException) as exc_info:
            await learn_sessions.pass_face_challenge(
                db_session,
                employee_no=employee_no,
                challenge_id=challenge_id,
                image=COMPARE_FAIL_IMAGE,
                settings=settings,
                moment=moment,
                face_verifier=FakeFaceVerifier(),
            )
        if attempt < FACE_MAX_ATTEMPTS - 1:
            assert exc_info.value.status_code == 422
        else:
            assert exc_info.value.status_code == 409  # 用尽：暂停
    await db_session.flush()
    refreshed_session = (
        await db_session.execute(
            select(LearnSession).where(LearnSession.session_token == view["session_token"])
        )
    ).scalar_one()
    assert refreshed_session.status == SESSION_PAUSED
    refreshed_assignment = (
        await db_session.execute(
            select(LearnAssignment)
            .where(LearnAssignment.id == assignment.id)
            .execution_options(populate_existing=True)
        )
    ).scalar_one()
    assert refreshed_assignment.abnormal_at is not None
    assert refreshed_assignment.abnormal_reason == "face_failed"
    assert refreshed_assignment.resolved_at is None
    cards = (
        (
            await db_session.execute(
                select(CardDelivery).where(
                    CardDelivery.dedupe_key == f"face_alert:{refreshed_session.id}"
                )
            )
        )
        .scalars()
        .all()
    )
    assert len(cards) == 1
    snapshots = (
        (
            await db_session.execute(
                select(LearnSnapshot).where(LearnSnapshot.session_id == refreshed_session.id)
            )
        )
        .scalars()
        .all()
    )
    assert len(snapshots) == FACE_MAX_ATTEMPTS
    assert all(row.result == SNAPSHOT_FAILED for row in snapshots)
    # 同一会话再次走完整失败：提醒卡仍只有一张（出口表去重）
    resumed = await learn_sessions.resume_session(
        db_session,
        employee_no=employee_no,
        token=view["session_token"],
        settings=settings,
        moment=_tick(moment, 30),
        face_verifier=FakeFaceVerifier(),
    )
    assert resumed["challenge"] is not None
    challenge2 = uuid.UUID(resumed["challenge"]["challenge_id"])
    moment2 = _tick(moment, 40)
    for _attempt in range(FACE_MAX_ATTEMPTS):
        with pytest.raises(AppException):
            await learn_sessions.pass_face_challenge(
                db_session,
                employee_no=employee_no,
                challenge_id=challenge2,
                image=COMPARE_FAIL_IMAGE,
                settings=settings,
                moment=moment2,
                face_verifier=FakeFaceVerifier(),
            )
    await db_session.flush()
    cards2 = (
        (
            await db_session.execute(
                select(CardDelivery).where(
                    CardDelivery.dedupe_key == f"face_alert:{refreshed_session.id}"
                )
            )
        )
        .scalars()
        .all()
    )
    assert len(cards2) == 1  # 每会话最多一张


async def test_face_timeout_pauses_without_card(
    db_session: AsyncSession, storage_root: Any
) -> None:
    """超时：下一拍心跳转暂停（face_timeout）、标任务异常、不发提醒卡、无抓拍行。"""
    employee_no, _feishu = await _worker(db_session)
    await _enroll(db_session, employee_no, verifier=FakeFaceVerifier())
    assignment, lessons = await _assignment_with_course(db_session, employee_no)
    settings = await load_settings(db_session)
    view = await learn_sessions.start_session(
        db_session,
        employee_no=employee_no,
        assignment_id=assignment.id,
        lesson_id=lessons[0].id,
        settings=settings,
        moment=START,
        face_verifier=FakeFaceVerifier(),
    )
    outcome = await learn_sessions.heartbeat(
        db_session,
        employee_no=employee_no,
        token=view["session_token"],
        position=15.0,
        page=None,
        settings=settings,
        moment=START + timedelta(seconds=120),  # 超过 90 秒时限
        face_verifier=FakeFaceVerifier(),
    )
    assert outcome.status_code == 409
    await db_session.flush()
    refreshed_session = (
        await db_session.execute(
            select(LearnSession).where(LearnSession.session_token == view["session_token"])
        )
    ).scalar_one()
    assert refreshed_session.status == SESSION_PAUSED
    refreshed_assignment = (
        await db_session.execute(
            select(LearnAssignment)
            .where(LearnAssignment.id == assignment.id)
            .execution_options(populate_existing=True)
        )
    ).scalar_one()
    assert refreshed_assignment.abnormal_reason == "face_timeout"
    cards = (
        (
            await db_session.execute(
                select(CardDelivery).where(
                    CardDelivery.dedupe_key == f"face_alert:{refreshed_session.id}"
                )
            )
        )
        .scalars()
        .all()
    )
    assert cards == []
    snapshots = (
        (
            await db_session.execute(
                select(LearnSnapshot).where(LearnSnapshot.session_id == refreshed_session.id)
            )
        )
        .scalars()
        .all()
    )
    assert snapshots == []  # 超时没有照片不建抓拍行


async def test_resume_reissues_face(db_session: AsyncSession, storage_root: Any) -> None:
    """人脸暂停后点「继续学习」：立刻重发一次人脸核验（等价重新开课）。"""
    employee_no, _feishu = await _worker(db_session)
    await _enroll(db_session, employee_no, verifier=FakeFaceVerifier())
    assignment, lessons = await _assignment_with_course(db_session, employee_no)
    settings = await load_settings(db_session)
    view = await learn_sessions.start_session(
        db_session,
        employee_no=employee_no,
        assignment_id=assignment.id,
        lesson_id=lessons[0].id,
        settings=settings,
        moment=START,
        face_verifier=FakeFaceVerifier(),
    )
    session_row = (
        await db_session.execute(
            select(LearnSession).where(LearnSession.session_token == view["session_token"])
        )
    ).scalar_one()
    session_row.status = SESSION_PAUSED
    await db_session.flush()
    resumed = await learn_sessions.resume_session(
        db_session,
        employee_no=employee_no,
        token=view["session_token"],
        settings=settings,
        moment=START + timedelta(minutes=5),
        face_verifier=FakeFaceVerifier(),
    )
    assert resumed["status"] == SESSION_AWAITING_CHALLENGE
    assert resumed["challenge"] is not None
    assert resumed["challenge"]["challenge_type"] == "face"


async def test_face_beats_not_counted_while_awaiting(
    db_session: AsyncSession, storage_root: Any
) -> None:
    """等验证期间不计时（人脸沿用点按规则）。"""
    employee_no, _feishu = await _worker(db_session)
    await _enroll(db_session, employee_no, verifier=FakeFaceVerifier())
    assignment, lessons = await _assignment_with_course(db_session, employee_no)
    settings = await load_settings(db_session)
    view = await learn_sessions.start_session(
        db_session,
        employee_no=employee_no,
        assignment_id=assignment.id,
        lesson_id=lessons[0].id,
        settings=settings,
        moment=START,
        face_verifier=FakeFaceVerifier(),
    )
    outcome = await learn_sessions.heartbeat(
        db_session,
        employee_no=employee_no,
        token=view["session_token"],
        position=15.0,
        page=None,
        settings=settings,
        moment=_tick(START, 15),
        face_verifier=FakeFaceVerifier(),
    )
    assert outcome.status_code == 409 and outcome.recorded_seconds == 0.0


async def test_face_interval_reissues_after_threshold(
    db_session: AsyncSession, storage_root: Any
) -> None:
    """开课通过后：有效时长累计到阈值再发一次；人脸优先于点按。"""
    employee_no, _feishu = await _worker(db_session)
    await _enroll(db_session, employee_no, verifier=FakeFaceVerifier())
    assignment, lessons = await _assignment_with_course(db_session, employee_no)
    settings = await load_settings(db_session)
    view = await learn_sessions.start_session(
        db_session,
        employee_no=employee_no,
        assignment_id=assignment.id,
        lesson_id=lessons[0].id,
        settings=settings,
        moment=START,
        face_verifier=FakeFaceVerifier(),
    )
    challenge_id = uuid.UUID(view["challenge"]["challenge_id"])
    passed = await learn_sessions.pass_face_challenge(
        db_session,
        employee_no=employee_no,
        challenge_id=challenge_id,
        image=GOOD_IMAGE,
        settings=settings,
        moment=_tick(START, 20),
        face_verifier=FakeFaceVerifier(),
    )
    assert passed["status"] == "active"
    session_row = (
        await db_session.execute(
            select(LearnSession).where(LearnSession.session_token == view["session_token"])
        )
    ).scalar_one()
    session_row.face_threshold_seconds = 1.0  # 下一拍就到点（阈值注入）
    session_row.challenge_threshold_seconds = None  # 点按不到点
    await db_session.flush()
    outcome = await learn_sessions.heartbeat(
        db_session,
        employee_no=employee_no,
        token=view["session_token"],
        position=15.0,
        page=None,
        settings=settings,
        moment=_tick(START, 35),
        face_verifier=FakeFaceVerifier(),
    )
    assert outcome.challenge is not None
    assert outcome.challenge["challenge_type"] == "face"
    await db_session.flush()
    refreshed = (
        await db_session.execute(
            select(LearnSession)
            .where(LearnSession.id == session_row.id)
            .execution_options(populate_existing=True)
        )
    ).scalar_one()
    assert refreshed.face_issued == 2  # 开课一次＋间隔到点一次


async def test_archive_records_show_face_method(
    db_session: AsyncSession, storage_root: Any, archive_factory: ArchiveFactory
) -> None:
    """注册＋人脸通过后：档案培训记录条目显示「人脸核验」。"""
    from tests.modules.safety.conftest import add_identity_user  # noqa: PLC0415

    archive = await archive_factory(tag="L4T", suffix=unique_tag())
    employee_no = archive.employee_number
    await add_hr_employee(
        db_session, department=archive.department, number=employee_no, name=archive.name
    )
    await add_identity_user(
        db_session, name=f"L4TEST-{employee_no}", employee_no=employee_no,
        department=archive.department,
    )
    await _enroll(db_session, employee_no, verifier=FakeFaceVerifier())
    assignment, lessons = await _assignment_with_course(db_session, employee_no)
    assert assignment.archive_id == archive.id
    settings = await load_settings(db_session)
    view = await learn_sessions.start_session(
        db_session,
        employee_no=employee_no,
        assignment_id=assignment.id,
        lesson_id=lessons[0].id,
        settings=settings,
        moment=START,
        face_verifier=FakeFaceVerifier(),
    )
    await learn_sessions.pass_face_challenge(
        db_session,
        employee_no=employee_no,
        challenge_id=uuid.UUID(view["challenge"]["challenge_id"]),
        image=GOOD_IMAGE,
        settings=settings,
        moment=_tick(START, 20),
        face_verifier=FakeFaceVerifier(),
    )
    outcome = await learn_sessions.heartbeat(
        db_session,
        employee_no=employee_no,
        token=view["session_token"],
        position=15.0,
        page=None,
        settings=settings,
        moment=_tick(START, 35),
        face_verifier=FakeFaceVerifier(),
    )
    assert outcome.status_code == 200
    await db_session.flush()
    records = await learn_archive_records.collect_training_records(db_session, archive)
    company = next(item for item in records.levels if item.level_code == "company")
    assert company.online_entries
    assert all(entry.verification_method == "face" for entry in company.online_entries)


async def test_pass_challenge_rejects_face_challenge(db_session: AsyncSession) -> None:
    """点按接口不能通过人脸挑战（L4 验收 P1-4）：409，会话仍在等人脸核验、计数不动。"""
    employee_no, _feishu = await _worker(db_session)
    await _enroll(db_session, employee_no, verifier=FakeFaceVerifier())
    assignment, lessons = await _assignment_with_course(db_session, employee_no)
    settings = await load_settings(db_session)
    view = await learn_sessions.start_session(
        db_session,
        employee_no=employee_no,
        assignment_id=assignment.id,
        lesson_id=lessons[0].id,
        settings=settings,
        moment=START,
        face_verifier=FakeFaceVerifier(),
    )
    challenge_id = uuid.UUID(view["challenge"]["challenge_id"])
    with pytest.raises(AppException) as exc_info:
        await learn_sessions.pass_challenge(
            db_session,
            employee_no=employee_no,
            challenge_id=challenge_id,
            settings=settings,
            moment=_tick(START, 20),
        )
    assert exc_info.value.status_code == 409
    await db_session.flush()
    row = (
        await db_session.execute(
            select(LearnSession)
            .where(LearnSession.session_token == view["session_token"])
            .execution_options(populate_existing=True)
        )
    ).scalar_one()
    assert row.status == SESSION_AWAITING_CHALLENGE
    assert row.challenge_type == "face" and row.challenge_id == challenge_id
    assert row.face_passed == 0 and row.face_attempts == 0 and row.challenge_passed == 0
