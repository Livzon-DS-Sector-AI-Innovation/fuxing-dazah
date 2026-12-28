"""在线签字服务 HTTP 客户端。

独立部署的签字服务负责签署页与签名采集；本文件只做协议封装，业务关联与
签署证据持久化在 ``app/platform/signature``。服务地址与密钥从
``settings.SIGNATURE_SERVICE_*`` 读取，未配置时调用即报错。
shortcut: 无自动重试（内网低频调用），失败由上层重试或人工重发。
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Any, Literal, NotRequired, TypedDict

import httpx
from pydantic import BaseModel, ConfigDict, Field

from app.core.config import get_settings

# 连接阶段最多等 5 秒：服务不可达时不让发起人干等；读写放宽到 60 秒（发起签署要把扫描件整个传过去）
_TIMEOUT = httpx.Timeout(60.0, connect=5.0)


class SignatureServiceError(Exception):
    """签字服务调用失败（未配置、鉴权失败、传输异常或服务端报错）。"""


class SignatureRequestNotFoundError(SignatureServiceError):
    """token 在签字服务端不存在（记录未发起过或已被服务端清理）。"""


class SignatureRequestClosedError(SignatureServiceError):
    """撤销时签字服务告知这条已不可撤销：已签署（409）、已过期（410）或没有这条记录（404）。

    ``status`` 是远端当下的状态（signed / expired）；None 表示远端已没有这条记录。
    """

    def __init__(self, status: str | None, message: str) -> None:
        super().__init__(message)
        self.status = status


class MarkdownContent(TypedDict):
    """需要签署人阅读确认的 Markdown 文本块。"""

    type: Literal["markdown"]
    markdown: str


class ImageContent(TypedDict):
    """图片内容块；键名与签字服务线上的 camelCase 字段一致。"""

    type: Literal["image"]
    mimeType: Literal["image/png", "image/jpeg", "image/webp", "image/gif"]
    data: str
    filename: NotRequired[str]


class PdfContent(TypedDict):
    """PDF 内容块；data 为 base64 编码。"""

    type: Literal["pdf"]
    data: str
    filename: NotRequired[str]


SignatureContent = MarkdownContent | ImageContent | PdfContent


class SignatureCreated(BaseModel):
    """发起签署的响应：token 供业务系统查询，url 发给签署人打开签名。"""

    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    token: str
    url: str
    status: str
    created_at: datetime = Field(alias="createdAt")
    expires_at: datetime = Field(alias="expiresAt")


class _SignatureImage(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    png: str
    width: int
    height: int


class SignatureStatus(BaseModel):
    """签署状态查询结果；多余字段（strokes、svg 等）直接忽略。"""

    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    status: str
    signed_at: datetime | None = Field(default=None, alias="signedAt")
    opened_count: int = Field(default=0, alias="openedCount")
    last_opened_at: datetime | None = Field(default=None, alias="lastOpenedAt")
    device_check: str | None = Field(default=None, alias="deviceCheck")
    device: dict[str, Any] | None = None
    signature: _SignatureImage | None = None


def _service_config() -> tuple[str, str]:
    settings = get_settings()
    base_url = settings.SIGNATURE_SERVICE_BASE_URL.rstrip("/")
    api_key = settings.SIGNATURE_SERVICE_API_KEY
    if not base_url or not api_key:
        raise SignatureServiceError(
            "签字服务未配置：请在 .env 设置 SIGNATURE_SERVICE_BASE_URL 与 "
            "SIGNATURE_SERVICE_API_KEY"
        )
    return base_url, api_key


def _headers(api_key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {api_key}"}


def _error_detail(response: httpx.Response) -> str:
    """取服务端错误 message（NestJS 风格 {statusCode, code, message}）。"""
    try:
        return str(response.json().get("message") or response.text)
    except ValueError:
        return response.text


def _check_error(response: httpx.Response, *, action: str) -> None:
    if response.status_code == 401:
        raise SignatureServiceError(f"签字服务鉴权失败：{_error_detail(response)}")
    if response.status_code >= 400:
        raise SignatureServiceError(
            f"{action}失败（HTTP {response.status_code}）：{_error_detail(response)}"
        )


def _parse_response[ResponseModel: BaseModel](
    model: type[ResponseModel], response: httpx.Response, *, action: str
) -> ResponseModel:
    """解析 2xx 响应；JSON 或结构不合法统一转成 SignatureServiceError。"""
    try:
        return model.model_validate(response.json())
    except ValueError as e:  # JSONDecodeError 与 Pydantic ValidationError 都是 ValueError
        raise SignatureServiceError(f"{action}响应无法解析：{e}") from e


async def create_signature_request(
    *,
    title: str,
    signer_name: str,
    signer_id: str | None = None,
    content: Sequence[SignatureContent],
    callback_url: str | None = None,
) -> SignatureCreated:
    """发起签署：传内容拿 token 与签署链接。链接有效期用服务默认（7 天）。

    callback_url：签完 / 撤销后服务向它 POST 通知。通知不带凭证、请求体里也没有 token
    和签名图，只当「凭 token 查一次」的信号。
    """
    base_url, api_key = _service_config()
    body: dict[str, Any] = {
        "title": title,
        "signerName": signer_name,
        "content": list(content),
    }
    if signer_id is not None:
        # signerId 是设备校验/绑定的开关：不传则服务不做设备核对
        body["signerId"] = signer_id
    if callback_url is not None:
        body["callbackUrl"] = callback_url
    try:
        async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
            resp = await client.post(
                f"{base_url}/api/v1/signature-requests",
                json=body,
                headers=_headers(api_key),
            )
    except httpx.HTTPError as e:
        raise SignatureServiceError(f"连接签字服务失败：{e}") from e
    _check_error(resp, action="发起签署")
    return _parse_response(SignatureCreated, resp, action="发起签署")


async def get_signature_request(token: str) -> SignatureStatus:
    """按 token 查询签署状态；签完附带设备结论与签名图。"""
    base_url, api_key = _service_config()
    try:
        async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
            resp = await client.get(
                f"{base_url}/api/v1/signature-requests/{token}",
                headers=_headers(api_key),
            )
    except httpx.HTTPError as e:
        raise SignatureServiceError(f"连接签字服务失败：{e}") from e
    if resp.status_code == 404:
        raise SignatureRequestNotFoundError(
            f"签署记录在签字服务不存在（token={token}）"
        )
    _check_error(resp, action="查询签署状态")
    return _parse_response(SignatureStatus, resp, action="查询签署状态")


async def revoke_signature_request(token: str) -> None:
    """撤销签署：签署链接立即失效，不能恢复。已撤销过的再撤销，服务返回 204 不报错。"""
    base_url, api_key = _service_config()
    try:
        async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
            resp = await client.delete(
                f"{base_url}/api/v1/signature-requests/{token}",
                headers=_headers(api_key),
            )
    except httpx.HTTPError as e:
        raise SignatureServiceError(f"连接签字服务失败：{e}") from e
    if resp.status_code in (404, 409, 410):
        raise SignatureRequestClosedError(
            {409: "signed", 410: "expired"}.get(resp.status_code),
            f"撤销签署未生效（HTTP {resp.status_code}）：{_error_detail(resp)}",
        )
    _check_error(resp, action="撤销签署")
