"""人脸核验子域（L4）：核验服务、底照注册、会话中核验、抓拍审计。

对外只暴露工厂与可用性判断；调用方（会话引擎/注册服务）不看具体实现。
"""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.modules.safety.service.config import SafetySettings
from app.modules.safety.service.learn_face import availability as face_availability
from app.modules.safety.service.learn_face.fake import FakeFaceVerifier
from app.modules.safety.service.learn_face.tencent import TencentFaceVerifier
from app.modules.safety.service.learn_face.verifier import (
    CompareOutcome,
    FaceServiceError,
    FaceVerifier,
    IdCheckOutcome,
    LivenessOutcome,
)

__all__ = [
    "CompareOutcome",
    "FaceServiceError",
    "FaceVerifier",
    "IdCheckOutcome",
    "LivenessOutcome",
    "build_verifier",
    "face_state",
]


def build_verifier(settings: SafetySettings) -> FaceVerifier:
    """按凭证选择实现：凭证齐全用腾讯云，否则假实现（人脸整体降级为点按）。

    测试里注入假实现时走 ``face_state`` 的 ``verifier`` 参数，不用在这里换。
    """
    if face_availability.availability.credentials_configured(settings):
        app_settings = get_settings()
        return TencentFaceVerifier(
            app_settings.SAFETY_FACE_SECRET_ID, app_settings.SAFETY_FACE_SECRET_KEY
        )
    return FakeFaceVerifier()


async def face_state(
    db: AsyncSession,
    settings: SafetySettings,
    *,
    verifier: FaceVerifier | None = None,
) -> tuple[FaceVerifier, str | None]:
    """当前应使用的核验器＋降级原因（None＝人脸可用）。

    - 未显式给核验器（生产路径）：凭证齐全→腾讯云；凭证缺失→假实现＋降级
      「凭证未配置」（降级也写 ``learn.face_warning``，设置页可见）。
    - 显式给了核验器（测试/特殊部署注入假实现）：凭证检查跳过，只看服务
      失败窗口——假实现应当能用，否则人脸流程测不了。

    降级原因与 ``learn.face_warning`` 只读设置同步（变化才写，调用方 commit）。
    服务异常的连续失败计数在调用方核验时经 ``face_availability.availability
    .record_failure/record_success`` 维护；测试注入时钟时直接替换该实例。
    """
    if verifier is not None:
        reason = face_availability.availability.failure_reason()
    else:
        reason = face_availability.availability.reason_if_degraded(settings)
    resolved = verifier or build_verifier(settings)
    await face_availability.sync_face_warning(db, settings, reason)
    return resolved, reason
