"""飞书 SSO 经移动端网关进来时，回调地址和回跳地址切到公网入口；其余请求仍用内网配置。"""

from unittest.mock import AsyncMock, patch

import jwt
import pytest
from httpx import AsyncClient

from app.core.config import get_settings
from app.platform.identity.service import IdentityService

LOGIN = "/api/v1/identity/auth/login"
CALLBACK = "/api/v1/identity/auth/callback"
# mobile-gateway 转发每个请求时都带这个头
VIA_GATEWAY = {"X-Mobile-Gateway": "1"}


@pytest.fixture
def public_base(monkeypatch: pytest.MonkeyPatch) -> str:
    """把公网入口配成一个固定的测试地址，用例结束后自动还原。"""
    base = "https://apps.example.com/apps/demo"
    monkeypatch.setattr(get_settings(), "PUBLIC_BASE_URL", base)
    return base


def _signed_state() -> str:
    """签一个能过后端校验的 state（后端只校验签名）。"""
    return jwt.encode({"nonce": "n"}, get_settings().SECRET_KEY, algorithm="HS256")


async def test_login_uses_public_redirect_uri_via_gateway(
    client: AsyncClient,
    public_base: str,
) -> None:
    """带网关头且配了公网入口时，飞书登录跳转里的回调地址是「公网入口 + 原回调路径」。"""
    resp = await client.get(LOGIN, headers=VIA_GATEWAY, follow_redirects=False)

    assert resp.status_code == 302
    assert (
        f"redirect_uri={public_base}/api/v1/identity/auth/callback"
        in resp.headers["location"]
    )


async def test_login_keeps_internal_redirect_uri_without_gateway_header(
    client: AsyncClient,
    public_base: str,
) -> None:
    """不带网关头的请求（内网用户）仍用配置里的内网回调地址，不受公网入口配置影响。"""
    resp = await client.get(LOGIN, follow_redirects=False)

    assert resp.status_code == 302
    assert (
        f"redirect_uri={get_settings().FEISHU_REDIRECT_URI}" in resp.headers["location"]
    )
    assert public_base not in resp.headers["location"]


async def test_login_falls_back_to_internal_when_public_base_unset(
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """带网关头但没配公网入口时，回落到内网回调地址，而不是拼出一个空地址。"""
    monkeypatch.setattr(get_settings(), "PUBLIC_BASE_URL", "")

    resp = await client.get(LOGIN, headers=VIA_GATEWAY, follow_redirects=False)

    assert resp.status_code == 302
    assert (
        f"redirect_uri={get_settings().FEISHU_REDIRECT_URI}" in resp.headers["location"]
    )


async def test_callback_invalid_state_redirects_to_public_login(
    client: AsyncClient,
    public_base: str,
) -> None:
    """带网关头时，回调校验失败也回到公网入口的登录页，而不是内网地址。"""
    resp = await client.get(
        CALLBACK,
        params={"code": "c", "state": "not-a-jwt"},
        headers=VIA_GATEWAY,
    )

    assert resp.status_code == 302
    assert resp.headers["location"] == f"{public_base}/login?error=invalid_state"


async def test_callback_success_redirects_to_public_frontend(
    client: AsyncClient,
    public_base: str,
) -> None:
    """带网关头时，登录成功后带着令牌回到公网入口的前端回调页。"""
    with patch.object(
        IdentityService, "handle_callback", AsyncMock(return_value="tok")
    ):
        resp = await client.get(
            CALLBACK,
            params={"code": "c", "state": _signed_state()},
            headers=VIA_GATEWAY,
        )

    assert resp.status_code == 302
    assert resp.headers["location"] == f"{public_base}/auth/callback?token=tok"


async def test_callback_keeps_internal_frontend_without_gateway_header(
    client: AsyncClient,
    public_base: str,
) -> None:
    """不带网关头时，登录成功后仍回到内网前端。"""
    with patch.object(
        IdentityService, "handle_callback", AsyncMock(return_value="tok")
    ):
        resp = await client.get(
            CALLBACK,
            params={"code": "c", "state": _signed_state()},
        )

    assert resp.status_code == 302
    frontend = get_settings().FRONTEND_URL
    assert resp.headers["location"] == f"{frontend}/auth/callback?token=tok"
    assert public_base not in resp.headers["location"]
