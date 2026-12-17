"""「我发起的签字」只读接口测试。

覆盖：只列出当前登录用户发起的记录（别人发起的看不到）、业务名称取自业务模块的登记、
打开列表时向签字服务刷新待签署记录并落签名证据、签名图只认自己发起的记录、未登录 401。
外部签字服务全部打桩，不真连；用户与业务键都用随机值，不与共享库里的数据相撞。
"""

from __future__ import annotations

import base64
import uuid
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.main import app as fastapi_app
from app.platform.identity.deps import get_current_user
from app.platform.identity.models import User
from app.platform.integrations.signature import client
from app.platform.signature import service
from app.platform.signature.models import SignatureRequest
from tests.conftest import _test_session_factory

BASE = "/api/v1/signature-requests"
NOW = datetime(2026, 12, 17, 10, 0, tzinfo=UTC)
PNG_B64 = base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"\x00" * 16).decode("ascii")


class _Harness:
    """同一 session 里造用户、按用户换取 API client；请求走真实应用与路由。"""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def user(self, name: str) -> User:
        row = User(name=name, employee_no=f"SIG-{uuid.uuid4().hex[:8].upper()}")
        self.session.add(row)
        await self.session.flush()
        return row

    def client(self, user: User | None) -> AbstractAsyncContextManager[AsyncClient]:
        session = self.session

        async def _override_get_db() -> AsyncIterator[AsyncSession]:
            yield session

        async def _override_user() -> User:
            return user  # type: ignore[return-value]  # 匿名分支不会注册该覆盖

        async def _perms(user_id: str, db: object) -> set[str]:
            return set()

        @asynccontextmanager
        async def _ctx() -> AsyncGenerator[AsyncClient, None]:
            fastapi_app.dependency_overrides[get_db] = _override_get_db
            if user is None:
                fastapi_app.dependency_overrides.pop(get_current_user, None)
            else:
                fastapi_app.dependency_overrides[get_current_user] = _override_user
            try:
                with patch("app.platform.permission.deps.get_user_permissions", new=_perms):
                    transport = ASGITransport(app=fastapi_app)
                    async with AsyncClient(transport=transport, base_url="http://test") as ac:
                        yield ac
            finally:
                fastapi_app.dependency_overrides.clear()

        return _ctx()


@pytest.fixture
async def api() -> AsyncIterator[_Harness]:
    async with _test_session_factory() as session:
        try:
            yield _Harness(session)
        finally:
            fastapi_app.dependency_overrides.clear()
            await session.rollback()


async def _seed(
    api: _Harness, user: User, *, status: str = "pending",
    business_type: str | None = None, created_at: datetime | None = None,
    signature_png: str | None = None,
) -> SignatureRequest:
    """直接落一条 user 发起的签字记录。"""
    token = f"tok-{uuid.uuid4().hex[:12]}"
    row = SignatureRequest(
        business_type=business_type or f"biz-{uuid.uuid4().hex[:8]}",
        business_id=f"biz-{uuid.uuid4().hex[:8]}",
        title="劳动合同签收确认",
        signer_name="张三",
        signer_id="100001",
        token=token,
        sign_url=f"http://sig.test/s/{token}",
        status=status,
        expires_at=NOW + timedelta(days=7),
        signature_png=signature_png,
        created_by=user.id,
        created_at=created_at or NOW,
    )
    api.session.add(row)
    await api.session.flush()
    return row


@pytest.mark.asyncio
async def test_mine_lists_only_my_signatures_with_business_labels(api: _Harness) -> None:
    """只列出我发起的记录（最新在前），标明是哪个业务发起的；别人发起的看不到。"""
    me = await api.user("发起人甲")
    other = await api.user("发起人乙")
    known, unknown = f"biz-{uuid.uuid4().hex[:8]}", f"biz-{uuid.uuid4().hex[:8]}"
    service.register_business(known, "测试业务签收")
    mine_old = await _seed(
        api, me, status="expired", business_type=known, created_at=NOW - timedelta(days=2),
    )
    mine_new = await _seed(
        api, me, status="signed", business_type=unknown, created_at=NOW - timedelta(days=1),
    )
    theirs = await _seed(api, other, business_type=known, created_at=NOW)

    async with api.client(me) as ac:
        res = await ac.get(f"{BASE}/mine")
    assert res.status_code == 200, res.text
    body = res.json()
    assert [row["token"] for row in body["data"]] == [mine_new.token, mine_old.token]
    assert body["meta"]["total"] == 2
    assert theirs.token not in [row["token"] for row in body["data"]]
    # 业务名称取自业务模块的登记；没登记过的业务原样显示类型键
    assert [row["business_label"] for row in body["data"]] == [unknown, "测试业务签收"]
    assert body["data"][0]["has_signature"] is False


@pytest.mark.asyncio
async def test_mine_refreshes_pending_and_serves_signature_png(
    api: _Harness, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """打开列表时向签字服务刷新待签署的记录：员工已签就落签名证据，随后能取到签名图。"""
    me = await api.user("发起人甲")
    record = await _seed(api, me)

    async def fake_get(token: str) -> client.SignatureStatus:
        return client.SignatureStatus.model_validate({
            "token": token, "status": "signed", "deviceCheck": "matched",
            "signedAt": "2026-12-17T02:00:00.000Z",
            "openedCount": 3, "lastOpenedAt": "2026-12-17T01:55:00.000Z",
            "device": {"deviceId": "d1", "summary": "iPhone · Safari"},
            "signature": {"png": PNG_B64, "width": 600, "height": 200},
        })

    monkeypatch.setattr(client, "get_signature_request", fake_get)

    async with api.client(me) as ac:
        res = await ac.get(f"{BASE}/mine")
        assert res.status_code == 200, res.text
        row = res.json()["data"][0]
        assert (row["status"], row["has_signature"], row["device_check"]) == ("signed", True, "matched")
        assert row["opened_count"] == 3 and row["device_info"]["deviceId"] == "d1"

        res = await ac.get(f"{BASE}/mine/{record.token}/signature.png")
    assert res.status_code == 200, res.text
    assert res.content == base64.b64decode(PNG_B64)
    assert res.headers["content-type"] == "image/png"


@pytest.mark.asyncio
async def test_signature_png_only_for_the_initiator(api: _Harness) -> None:
    """签名图只认自己发起的记录：别人发起的 token 取不到，还没签的也取不到。"""
    me = await api.user("发起人甲")
    other = await api.user("发起人乙")
    signed = await _seed(api, me, status="signed", signature_png=PNG_B64)
    unsigned = await _seed(api, me)

    async with api.client(other) as ac:
        res = await ac.get(f"{BASE}/mine/{signed.token}/signature.png")
    assert res.status_code == 404

    async with api.client(me) as ac:
        res = await ac.get(f"{BASE}/mine/{unsigned.token}/signature.png")
        assert res.status_code == 404
        res = await ac.get(f"{BASE}/mine/{signed.token}/signature.png")
    assert res.status_code == 200 and res.content == base64.b64decode(PNG_B64)


@pytest.mark.asyncio
async def test_mine_requires_login(api: _Harness) -> None:
    """未登录不能看签字记录，也不能取签名图。"""
    me = await api.user("发起人甲")
    record = await _seed(api, me, status="signed", signature_png=PNG_B64)
    async with api.client(None) as ac:
        res = await ac.get(f"{BASE}/mine")
        assert res.status_code == 401
        res = await ac.get(f"{BASE}/mine/{record.token}/signature.png")
        assert res.status_code == 401
