"""在线签字服务 HTTP 客户端测试（MockTransport 模拟，不真连服务）。"""

from __future__ import annotations

import functools
import json
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from app.platform.integrations.signature import client


def _wire_created(token: str = "tok-abc") -> dict[str, Any]:
    """发起签署的线上响应样例（camelCase 字段与真服务一致）。"""
    return {
        "id": 1,
        "token": token,
        "url": f"http://192.168.100.7:3010/s/{token}?lk_mobile_jump_to_browser=true",
        "status": "pending",
        "createdAt": "2026-12-15T10:23:45.000Z",
        "expiresAt": "2026-12-22T10:23:45.000Z",
        "reference": None,
        "callbackUrl": "http://dazah.test/api/v1/signature-requests/callback/k",
    }


def _wire_signed(token: str) -> dict[str, Any]:
    """已签署的状态响应样例，带多余字段验证忽略行为。"""
    return {
        "token": token,
        "status": "signed",
        "createdAt": "2026-12-15T10:23:45.000Z",
        "expiresAt": "2026-12-22T10:23:45.000Z",
        "openedCount": 3,
        "lastOpenedAt": "2026-12-15T11:00:00.000Z",
        "deviceCheck": "matched",
        "signedAt": "2026-12-15T11:01:02.000Z",
        "device": {"type": "mobile", "summary": "iPhone · Mobile Safari"},
        "signature": {
            "png": "aWNn",
            "svg": "<svg/>",
            "width": 600,
            "height": 200,
            "canvasWidth": 600.0,
            "canvasHeight": 200.0,
            "strokes": [[[{"x": 1, "y": 2, "time": 10, "pressure": 0.5}]]],
        },
    }


def _configure(
    monkeypatch: pytest.MonkeyPatch,
    *,
    api_key: str = "test-key",
    base_url: str = "http://sig.test",
) -> None:
    """把客户端的 settings 来源换成隔离桩，避免读真实 env。"""
    monkeypatch.setattr(
        client,
        "get_settings",
        lambda: SimpleNamespace(
            SIGNATURE_SERVICE_BASE_URL=base_url,
            SIGNATURE_SERVICE_API_KEY=api_key,
        ),
    )


def _mock_transport(
    monkeypatch: pytest.MonkeyPatch, handler: Any
) -> list[httpx.Request]:
    """全局替换 httpx.AsyncClient 构造注入 MockTransport，并收集收到的请求。"""
    seen: list[httpx.Request] = []

    def wrapped(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return handler(request)

    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        functools.partial(httpx.AsyncClient, transport=httpx.MockTransport(wrapped)),
    )
    return seen


def _request_json(request: httpx.Request) -> dict[str, Any]:
    return dict(json.loads(request.content))


