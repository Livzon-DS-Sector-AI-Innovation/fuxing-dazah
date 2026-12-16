"""腾讯云人脸核验实现（L4-01）：TC3-HMAC-SHA256 自签，不加 SDK 依赖（Q2 甲）。

两个域名的接口（face-service-verification.md）：
- 人脸识别 IAI（``iai.tencentcloudapi.com``，2020-03-03）：``DetectLiveFaceAccurate``
  静态活体、``CompareFace`` 底照比对；
- 人脸核身 FaceID（``faceid.tencentcloudapi.com``，2018-03-01）：``IdCardVerification``
  二要素核验。

硬约束：日志与异常里不落图片内容、证件号、原始报文（错误只带 code 与截短的
message）；地域写死代码常量（部署区域只有一处，不加环境变量）。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
from datetime import UTC, datetime
from typing import Any

import httpx

from .verifier import CompareOutcome, FaceServiceError, IdCheckOutcome, LivenessOutcome

IAI_HOST = "iai.tencentcloudapi.com"
IAI_SERVICE = "iai"
IAI_VERSION = "2020-03-03"
FACEID_HOST = "faceid.tencentcloudapi.com"
FACEID_SERVICE = "faceid"
FACEID_VERSION = "2018-03-01"
#: 部署区域写死（工厂在国内单一区域上线；要改就改这一行）
REGION = "ap-shanghai"
#: 单次请求超时（秒）
REQUEST_TIMEOUT_SECONDS = 8.0

#: 可以重试的错误码（限流/服务端繁忙）；其余业务码一律不重试
_RETRYABLE_CODES = {
    "RequestLimitExceeded",
    "LimitExceeded",
    "InternalError",
    "InternalError.DomainError",
    "FailedOperation.ServicePaused",
}


def _tc3_signature(
    secret_id: str, secret_key: str, host: str, service: str, action: str, body: str, timestamp: int
) -> str:
    """TC3-HMAC-SHA256 签名（腾讯云 V3 接口规范）。"""
    date = datetime.fromtimestamp(timestamp, tz=UTC).strftime("%Y-%m-%d")

    canonical_request = "\n".join(
        [
            "POST",
            "/",
            "",
            f"content-type:application/json; charset=utf-8\nhost:{host}\nx-tc-action:{action.lower()}\n",
            "content-type;host;x-tc-action",
            hashlib.sha256(body.encode("utf-8")).hexdigest(),
        ]
    )
    scope = f"{date}/{service}/tc3_request"
    string_to_sign = "\n".join(
        [
            "TC3-HMAC-SHA256",
            str(timestamp),
            scope,
            hashlib.sha256(canonical_request.encode("utf-8")).hexdigest(),
        ]
    )
    key_date = hmac.new(f"TC3{secret_key}".encode(), date.encode("utf-8"), hashlib.sha256).digest()
    key_service = hmac.new(key_date, service.encode("utf-8"), hashlib.sha256).digest()
    key_signing = hmac.new(key_service, b"tc3_request", hashlib.sha256).digest()
    signature = hmac.new(key_signing, string_to_sign.encode("utf-8"), hashlib.sha256).hexdigest()
    return (
        f"TC3-HMAC-SHA256 Credential={secret_id}/{scope}, "
        f"SignedHeaders=content-type;host;x-tc-action, Signature={signature}"
    )


class TencentFaceVerifier:
    """真实调用腾讯云；凭证缺失时工厂根本不会构造它。"""

    def __init__(
        self,
        secret_id: str,
        secret_key: str,
        *,
        http: httpx.AsyncClient | None = None,
        sleep_fn: Any = None,
    ) -> None:
        self._secret_id = secret_id
        self._secret_key = secret_key
        self._http = http  # None 时每次现建（短连接；核验频率低，不值得常驻）
        self._sleep_fn = sleep_fn  # 测试注入；默认 asyncio.sleep

    async def check_liveness(self, image: bytes) -> LivenessOutcome:
        data = await self._call(
            IAI_HOST, IAI_SERVICE, IAI_VERSION, "DetectLiveFaceAccurate",
            {"ImageBase64": base64.b64encode(image).decode("ascii")},
        )
        passed = bool(data.get("IsLiveness"))
        return LivenessOutcome(passed=passed, reason="" if passed else "liveness_rejected")

    async def compare(
        self, base_image: bytes, snapshot_image: bytes, *, threshold: float
    ) -> CompareOutcome:
        data = await self._call(
            IAI_HOST, IAI_SERVICE, IAI_VERSION, "CompareFace",
            {
                "ImageA": base64.b64encode(base_image).decode("ascii"),
                "ImageB": base64.b64encode(snapshot_image).decode("ascii"),
            },
        )
        score = float(data.get("FaceSimilarity", 0.0))
        return CompareOutcome(score=score)

    async def verify_id(self, name: str, id_number: str) -> IdCheckOutcome:
        data = await self._call(
            FACEID_HOST, FACEID_SERVICE, FACEID_VERSION, "IdCardVerification",
            {"Name": name, "IdCard": id_number},
        )
        # 二要素一致时 Response 里没有 Error；不一致返回 Error.Code=DealFailed 类
        passed = "Error" not in data
        reason = "" if passed else str(data.get("Error", {}).get("Code", "id_mismatch"))
        return IdCheckOutcome(passed=passed, reason=reason)

    async def _call(
        self, host: str, service: str, version: str, action: str, payload: dict[str, Any]
    ) -> dict[str, Any]:
        """签名、发请求、解析 Response；网络类失败重试一次，业务码不重试。"""
        import asyncio

        body = json.dumps(payload, separators=(",", ":"), ensure_ascii=False)
        attempt = 0
        while True:
            attempt += 1
            try:
                return await self._call_once(host, service, version, action, body)
            except FaceServiceError as error:
                if not error.retryable or attempt >= 2:
                    raise
                sleep_fn = self._sleep_fn or asyncio.sleep
                await sleep_fn(0.5)

    async def _call_once(
        self, host: str, service: str, version: str, action: str, body: str
    ) -> dict[str, Any]:
        timestamp = int(datetime.now(tz=UTC).timestamp())
        headers = {
            "Content-Type": "application/json; charset=utf-8",
            "X-TC-Action": action,
            "X-TC-Version": version,
            "X-TC-Timestamp": str(timestamp),
            "X-TC-Region": REGION,
            "Authorization": _tc3_signature(
                self._secret_id, self._secret_key, host, service, action, body, timestamp
            ),
        }
        own_client = self._http is None
        client = self._http or httpx.AsyncClient(timeout=REQUEST_TIMEOUT_SECONDS)
        try:
            response = await client.post(f"https://{host}/", content=body.encode("utf-8"), headers=headers)
        except (httpx.TimeoutException, httpx.NetworkError) as error:
            raise FaceServiceError(f"face service network error: {type(error).__name__}", retryable=True) from error
        finally:
            if own_client:
                await client.aclose()
        if response.status_code >= 500 or response.status_code == 429:
            raise FaceServiceError(f"face service http {response.status_code}", retryable=True)
        try:
            envelope = response.json()
        except ValueError as error:
            raise FaceServiceError("face service returned non-json", retryable=False) from error
        data = envelope.get("Response", {}) if isinstance(envelope, dict) else {}
        if not isinstance(data, dict):
            raise FaceServiceError("face service returned malformed response", retryable=False)
        service_error = data.get("Error")
        if isinstance(service_error, dict):
            code = str(service_error.get("Code", "Unknown"))
            # 报文不进日志：只带 code 与截短到 80 字符的 message
            brief = str(service_error.get("Message", ""))[:80]
            raise FaceServiceError(
                f"face service error {code}: {brief}",
                retryable=code in _RETRYABLE_CODES,
            )
        return data
