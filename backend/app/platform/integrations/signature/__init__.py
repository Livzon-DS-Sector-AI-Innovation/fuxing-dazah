"""在线签字服务集成：协议封装的稳定面。

业务模块不要直接用本包，统一经 ``app.platform.signature.public_api`` 调用；
这里只暴露给平台域 service 做外部调用。
"""

from app.platform.integrations.signature.client import (
    ImageContent,
    MarkdownContent,
    PdfContent,
    SignatureContent,
    SignatureCreated,
    SignatureRequestClosedError,
    SignatureRequestNotFoundError,
    SignatureServiceError,
    SignatureStatus,
    create_signature_request,
    get_signature_request,
    revoke_signature_request,
)

__all__ = [
    "ImageContent",
    "MarkdownContent",
    "PdfContent",
    "SignatureContent",
    "SignatureCreated",
    "SignatureRequestClosedError",
    "SignatureRequestNotFoundError",
    "SignatureServiceError",
    "SignatureStatus",
    "create_signature_request",
    "get_signature_request",
    "revoke_signature_request",
]
