"""员工人脸照片库（L4b）：开放上传接口登记照片，核验底照从照片库取。

照片库是底照的公司来源：外部系统（HR/安环科）经 X-API-Key 开放接口按工号上传
照片（字节存 `learn_face_library.photo_data`），上传即接管这个人的核验底照
（`learn_face_profiles.photo_source=library`）；之后的会话人脸核验直接用它，
工人无需自拍注册。照片库没有照片的员工：无底照 → 退为点按，不拦学习。

外部行为经服务函数与 HTTP 接口观察：真实库＋回滚事务；开放上传接口的鉴权走
环境变量（测试里 monkeypatch 设置，密钥不落盘不打印）。
"""

from __future__ import annotations

import hashlib
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppException
from app.modules.safety.models import LearnFaceLibrary, LearnFaceProfile
from app.modules.safety.service import learn_face_library, learn_sessions
from app.modules.safety.service.change_log import Operator
from app.modules.safety.service.config import load_settings
from app.modules.safety.service.learn_face.fake import (
    FakeFaceVerifier,
)
from tests.modules.safety.conftest import (
    add_hr_employee,
    add_identity_user,
    unique_tag,
)
from tests.modules.safety.test_learn_face import (
    COMPARE_FAIL_IMAGE,
    GOOD_IMAGE,
)
from tests.modules.safety.test_learn_sessions import START, _course_with_lessons

TEST_API_KEY = "lib-test-key-123"


async def _worker(db_session: AsyncSession) -> str:
    """造一名有平台账号的在职员工，返回工号。"""
    employee_no = await add_hr_employee(
        db_session,
        department=f"L4LIB-车间{unique_tag()}",
        number=f"L4LIB-{unique_tag()}",
        name=f"L4LIB-工人{unique_tag()}",
    )
    await add_identity_user(
        db_session,
        name=f"L4LIB-{employee_no}",
        employee_no=employee_no,
        department="L4LIB-车间",
    )
    return employee_no


