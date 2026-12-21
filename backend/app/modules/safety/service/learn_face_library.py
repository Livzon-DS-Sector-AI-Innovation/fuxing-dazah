"""员工人脸照片库：照片字节存数据库，开放上传接口按工号登记/替换。

照片库解决「底照从哪来」：外部系统（HR/人事/安环科）经开放上传接口
（``X-API-Key`` 鉴权）按工号上传员工照片，上传即生效——`learn_face_profiles`
里这个人的有效底照被替换为照片库照片（``photo_source=library``），之后的
人脸核验（活体＋1:1 比对）直接用它，工人无需自拍注册。照片库没有照片的
员工：人脸核验不可用，自动降级为点按验证（也可以走原来的自拍注册）。

照片属敏感个人信息：字节只存 ``learn_face_library.photo_data``（数据库列），
同步出的核验底照对象在私有前缀 ``safety/learn/face/`` 下；接口返回一律不带
图片内容，不写日志、不落静态目录。

规则：
- 大小 ≤ 5MB；类型按字节头识别（JPEG/PNG），不是这两类一律 422；
- 同工号重新上传：旧行软删留档、版本号加一；同内容重传（sha 一致）幂等不建新行；
- 照片库照片删除（管理端）：软删照片行，并同步移除它的核验底照（底照行与
  对象），该员工回落点按验证，直到重新上传；
- 开放接口鉴权：``X-API-Key`` 与 ``SAFETY_FACE_LIBRARY_API_KEY`` 常量时间
  比对；密钥未配置＝接口未启用（503），不匹配＝401。
"""

from __future__ import annotations

import hashlib
import logging
import secrets
from collections.abc import Sequence
from datetime import datetime
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.exceptions import AppException
from app.core.time import now
from app.modules.hr import public_api as hr
from app.modules.safety.constants import (
    EVENT_FACE_PROFILE_RESET,
    PHOTO_SOURCE_LIBRARY,
)
from app.modules.safety.models import LearnEvent, LearnFaceLibrary, LearnFaceProfile
from app.modules.safety.service.change_log import Operator, record_change

logger = logging.getLogger(__name__)

#: 照片大小上限（与自拍注册一致：5MB）
MAX_PHOTO_BYTES = 5 * 1024 * 1024
#: 照片库变更记录的实体类型
ENTITY_LEARN_FACE_LIBRARY = "learn_face_library"
#: 照片库底照的授权版本（底照由公司照片库提供，区别于自拍注册的 face-consent/v1）
LIBRARY_CONSENT_VERSION = "photo-library/v1"


def detect_photo_content_type(data: bytes) -> str | None:
    """按字节头识别照片类型（不信上传方自报的 Content-Type）。

    JPEG 只认 SOI（``FF D8``）：字节头第三位随 APP 标记段而变，不固定是 FF。
    """
    if data.startswith(b"\xff\xd8"):
        return "image/jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    return None


def require_open_api_key(provided: str | None) -> None:
    """开放上传接口鉴权：``X-API-Key`` 与配置的密钥常量时间比对。

    密钥未配置＝接口未启用（503，避免暴露一个永远 401 的开放入口）；
    缺失或不匹配＝401。
    """
    raw = (get_settings().SAFETY_FACE_LIBRARY_API_KEY or "").strip()
    valid = {part.strip() for part in raw.split(",") if part.strip()}
    if not valid:
        raise AppException(
            status_code=503,
            message="照片库上传接口未启用（未配置 SAFETY_FACE_LIBRARY_API_KEY）",
        )
    if not provided or not any(secrets.compare_digest(provided, key) for key in valid):
        raise AppException(
            status_code=401, message="照片库上传接口鉴权失败：X-API-Key 缺失或不正确"
        )


async def has_live_photo(db: AsyncSession, employee_no: str) -> bool:
    """这个人当前在照片库里有没有有效照片（不读图片字节）。"""
    stmt = select(LearnFaceLibrary.id).where(
        LearnFaceLibrary.employee_no == employee_no,
        LearnFaceLibrary.is_deleted.is_(False),
    )
    return (await db.execute(stmt)).scalar_one_or_none() is not None


async def live_photo_nos(db: AsyncSession, employee_nos: Sequence[str]) -> set[str]:
    """这批工号里有有效照片库照片的集合（台账/档案记录的「有底照」判断用）。"""
    if not employee_nos:
        return set()
    stmt = select(LearnFaceLibrary.employee_no).where(
        LearnFaceLibrary.employee_no.in_(employee_nos),
        LearnFaceLibrary.is_deleted.is_(False),
    )
    return {row[0] for row in (await db.execute(stmt)).all()}


