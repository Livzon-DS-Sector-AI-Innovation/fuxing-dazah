"""假人脸核验服务（L4-01）：测试与「凭证未配置的降级态」用。

结果由图片字节里的标记决定，测试用带特定标记的图片控制通过/失败：
- 含 ``LIVENESSFAIL`` → 活体不过；
- 含 ``FACEFAIL`` → 比对低分（20 分）；
- 其余 → 活体通过、比对 95 分；
- 二要素：姓名含 ``FAIL`` → 不过，否则通过。
没有任何真实网络调用。
"""

from __future__ import annotations

from .verifier import CompareOutcome, IdCheckOutcome, LivenessOutcome

#: 测试图片里塞这些标记来控制结果（大写，避免和正常 JPEG 字节撞上）
LIVENESS_FAIL_MARKER = b"LIVENESSFAIL"
COMPARE_FAIL_MARKER = b"FACEFAIL"
FAKE_PASS_SCORE = 95.0
FAKE_FAIL_SCORE = 20.0


class FakeFaceVerifier:
    """协议的假实现；零延迟、零费用、结果确定。"""

    async def check_liveness(self, image: bytes) -> LivenessOutcome:
        if LIVENESS_FAIL_MARKER in image:
            return LivenessOutcome(passed=False, reason="fake_liveness_failed")
        return LivenessOutcome(passed=True)

    async def compare(
        self, base_image: bytes, snapshot_image: bytes, *, threshold: float
    ) -> CompareOutcome:
        score = (
            FAKE_FAIL_SCORE
            if COMPARE_FAIL_MARKER in snapshot_image or COMPARE_FAIL_MARKER in base_image
            else FAKE_PASS_SCORE
        )
        return CompareOutcome(score=score)

    async def verify_id(self, name: str, id_number: str) -> IdCheckOutcome:
        if "FAIL" in name:
            return IdCheckOutcome(passed=False, reason="fake_id_mismatch")
        return IdCheckOutcome(passed=True)