async def test_create_sends_bearer_and_wire_format(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """发起签署：请求带 Bearer 密钥、camelCase 字段与 content 原样透传，
    响应按别名解析为 snake_case 字段。"""
    _configure(monkeypatch)
    seen = _mock_transport(
        monkeypatch, lambda r: httpx.Response(201, json=_wire_created())
    )

    created = await client.create_signature_request(
        title="劳动合同确认",
        signer_name="郑伟",
        signer_id="111003032",
        content=[
            {"type": "markdown", "markdown": "请确认以下内容"},
            {"type": "pdf", "data": "aGVsbG8=", "filename": "合同.pdf"},
        ],
    )

    assert len(seen) == 1
    request = seen[0]
    assert request.url.path == "/api/v1/signature-requests"
    assert request.headers["Authorization"] == "Bearer test-key"
    body = _request_json(request)
    assert body["title"] == "劳动合同确认"
    assert body["signerName"] == "郑伟"
    assert body["signerId"] == "111003032"
    assert body["content"][1] == {
        "type": "pdf",
        "data": "aGVsbG8=",
        "filename": "合同.pdf",
    }

    assert created.token == "tok-abc"
    assert created.status == "pending"
    assert created.url.endswith("lk_mobile_jump_to_browser=true")
    assert created.created_at == datetime(2026, 12, 15, 10, 23, 45, tzinfo=UTC)
    assert created.expires_at == datetime(2026, 12, 22, 10, 23, 45, tzinfo=UTC)


async def test_create_without_signer_id_omits_field(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """不传 signerId（设备校验开关关闭）：请求体不应出现该键。"""
    _configure(monkeypatch)
    seen = _mock_transport(
        monkeypatch, lambda r: httpx.Response(201, json=_wire_created())
    )

    await client.create_signature_request(
        title="t", signer_name="n", content=[{"type": "markdown", "markdown": "m"}]
    )

    assert "signerId" not in _request_json(seen[0])


@pytest.mark.parametrize("callback_url", ["http://dazah.test/api/v1/signature-requests/callback/k", None])
async def test_create_callback_url_is_passed_through_only_when_given(
    monkeypatch: pytest.MonkeyPatch, callback_url: str | None,
) -> None:
    """发起时留了回调地址就按 callbackUrl 原样交给签字服务（签完 / 撤销后它向这个地址 POST）；
    不传时请求体里不出现这个键，服务端按「不留回调」处理。"""
    _configure(monkeypatch)
    seen = _mock_transport(
        monkeypatch, lambda r: httpx.Response(201, json=_wire_created())
    )

    await client.create_signature_request(
        title="t", signer_name="n", content=[{"type": "markdown", "markdown": "m"}],
        callback_url=callback_url,
    )

    assert _request_json(seen[0]).get("callbackUrl") == callback_url


async def test_get_parses_signed_result_and_ignores_extras(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """查询已签署：签名图/设备结论/签署时间/链接打开情况解析齐全；
    strokes、svg 等展示用不到的多余字段被忽略，不报错。"""
    _configure(monkeypatch)
    _mock_transport(
        monkeypatch, lambda r: httpx.Response(200, json=_wire_signed("tok-1"))
    )

    status = await client.get_signature_request("tok-1")

    assert status.status == "signed"
    assert status.signed_at == datetime(2026, 12, 15, 11, 1, 2, tzinfo=UTC)
    assert status.opened_count == 3
    assert status.last_opened_at == datetime(2026, 12, 15, 11, 0, 0, tzinfo=UTC)
    assert status.device_check == "matched"
    assert status.device == {"type": "mobile", "summary": "iPhone · Mobile Safari"}
    assert status.signature is not None
    assert status.signature.png == "aWNn"
    assert status.signature.width == 600
    assert status.signature.height == 200


async def test_get_pending_has_no_signature(monkeypatch: pytest.MonkeyPatch) -> None:
    """查询待签署：没有签名与设备结论时可选字段为 None。"""
    _configure(monkeypatch)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "token": "tok-2",
                "status": "pending",
                "createdAt": "2026-12-15T10:23:45.000Z",
                "expiresAt": "2026-12-22T10:23:45.000Z",
                "openedCount": 0,
                "lastOpenedAt": None,
                "deviceCheck": None,
            },
        )

    _mock_transport(monkeypatch, handler)
    status = await client.get_signature_request("tok-2")
    assert status.status == "pending"
    assert status.signed_at is None
    assert status.opened_count == 0
    assert status.last_opened_at is None
    assert status.signature is None
    assert status.device_check is None


async def test_get_token_not_found(monkeypatch: pytest.MonkeyPatch) -> None:
    """token 不存在（404）：抛 SignatureRequestNotFoundError 供上层降级。"""
    _configure(monkeypatch)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            404, json={"statusCode": 404, "code": "NOT_FOUND", "message": "链接无效"}
        )

    _mock_transport(monkeypatch, handler)
    with pytest.raises(client.SignatureRequestNotFoundError, match="tok-x"):
        await client.get_signature_request("tok-x")