async def get_live_photo(db: AsyncSession, employee_no: str) -> LearnFaceLibrary | None:
    """这个人的有效照片（含图片字节；查看原图/比对用）。"""
    return (
        await db.execute(
            select(LearnFaceLibrary).where(
                LearnFaceLibrary.employee_no == employee_no,
                LearnFaceLibrary.is_deleted.is_(False),
            )
        )
    ).scalar_one_or_none()


async def _sync_profile_from_photo(
    db: AsyncSession, photo: LearnFaceLibrary, *, moment: datetime
) -> LearnFaceProfile:
    """把照片库照片同步成这个人的有效核验底照（photo_source=library）。

    已有底照行就原行接管（自拍对象同步删除，避免留敏感文件）；没有就新建。
    授权记照片库口径（``photo-library/v1``）——照片由公司照片库提供，工人
    无需自拍注册。
    """
    from app.modules.safety.service import (  # noqa: PLC0415
        learn_enroll,
        learn_media_store,
    )

    object_key = f"{learn_enroll.FACE_OBJECT_PREFIX}/{photo.id.hex}.jpg"
    profile = await learn_enroll.get_profile(db, photo.employee_no)
    if profile is not None:
        old_key = profile.photo_object_key
        if old_key and old_key != object_key:
            await learn_media_store.delete_keys([old_key])
        profile.photo_source = PHOTO_SOURCE_LIBRARY
        profile.source_ref = str(photo.id)
        profile.photo_object_key = object_key
        profile.photo_sha256 = photo.photo_sha256
        profile.enrolled_at = moment
        profile.id_check_done = False
    else:
        profile = LearnFaceProfile(
            employee_no=photo.employee_no,
            employee_name=photo.employee_name,
            consent_version=LIBRARY_CONSENT_VERSION,
            consent_sha256=hashlib.sha256(LIBRARY_CONSENT_VERSION.encode("utf-8")).hexdigest(),
            photo_object_key=object_key,
            photo_sha256=photo.photo_sha256,
            id_check_done=False,
            enrolled_at=moment,
            photo_source=PHOTO_SOURCE_LIBRARY,
            source_ref=str(photo.id),
        )
        db.add(profile)
        await db.flush()
    await learn_media_store.store_bytes(object_key, bytes(photo.photo_data), photo.content_type)
    return profile


async def ensure_profile_from_library(
    db: AsyncSession, *, employee_no: str
) -> LearnFaceProfile | None:
    """照片库里有这个人的照片但核验底照没建档时，自动接管（幂等）。

    ``upload_photo`` 已在照片登记时同步建档；这里兜底处理「底照被重置但照片
    库照片还在」的状态——下一次核验直接用照片库照片。
    """
    photo = await get_live_photo(db, employee_no)
    if photo is None:
        return None
    from app.modules.safety.service import learn_enroll  # noqa: PLC0415

    profile = await learn_enroll.get_profile(db, employee_no)
    if (
        profile is not None
        and profile.photo_source == PHOTO_SOURCE_LIBRARY
        and profile.source_ref == str(photo.id)
        and profile.photo_sha256 == photo.photo_sha256
    ):
        return profile
    return await _sync_profile_from_photo(db, photo, moment=now())


async def upload_photo(
    db: AsyncSession,
    *,
    employee_no: str,
    image: bytes,
    source: str | None = None,
    note: str | None = None,
    operator: Operator | None = None,
    moment: datetime | None = None,
) -> tuple[LearnFaceLibrary, bool]:
    """登记/替换一张照片：校验 → 写照片库 → 同步核验底照。

    返回 ``(照片行, 是否替换了已有照片)``；同内容重传（sha 一致）幂等，不建
    新版本行。校验不通过抛 4xx（什么都不落库）。
    """
    cleaned_no = (employee_no or "").strip()
    if not cleaned_no:
        raise AppException(status_code=422, message="工号不能为空")
    if not image:
        raise AppException(status_code=422, message="照片不能为空")
    if len(image) > MAX_PHOTO_BYTES:
        raise AppException(status_code=413, message="照片太大（不超过 5MB）")
    content_type = detect_photo_content_type(image)
    if content_type is None:
        raise AppException(status_code=422, message="只支持 JPG 或 PNG 照片")

    brief = await hr.get_active_employee(db, cleaned_no)
    if brief is None:
        raise AppException(
            status_code=404, message="工号不在 HR 在职员工里，无法登记照片"
        )
    employee_name = brief.name

    moment = moment or now()
    sha256 = hashlib.sha256(image).hexdigest()
    existing = await get_live_photo(db, cleaned_no)
    if existing is not None and existing.photo_sha256 == sha256:
        return existing, False  # 同内容重传：幂等

    max_version = (
        await db.execute(
            select(func.max(LearnFaceLibrary.version)).where(
                LearnFaceLibrary.employee_no == cleaned_no
            )
        )
    ).scalar_one()
    if existing is not None:
        existing.is_deleted = True  # 旧行留档（软删），版本号延续
        await db.flush()

    row = LearnFaceLibrary(
        employee_no=cleaned_no,
        employee_name=employee_name,
        version=(max_version or 0) + 1,
        content_type=content_type,
        photo_data=image,
        photo_sha256=sha256,
        size_bytes=len(image),
        source=(source or "").strip() or None,
        note=(note or "").strip() or None,
        uploaded_at=moment,
    )
    db.add(row)
    await db.flush()

    await _sync_profile_from_photo(db, row, moment=moment)
    await record_change(
        db,
        archive_id=None,
        entity=ENTITY_LEARN_FACE_LIBRARY,
        entity_id=cleaned_no,
        field_name="photo",
        old_value=existing.photo_sha256 if existing is not None else None,
        new_value=sha256,
        operator=operator or Operator.system(),
        reason="照片库上传",
    )
    logger.info(
        "safety 照片库登记：%s（版本 %d，sha256 %s…）",
        cleaned_no,
        row.version,
        sha256[:12],
    )
    return row, existing is not None


