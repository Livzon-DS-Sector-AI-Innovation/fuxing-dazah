"""人脸核验协议与结果类型（L4-01）。

核验分三步：静态活体、底照比对（0–100 分）、身份证二要素（可选）。
``FaceVerifier`` 是协议：``TencentFaceVerifier``（真实调用，花钱）与
``FakeFaceVerifier``（测试与降级）都实现它。任何一次核验失败都不允许把
工人锁在页面里——降级规则见 ``availability.py``。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol


class FaceServiceError(Exception):
    """核验服务调用失败。

    ``retryable=True``＝网络/超时/限流/5xx，可以重试一次并计入降级窗口；
    ``False``＝业务失败（照片里没有人脸、活体不过、比对低分、二要素不一致）
    或配置错误——不重试；配置错误额外写 ``learn.face_warning``。
    """

    def __init__(self, message: str, *, retryable: bool = False) -> None:
        super().__init__(message)
        self.retryable = retryable


@dataclass(frozen=True, slots=True)
class LivenessOutcome:
    """静态活体一次判定的结果。"""

    passed: bool
    reason: str = ""  # 不通过时的机器原因（日志用，不直接给工人看）


@dataclass(frozen=True, slots=True)
class CompareOutcome:
    """底照与抓拍的比对结果：分数 0–100，过线由调用方按设置阈值判。"""

    score: float


@dataclass(frozen=True, slots=True)
class IdCheckOutcome:
    """身份证二要素核验结果（姓名＋号码，只随请求出现，不落库）。"""

    passed: bool
    reason: str = ""


class FaceVerifier(Protocol):
    """核验服务的最小接口；超时、重试、降级在实现与调用方之间分工。"""

    async def check_liveness(self, image: bytes) -> LivenessOutcome:
        """静态活体：一张照片判断是不是真人翻拍。"""
        ...

    async def compare(
        self, base_image: bytes, snapshot_image: bytes, *, threshold: float
    ) -> CompareOutcome:
        """底照对抓拍：返回相似度分（passed 由分数与阈值算好带上）。"""
        ...

    async def verify_id(self, name: str, id_number: str) -> IdCheckOutcome:
        """身份证二要素核验（注册页可选开启）。"""
        ...