async def test_revoke_sends_delete_and_accepts_no_content(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """撤销：向正确路径发带 Bearer 的 DELETE；签字服务返回 204 空响应时正常返回。"""
    _configure(monkeypatch)
    seen = _mock_transport(monkeypatch, lambda r: httpx.Response(204))

    assert await client.revoke_signature_request("tok-revoke") is None
    assert len(seen) == 1
    assert seen[0].method == "DELETE"
    assert seen[0].url.path == "/api/v1/signature-requests/tok-revoke"
    assert seen[0].headers["Authorization"] == "Bearer test-key"


@pytest.mark.parametrize(
    ("status_code", "expected_status"),
    [(404, None), (409, "signed"), (410, "expired")],
)
async def test_revoke_rejection_exposes_remote_state(
    monkeypatch: pytest.MonkeyPatch,
    status_code: int,
    expected_status: str | None,
) -> None:
    """撤销被拒：404 表示记录已不存在，409 是已签署，410 是已过期；别都当成普通服务故障。"""
    _configure(monkeypatch)
    _mock_transport(
        monkeypatch,
        lambda r: httpx.Response(
            status_code, json={"statusCode": status_code, "message": "不能撤销"}
        ),
    )

    with pytest.raises(client.SignatureRequestClosedError) as exc:
        await client.revoke_signature_request("tok-closed")

    assert exc.value.status == expected_status


async def test_create_invalid_json_response_raises_service_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """发起签署收到非 JSON 的 2xx 响应：转成 SignatureServiceError，不裸抛解析异常。"""
    _configure(monkeypatch)
    _mock_transport(
        monkeypatch, lambda r: httpx.Response(201, content=b"<html>bad gateway</html>")
    )

    with pytest.raises(client.SignatureServiceError, match="发起签署响应无法解析"):
        await client.create_signature_request(
            title="t", signer_name="n", content=[{"type": "markdown", "markdown": "m"}]
        )


async def test_get_unexpected_payload_raises_service_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """状态查询返回缺 status 的 JSON：转成 SignatureServiceError，上层才能按降级处理。"""
    _configure(monkeypatch)
    _mock_transport(monkeypatch, lambda r: httpx.Response(200, json={"unexpected": True}))

    with pytest.raises(client.SignatureServiceError, match="查询签署状态响应无法解析"):
        await client.get_signature_request("tok-x")


async def test_unconfigured_raises_clear_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """服务未配置（地址/密钥为空）：报可读的配置指引，而非连接错误；不依赖真实 env。"""
    _configure(monkeypatch, api_key="", base_url="")
    with pytest.raises(client.SignatureServiceError, match="SIGNATURE_SERVICE"):
        await client.create_signature_request(
            title="t", signer_name="n", content=[{"type": "markdown", "markdown": "m"}]
        )


async def test_server_401_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    """密钥错误（401）：报鉴权失败并透出服务端 message。"""
    _configure(monkeypatch)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            401,
            json={
                "statusCode": 401,
                "code": "UNAUTHORIZED",
                "message": "缺少或错误的 API Key",
            },
        )

    _mock_transport(monkeypatch, handler)
    with pytest.raises(client.SignatureServiceError, match="鉴权失败.*API Key"):
        await client.get_signature_request("tok-3")


async def test_create_400_message_passthrough(monkeypatch: pytest.MonkeyPatch) -> None:
    """服务端校验失败（400）：错误里带上服务端 message，方便定位是内容问题。"""
    _configure(monkeypatch)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            400,
            json={
                "statusCode": 400,
                "code": "BAD_REQUEST",
                "message": "content 不能为空",
            },
        )

    _mock_transport(monkeypatch, handler)
    with pytest.raises(client.SignatureServiceError, match="content 不能为空"):
        await client.create_signature_request(title="t", signer_name="n", content=[])


async def test_transport_error_wrapped(monkeypatch: pytest.MonkeyPatch) -> None:
    """连接不上服务（传输异常）：包装成 SignatureServiceError 而非裸 httpx 异常。"""
    _configure(monkeypatch)

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    _mock_transport(monkeypatch, handler)
    with pytest.raises(client.SignatureServiceError, match="连接签字服务失败"):
        await client.get_signature_request("tok-4")