async def delete_photo(
    db: AsyncSession,
    *,
    employee_no: str,
    operator: Operator,
    moment: datetime | None = None,
    reason: str | None = None,
) -> bool:
    """删除照片库照片（软删留档），并同步移除它的核验底照。

    底照移除后该员工回落点按验证（或走自拍注册），直到重新上传照片。
    没有有效照片返回 False。
    """
    row = await get_live_photo(db, employee_no)
    if row is None:
        return False
    moment = moment or now()
    row.is_deleted = True
    await db.flush()

    from app.modules.safety.service import (  # noqa: PLC0415
        learn_enroll,
        learn_media_store,
    )

    profile = await learn_enroll.get_profile(db, employee_no)
    if profile is not None and profile.photo_source == PHOTO_SOURCE_LIBRARY:
        profile.is_deleted = True
        await db.flush()
        if profile.photo_object_key:
            await learn_media_store.delete_keys([profile.photo_object_key])
        db.add(
            LearnEvent(
                employee_no=employee_no,
                assignment_id=None,
                session_id=None,
                event_type=EVENT_FACE_PROFILE_RESET,
                detail=f"照片库照片已删除（版本 {row.version}），核验底照同步移除",
                created_at=moment,
            )
        )
    await record_change(
        db,
        archive_id=None,
        entity=ENTITY_LEARN_FACE_LIBRARY,
        entity_id=employee_no,
        field_name="photo",
        old_value=row.photo_sha256,
        new_value=None,
        operator=operator,
        reason=(reason or "").strip() or "照片库删除",
    )
    logger.info("safety 照片库删除：%s（版本 %d）", employee_no, row.version)
    return True


async def list_photos(
    db: AsyncSession,
    *,
    keyword: str | None = None,
    page: int = 1,
    page_size: int = 20,
) -> tuple[list[dict[str, Any]], int]:
    """照片库列表（元数据，不含图片内容）：关键字搜工号/姓名，按上传时间倒序。"""
    from app.modules.safety.service import learn_enroll  # noqa: PLC0415

    conditions: list[Any] = [LearnFaceLibrary.is_deleted.is_(False)]
    text_keyword = (keyword or "").strip()
    if text_keyword:
        from app.shared.sql import escape_like  # noqa: PLC0415

        like = f"%{escape_like(text_keyword)}%"
        conditions.append(
            or_(
                LearnFaceLibrary.employee_no.ilike(like),
                LearnFaceLibrary.employee_name.ilike(like),
            )
        )
    base = select(
        LearnFaceLibrary.id,
        LearnFaceLibrary.employee_no,
        LearnFaceLibrary.employee_name,
        LearnFaceLibrary.version,
        LearnFaceLibrary.content_type,
        LearnFaceLibrary.photo_sha256,
        LearnFaceLibrary.size_bytes,
        LearnFaceLibrary.source,
        LearnFaceLibrary.note,
        LearnFaceLibrary.uploaded_at,
    ).where(*conditions)
    total = (
        await db.execute(select(func.count()).select_from(base.subquery()))
    ).scalar_one()
    rows = (
        await db.execute(
            base.order_by(LearnFaceLibrary.uploaded_at.desc(), LearnFaceLibrary.employee_no)
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
    ).all()
    nos = [row.employee_no for row in rows]
    synced = await learn_enroll.active_profile_nos(db, nos)
    items = [
        {
            "id": str(row.id),
            "employee_no": row.employee_no,
            "employee_name": row.employee_name,
            "version": row.version,
            "content_type": row.content_type,
            "size_bytes": row.size_bytes,
            "photo_sha256": row.photo_sha256,
            "source": row.source,
            "note": row.note,
            "uploaded_at": row.uploaded_at.isoformat(),
            "profile_synced": row.employee_no in synced,
        }
        for row in rows
    ]
    return items, total
