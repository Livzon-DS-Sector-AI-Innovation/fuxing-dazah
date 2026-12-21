"""底照注册（L4-02）：授权留痕、拍照注册（静态活体＋可选二要素）、管理员重置。

人脸照片是敏感个人信息：对象只存私有前缀 ``safety/learn/face/`` 下；
身份证号码只随请求发给腾讯云核验，不落库、不写日志（Q3 甲）。
一个人只有一条有效底照（部分唯一索引：工号 where 未删除）；注册后工人
不能自己重注册，由管理员在台账「重置底照」（必填原因、留痕、删旧对象）。
"""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Sequence
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppException
from app.modules.safety.constants import (
    EVENT_FACE_CONSENT_ACCEPTED,
    EVENT_FACE_PROFILE_RESET,
)
from app.modules.safety.models import LearnEvent, LearnFaceProfile
from app.modules.safety.service.change_log import Operator, record_change
from app.modules.safety.service.config import SafetySettings
from app.modules.safety.service.learn_face import (
    FaceServiceError,
    FaceVerifier,
    face_state,
)
from app.modules.safety.service.learn_face.consent_text import consent_payload
from app.modules.safety.service.learn_face.fake import (
    COMPARE_FAIL_MARKER,
    LIVENESS_FAIL_MARKER,
)

logger = logging.getLogger(__name__)

#: 底照对象键前缀（模块私有上传前缀清单里的 safety 不会被公共静态挂载暴露）
FACE_OBJECT_PREFIX = "learn/face"
#: 后端兜底的大小上限（前端已压缩到 ≤2MB）
MAX_ENROLL_BYTES = 5 * 1024 * 1024
#: 接受的图片类型（content_type 前缀）
_ALLOWED_CONTENT_TYPES = ("image/jpeg", "image/png")

ENTITY_LEARN_FACE_PROFILE = "learn_face_profile"


async def get_profile(db: AsyncSession, employee_no: str) -> LearnFaceProfile | None:
    """这个人的有效底照（未删除）。"""
    return (
        await db.execute(
            select(LearnFaceProfile).where(
                LearnFaceProfile.employee_no == employee_no,
                LearnFaceProfile.is_deleted.is_(False),
            )
        )
    ).scalar_one_or_none()


async def active_profile_nos(
    db: AsyncSession, employee_nos: Sequence[str]
) -> set[str]:
    """这批工号里有有效底照行的集合（批量判断「已注册」用，不读图片）。"""
    if not employee_nos:
        return set()
    rows = (
        await db.execute(
            select(LearnFaceProfile.employee_no).where(
                LearnFaceProfile.employee_no.in_(employee_nos),
                LearnFaceProfile.is_deleted.is_(False),
            )
        )
    ).all()
    return {row[0] for row in rows}


async def has_base_photo(db: AsyncSession, employee_no: str) -> bool:
    """这个人当前有没有可用底照（照片库照片或自拍注册任一）。"""
    from app.modules.safety.service import learn_face_library  # noqa: PLC0415

    if await learn_face_library.has_live_photo(db, employee_no):
        return True
    return await get_profile(db, employee_no) is not None


async def read_base_photo(profile: LearnFaceProfile) -> bytes | None:
    """读底照原字节（比对前用；对象缺失时 None——按「底照不可用」处理）。"""
    from app.modules.safety.service import learn_media_store  # noqa: PLC0415

    stored = await learn_media_store.read_bytes(profile.photo_object_key)
    return stored[0] if stored is not None else None


async def enroll_state(
    db: AsyncSession, *, employee_no: str, settings: SafetySettings
) -> dict[str, Any]:
    """注册页首屏数据：授权文本（版本＋哈希）、是否已注册、模式、降级提示。"""
    _verifier, reason = await face_state(db, settings)
    has_photo = await has_base_photo(db, employee_no)
    payload = consent_payload()
    return {
        "consent": {
            "version": payload.version,
            "notice": payload.notice,
            "consent": payload.consent,
            "sha256": payload.sha256,
        },
        "enrolled": has_photo,
        "face_mode": settings.learn_face_mode,
        "liveness_enabled": settings.learn_face_liveness,
        "id_check_enabled": settings.learn_enroll_id_check,
        "warning": reason,
    }


async def accept_consent(
    db: AsyncSession,
    *,
    employee_no: str,
    moment: datetime,
) -> str:
    """同意授权：写留痕事件（工号、版本、文本哈希、时刻）；返回版本号。"""
    payload = consent_payload()
    db.add(
        LearnEvent(
            employee_no=employee_no,
            assignment_id=None,
            session_id=None,
            event_type=EVENT_FACE_CONSENT_ACCEPTED,
            detail=f'{{"version": "{payload.version}", "sha256": "{payload.sha256}"}}',
            created_at=moment,
        )
    )
    await db.flush()
    return payload.version