async def _assignment_with_course(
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


# ── 服务层：上传/替换/删除 ──


async def test_upload_stores_bytes_in_db_and_syncs_profile(
    db_session: AsyncSession, storage_root: Any
) -> None:
    """上传照片：字节存数据库、行带 sha/版本；底照同步为照片库来源。"""
    employee_no = await _worker(db_session)
    row, replaced = await learn_face_library.upload_photo(
        db_session,
        employee_no=employee_no,
        image=GOOD_IMAGE,
        source="hr_sync",
        moment=START,
    )
    await db_session.flush()
    assert replaced is False
    assert row.version == 1
    assert row.content_type == "image/jpeg"
    assert row.size_bytes == len(GOOD_IMAGE)
    assert row.photo_sha256 == hashlib.sha256(GOOD_IMAGE).hexdigest()
    assert row.employee_name.startswith("L4LIB-工人")

    stored = await db_session.execute(
        select(LearnFaceLibrary.photo_data).where(LearnFaceLibrary.id == row.id)
    )
    assert bytes(stored.scalar_one()) == GOOD_IMAGE

    profile = (
        await db_session.execute(
            select(LearnFaceProfile).where(LearnFaceProfile.employee_no == employee_no)
        )
    ).scalar_one()
    assert profile.photo_source == "library"
    assert profile.source_ref == str(row.id)
    assert profile.photo_sha256 == row.photo_sha256
    assert profile.consent_version == "photo-library/v1"


async def test_reupload_replaces_and_bumps_version(
    db_session: AsyncSession, storage_root: Any
) -> None:
    """重新上传：旧行软删留档、新行版本加一；底照对象跟着换。"""
    employee_no = await _worker(db_session)
    row1, _ = await learn_face_library.upload_photo(
        db_session, employee_no=employee_no, image=GOOD_IMAGE, moment=START
    )
    image2 = GOOD_IMAGE + b"-v2"
    row2, replaced = await learn_face_library.upload_photo(
        db_session, employee_no=employee_no, image=image2, moment=START
    )
    await db_session.flush()
    assert replaced is True
    assert row2.version == 2 and row2.photo_sha256 == hashlib.sha256(image2).hexdigest()

    rows = (
        (
            await db_session.execute(
                select(LearnFaceLibrary).where(LearnFaceLibrary.employee_no == employee_no)
            )
        )
        .scalars()
        .all()
    )
    assert len(rows) == 2
    assert {row.version: row.is_deleted for row in rows} == {1: True, 2: False}
    live = await learn_face_library.get_live_photo(db_session, employee_no)
    assert live is not None and live.version == 2

    profile = (
        await db_session.execute(
            select(LearnFaceProfile).where(LearnFaceProfile.employee_no == employee_no)
        )
    ).scalar_one()
    assert profile.photo_sha256 == row2.photo_sha256


async def test_same_photo_reupload_is_idempotent(db_session: AsyncSession) -> None:
    """同内容重传（sha 一致）：幂等，不建新版本行。"""
    employee_no = await _worker(db_session)
    row1, replaced1 = await learn_face_library.upload_photo(
        db_session, employee_no=employee_no, image=GOOD_IMAGE, moment=START
    )
    row2, replaced2 = await learn_face_library.upload_photo(
        db_session, employee_no=employee_no, image=GOOD_IMAGE, moment=START
    )
    assert replaced1 is False and replaced2 is False
    assert row2.id == row1.id and row2.version == 1


async def test_upload_rejects_bad_input(db_session: AsyncSession) -> None:
    """校验：空工号/空照片 422；超 5MB 413；不是 JPG/PNG 422；工号不在 HR 404。"""
    employee_no = await _worker(db_session)
    with pytest.raises(AppException) as empty_no:
        await learn_face_library.upload_photo(
            db_session, employee_no="  ", image=GOOD_IMAGE
        )
    assert empty_no.value.status_code == 422
    with pytest.raises(AppException) as empty_image:
        await learn_face_library.upload_photo(
            db_session, employee_no=employee_no, image=b""
        )
    assert empty_image.value.status_code == 422
    oversize = GOOD_IMAGE + b"\x00" * (learn_face_library.MAX_PHOTO_BYTES + 1)
    with pytest.raises(AppException) as too_big:
        await learn_face_library.upload_photo(
            db_session, employee_no=employee_no, image=oversize
        )
    assert too_big.value.status_code == 413
    with pytest.raises(AppException) as bad_type:
        await learn_face_library.upload_photo(
            db_session, employee_no=employee_no, image=b"\x00\x01plain-text"
        )
    assert bad_type.value.status_code == 422
    with pytest.raises(AppException) as unknown_no:
        await learn_face_library.upload_photo(
            db_session, employee_no=f"L4LIB-ghost-{unique_tag()}", image=GOOD_IMAGE
        )
    assert unknown_no.value.status_code == 404
    rows = (
        (
            await db_session.execute(
                select(LearnFaceLibrary).where(LearnFaceLibrary.employee_no == employee_no)
            )
        )
        .scalars()
        .all()
    )
    assert rows == []  # 校验不通过什么都不落库


async def test_delete_photo_removes_library_and_profile(
    db_session: AsyncSession, storage_root: Any
) -> None:
    """删除照片：软删照片行并同步移除核验底照（底照行＋对象）；再删返回 False。"""
    from app.modules.safety.service import learn_enroll, learn_media_store

    employee_no = await _worker(db_session)
    await learn_face_library.upload_photo(
        db_session, employee_no=employee_no, image=GOOD_IMAGE, moment=START
    )
    profile = await learn_enroll.get_profile(db_session, employee_no)
    assert profile is not None
    object_key = profile.photo_object_key

    removed = await learn_face_library.delete_photo(
        db_session,
        employee_no=employee_no,
        operator=Operator.system(),
        moment=START,
        reason="照片不合格",
    )
    await db_session.flush()
    assert removed is True
    assert await learn_enroll.has_base_photo(db_session, employee_no) is False
    assert await learn_media_store.read_bytes(object_key) is None
    again = await learn_face_library.delete_photo(
        db_session, employee_no=employee_no, operator=Operator.system(), moment=START
    )
    assert again is False


async def test_selfie_profile_survives_library_delete(
    db_session: AsyncSession, storage_root: Any
) -> None:
    """先自拍注册后上传照片库：库照接管底照、自拍对象被清；删库照不影响自拍行。"""
    from app.modules.safety.service import learn_enroll, learn_media_store
    from tests.modules.safety.test_learn_face import LIVENESS_FAIL_IMAGE  # noqa: F401

    employee_no = await _worker(db_session)
    settings = await load_settings(db_session)
    selfie = await learn_enroll.enroll(
        db_session,
        employee_no=employee_no,
        employee_name="L4LIB-工人",
        image=GOOD_IMAGE,
        content_type="image/jpeg",
        id_name=None,
        id_number=None,
        settings=settings,
        moment=START,
        verifier=FakeFaceVerifier(),
    )
    await db_session.flush()
    selfie_key = selfie.photo_object_key

    await learn_face_library.upload_photo(
        db_session, employee_no=employee_no, image=GOOD_IMAGE + b"-lib", moment=START
    )
    await db_session.flush()
    profile = await learn_enroll.get_profile(db_session, employee_no)
    assert profile is not None and profile.photo_source == "library"
    assert await learn_media_store.read_bytes(selfie_key) is None  # 自拍对象已清

    await learn_face_library.delete_photo(
        db_session, employee_no=employee_no, operator=Operator.system(), moment=START
    )
    await db_session.flush()
    profiles = (
        (
            await db_session.execute(
                select(LearnFaceProfile).where(LearnFaceProfile.employee_no == employee_no)
            )
        )
        .scalars()
        .all()
    )
    assert all(row.is_deleted for row in profiles)  # 自拍行不复活；库照行同步移除


async def test_upload_writes_change_log(db_session: AsyncSession) -> None:
    """上传/删除都在变更记录里留痕（实体 learn_face_library，按工号）。"""
    from app.modules.safety.models import ArchiveChangeLog

    employee_no = await _worker(db_session)
    await learn_face_library.upload_photo(
        db_session, employee_no=employee_no, image=GOOD_IMAGE, moment=START
    )
    await learn_face_library.delete_photo(
        db_session, employee_no=employee_no, operator=Operator.system(), moment=START
    )
    await db_session.flush()
    rows = (
        (
            await db_session.execute(
                select(ArchiveChangeLog).where(
                    ArchiveChangeLog.entity == "learn_face_library",
                    ArchiveChangeLog.entity_id == employee_no,
                )
            )
        )
        .scalars()
        .all()
    )
    assert [(row.field_name, row.new_value) for row in rows] == [
        ("photo", hashlib.sha256(GOOD_IMAGE).hexdigest()),
        ("photo", None),
    ]


# ── 会话核验用照片库底照 ──


async def test_session_face_verification_uses_library_photo(
    db_session: AsyncSession, storage_root: Any
) -> None:
    """照片库上传后：开课即发人脸核验，比对用的是照片库照片（无需自拍注册）。"""
    employee_no = await _worker(db_session)
    assignment, lessons = await _assignment_with_course(db_session, employee_no)
    # 照片库里放一张带失败标记的照片：比对用的是它 → 提交正常照也会被拒
    await learn_face_library.upload_photo(
        db_session, employee_no=employee_no, image=COMPARE_FAIL_IMAGE, moment=START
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
    challenge = view["challenge"]
    assert challenge is not None and challenge["challenge_type"] == "face"

    from uuid import UUID

    from app.modules.safety.constants import SNAPSHOT_FAILED
    from app.modules.safety.models import LearnSnapshot

    with pytest.raises(AppException) as rejected:
        await learn_sessions.pass_face_challenge(
            db_session,
            employee_no=employee_no,
            challenge_id=UUID(str(challenge["challenge_id"])),
            image=GOOD_IMAGE,
            settings=settings,
            moment=START,
            face_verifier=FakeFaceVerifier(),
        )
    assert rejected.value.status_code == 422
    snapshot = (
        await db_session.execute(select(LearnSnapshot).limit(1))
    ).scalar_one()
    assert snapshot.result == SNAPSHOT_FAILED

    # 换成正常照片后：底照对象已更新，同一套提交流程通过
    await learn_face_library.upload_photo(
        db_session, employee_no=employee_no, image=GOOD_IMAGE, moment=START
    )
    passed = await learn_sessions.pass_face_challenge(
        db_session,
        employee_no=employee_no,
        challenge_id=UUID(str(challenge["challenge_id"])),
        image=GOOD_IMAGE,
        settings=settings,
        moment=START,
        face_verifier=FakeFaceVerifier(),
    )
    assert passed["status"] == "active"


async def test_no_base_photo_anywhere_falls_back_to_tap(
    db_session: AsyncSession,
) -> None:
    """照片库没有照片、也没有自拍注册：开课退为点按（不 409 拦人）。"""
    employee_no = await _worker(db_session)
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
    assert view["status"] == "active"
    assert view["challenge"] is None


# ── HTTP 契约 ──


class _KeySettings:
    """替代 get_settings 的桩：只带照片库开放接口密钥（get_settings 有 lru_cache，
    测试改环境变量读不到，按既有模式打模块内的引用）。"""

    def __init__(self, api_key: str) -> None:
        self.SAFETY_FACE_LIBRARY_API_KEY = api_key


def _patch_api_key(
    monkeypatch: pytest.MonkeyPatch, api_key: str
) -> None:
    monkeypatch.setattr(
        learn_face_library, "get_settings", lambda: _KeySettings(api_key)
    )


async def test_open_upload_requires_api_key(
    db_client: AsyncClient, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """开放上传接口：未配置密钥 503；密钥缺失/错误 401。"""
    url = "/api/v1/safety/learn/face-library/lib-emp"
    _patch_api_key(monkeypatch, "")
    res = await db_client.put(url, content=GOOD_IMAGE)
    assert res.status_code == 503, res.text
    _patch_api_key(monkeypatch, TEST_API_KEY)
    res = await db_client.put(url, content=GOOD_IMAGE)
    assert res.status_code == 401, res.text
    res = await db_client.put(
        url, content=GOOD_IMAGE, headers={"X-API-Key": "wrong-key"}
    )
    assert res.status_code == 401, res.text


async def test_open_upload_happy_path(
    db_client: AsyncClient,
    db_session: AsyncSession,
    storage_root: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """开放上传（HTTP）：正确密钥登记照片即生效，底照同步；重复上传返回 replaced。"""
    _patch_api_key(monkeypatch, TEST_API_KEY)
    employee_no = await _worker(db_session)
    headers = {"X-API-Key": TEST_API_KEY, "Content-Type": "image/jpeg"}
    url = f"/api/v1/safety/learn/face-library/{employee_no}?source=hr_sync&note=首批导入"

    res = await db_client.put(url, content=GOOD_IMAGE, headers=headers)
    assert res.status_code == 200, res.text
    body = res.json()["data"]
    assert body["replaced"] is False
    assert body["photo"]["employee_no"] == employee_no
    assert body["photo"]["version"] == 1
    assert body["photo"]["photo_sha256"] == hashlib.sha256(GOOD_IMAGE).hexdigest()
    assert body["photo"]["source"] == "hr_sync"
    assert "photo_data" not in body["photo"]

    res2 = await db_client.put(url, content=GOOD_IMAGE + b"-v2", headers=headers)
    assert res2.status_code == 200, res2.text
    assert res2.json()["data"]["replaced"] is True
    assert res2.json()["data"]["photo"]["version"] == 2


async def test_open_upload_rejects_bad_image(
    db_client: AsyncClient, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """开放上传（HTTP）：空照片 422；非图片 422；超限 413；工号不在 HR 404。"""
    _patch_api_key(monkeypatch, TEST_API_KEY)
    headers = {"X-API-Key": TEST_API_KEY}
    base = "/api/v1/safety/learn/face-library"

    res = await db_client.put(f"{base}/lib-emp", content=b"", headers=headers)
    assert res.status_code == 422, res.text
    res = await db_client.put(f"{base}/lib-emp", content=b"not-an-image", headers=headers)
    assert res.status_code == 422, res.text
    res = await db_client.put(
        f"{base}/lib-emp", content=GOOD_IMAGE + b"\x00" * 6 * 1024 * 1024, headers=headers
    )
    assert res.status_code == 413, res.text
    res = await db_client.put(
        f"{base}/lib-ghost-{unique_tag()}", content=GOOD_IMAGE, headers=headers
    )
    assert res.status_code == 404, res.text


async def test_face_library_admin_endpoints(
    db_client: AsyncClient, db_session: AsyncSession, storage_root: Any
) -> None:
    """管理端照片库接口：列表（分页/关键字）、看原图、删除；无权限 403。"""
    employee_no = await _worker(db_session)
    await learn_face_library.upload_photo(
        db_session, employee_no=employee_no, image=GOOD_IMAGE, source="hr_sync", moment=START
    )
    await db_session.flush()

    listed = await db_client.get("/api/v1/safety/learn/face-library?keyword=lib")
    assert listed.status_code == 200, listed.text
    page = listed.json()
    assert page["meta"]["total"] == 1
    item = page["data"][0]
    assert item["employee_no"] == employee_no
    assert item["profile_synced"] is True
    assert "photo_data" not in item

    image = await db_client.get(
        f"/api/v1/safety/learn/face-library/{employee_no}/photo"
    )
    assert image.status_code == 200, image.text
    assert image.headers["Cache-Control"] == "no-store"

    missing = await db_client.get("/api/v1/safety/learn/face-library/lib-ghost/photo")
    assert missing.status_code == 404, missing.text

    deleted = await db_client.delete(
        f"/api/v1/safety/learn/face-library/{employee_no}?reason=照片不合格"
    )
    assert deleted.status_code == 200, deleted.text
    listed_after = await db_client.get("/api/v1/safety/learn/face-library")
    assert listed_after.json()["meta"]["total"] == 0
    deleted_again = await db_client.delete(
        f"/api/v1/safety/learn/face-library/{employee_no}"
    )
    assert deleted_again.status_code == 404, deleted_again.text


async def test_face_library_endpoints_require_permissions(
    db_client: AsyncClient,
    db_session: AsyncSession,
    storage_root: Any,
) -> None:
    """无 learn 权限的登录用户：列表 403、删除 403（开放上传走密钥不受影响）。"""
    employee_no = await _worker(db_session)

    async def _no_perms(user_id: str, db: object) -> set[str]:
        return set()

    with pytest.MonkeyPatch.context() as ctx:
        ctx.setattr(
            "app.platform.permission.deps.get_user_permissions", _no_perms
        )
        listed = await db_client.get("/api/v1/safety/learn/face-library")
        assert listed.status_code == 403, listed.text
        deleted = await db_client.delete(
            f"/api/v1/safety/learn/face-library/{employee_no}"
        )
        assert deleted.status_code == 403, deleted.text
