"""L2-02：登录后回跳原页——next 只接受站内相对路径。

链路：proxy 带原地址 → /auth/login 把校验过的 next 签进 5 分钟 state →
/callback 验 state 后把 next 带回前端回调路由（前端还有第三道校验）。
不安全取值（站外、协议相对、超长）一律丢弃，登录照旧走默认页。
"""

from __future__ import annotations

import datetime
from typing import Any, cast
from urllib.parse import quote, urlparse

import jwt
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.platform.identity.api import _safe_next, sso_callback, sso_login
from app.platform.identity.repository import UserRepository
from app.platform.identity.service import IdentityService
from app.platform.integrations.feishu.client import FeishuClient


def _service() -> IdentityService:
    settings = get_settings()
    return IdentityService(
        settings=settings, feishu_client=FeishuClient(settings), user_repo=UserRepository()
    )


def test_safe_next_accepts_only_insite_relative_paths() -> None:
    assert _safe_next("/learn/assignments/abc") == "/learn/assignments/abc"
    assert _safe_next("/learn?tab=1") == "/learn?tab=1"
    assert _safe_next(None) is None
    assert _safe_next("") is None
    assert _safe_next("//evil.com/learn") is None  # 协议相对＝跳外站
    assert _safe_next("https://evil.com") is None  # 绝对地址
    assert _safe_next("learn/relative") is None  # 不是以 / 开头
    assert _safe_next(f"/ok{'a' * 300}") is None  # 超长
    assert _safe_next("/has//double/slash") is None


async def test_login_signs_next_into_state() -> None:
    settings = get_settings()
    resp = await sso_login(service=_service(), settings=settings, next="/learn/assignments/x")
    assert resp.status_code == 302
    state = urlparse(resp.headers["location"]).query.split("state=")[1]
    payload = jwt.decode(state, settings.SECRET_KEY, algorithms=["HS256"])
    assert payload["next"] == "/learn/assignments/x"
    assert payload["nonce"]


async def test_login_drops_unsafe_next() -> None:
    settings = get_settings()
    resp = await sso_login(service=_service(), settings=settings, next="//evil.com/learn")
    state = urlparse(resp.headers["location"]).query.split("state=")[1]
    payload = jwt.decode(state, settings.SECRET_KEY, algorithms=["HS256"])
    assert "next" not in payload  # 不安全的取值不进 state（回调按「没有 next」处理）


async def _callback_with_state(
    monkeypatch: pytest.MonkeyPatch, extra_state: dict[str, Any]
) -> str:
    settings = get_settings()
    service = _service()
    state_payload: dict[str, Any] = {
        "nonce": "n",
        "iat": datetime.datetime.now(tz=datetime.UTC),
        "exp": datetime.datetime.now(tz=datetime.UTC) + datetime.timedelta(minutes=5),
        **extra_state,
    }
    state = jwt.encode(state_payload, settings.SECRET_KEY, algorithm="HS256")

    async def _fake_handle_callback(_db: AsyncSession, _code: str) -> str:
        return "jwt-token"

    monkeypatch.setattr(service, "handle_callback", _fake_handle_callback)
    resp = await sso_callback(
        code="code",
        state=state,
        db=cast(AsyncSession, object()),
        service=service,
        settings=settings,
    )
    return resp.headers["location"]


async def test_callback_carries_next_back(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = get_settings()
    location = await _callback_with_state(monkeypatch, {"next": "/learn/y"})
    parsed = urlparse(location)
    assert parsed.path == "/auth/callback"
    assert "token=jwt-token" in parsed.query
    assert f"next={quote('/learn/y', safe='')}" in parsed.query
    assert location.startswith(settings.FRONTEND_URL)


async def test_callback_without_next_unchanged(monkeypatch: pytest.MonkeyPatch) -> None:
    location = await _callback_with_state(monkeypatch, {})
    assert "next=" not in location
    assert "token=jwt-token" in location