async def enroll(
    db: AsyncSession,
    *,
    employee_no: str,
    employee_name: str,
    image: bytes,
    content_type: str,
    id_name: str | None,
    id_number: str | None,
    settings: SafetySettings,
    moment: datetime,
    verifier: FaceVerifier | None = None,
) -> LearnFaceProfile:
    """注册底照：活体（可选）→ 二要素（可选）→ 落库（旧的软删）→ 存对象。

    已有有效底照 → 409（重注册只能由管理员重置后进行）。降级时拒绝注册
    （工人本来就不需要底照），错误信息可读。
    """
    if len(image) > MAX_ENROLL_BYTES:
        raise AppException(status_code=413, message="照片太大，请重拍后上传（不超过 5MB）")
    if not content_type.startswith(_ALLOWED_CONTENT_TYPES):
        raise AppException(status_code=422, message="只支持 JPG 或 PNG 照片")
    existing = await get_profile(db, employee_no)
    if existing is not None:
        raise AppException(status_code=409, message="已注册过底照；如需更换请联系管理员重置")

    resolved, reason = await face_state(db, settings, verifier=verifier)
    if reason is not None:
        raise AppException(status_code=409, message=f"人脸核验暂不可用：{reason}")

    try:
        if settings.learn_face_liveness:
            liveness = await resolved.check_liveness(image)
            if not liveness.passed:
                raise AppException(status_code=422, message="活体检测没有通过，请在光线好的地方重拍")
        if settings.learn_enroll_id_check:
            if not id_name or not id_number:
                raise AppException(status_code=422, message="请填写姓名和身份证号")
            id_result = await resolved.verify_id(id_name, id_number)
            if not id_result.passed:
                raise AppException(status_code=422, message="姓名与身份证号核验不一致，请检查后重试")
    except FaceServiceError as error:
        _record_service_error(error)
        raise AppException(status_code=502, message="人脸核验服务暂时不可用，请稍后再试") from error

    photo_sha = hashlib.sha256(image).hexdigest()
    profile = LearnFaceProfile(
        employee_no=employee_no,
        employee_name=employee_name,
        consent_version=consent_payload().version,
        consent_sha256=consent_payload().sha256,
        photo_object_key="",  # flush 拿到 id 后再写真实键
        photo_sha256=photo_sha,
        id_check_done=bool(settings.learn_enroll_id_check),
        enrolled_at=moment,
    )
    db.add(profile)
    await db.flush()
    profile.photo_object_key = f"{FACE_OBJECT_PREFIX}/{profile.id.hex}.jpg"
    await db.flush()
    from app.modules.safety.service import learn_media_store  # noqa: PLC0415

    await learn_media_store.store_bytes(profile.photo_object_key, image, "image/jpeg")
    logger.info(
        "safety 底照注册成功：%s（二要素 %s）", employee_no, "已核" if profile.id_check_done else "未核"
    )
    return profile


async def reset_face_profile(
    db: AsyncSession,
    *,
    employee_no: str,
    reason: str,
    operator: Operator,
    moment: datetime,
) -> None:
    """管理员重置底照：软删＋删对象＋留痕；之后工人可重新注册。"""
    profile = await get_profile(db, employee_no)
    if profile is None:
        raise AppException(status_code=404, message="这个人没有注册底照")
    if not reason.strip():
        raise AppException(status_code=422, message="重置底照必须填写原因")
    profile.is_deleted = True
    await db.flush()
    from app.modules.safety.service import learn_media_store  # noqa: PLC0415

    failed = await learn_media_store.delete_keys([profile.photo_object_key])
    if failed:
        logger.warning("safety 底照对象删除失败（下次重置再试）：%s", failed[0])
    db.add(
        LearnEvent(
            employee_no=employee_no,
            assignment_id=None,
            session_id=None,
            event_type=EVENT_FACE_PROFILE_RESET,
            detail=f"管理员重置底照，原因：{reason.strip()[:200]}",
            created_at=moment,
        )
    )
    await record_change(
        db,
        archive_id=None,
        entity=ENTITY_LEARN_FACE_PROFILE,
        entity_id=str(profile.id),
        field_name="reset",
        old_value=None,
        new_value=f"重置底照（原因：{reason.strip()[:100]}）",
        operator=operator,
        reason="人脸底照管理",
    )
    await db.flush()


def _record_service_error(error: FaceServiceError) -> None:
    """核验服务失败记账：可重试错误进降级窗口（配置错误也记，方便排查）。"""
    from app.modules.safety.service.learn_face import face_availability  # noqa: PLC0415

    face_availability.availability.record_failure()
    logger.warning("safety 人脸核验服务失败：%s", error)


# 测试标记直接复用 fake 包的常量（导入即用，避免测试 import 内部路径）
__all__ = [
    "COMPARE_FAIL_MARKER",
    "LIVENESS_FAIL_MARKER",
    "accept_consent",
    "enroll",
    "enroll_state",
    "get_profile",
    "reset_face_profile",
]
