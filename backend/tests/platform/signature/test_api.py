"""「我发起的签字」接口测试。

覆盖：只列出当前登录用户发起的记录（别人发起的看不到）、业务名称取自业务模块的登记、
打开列表时向签字服务刷新待签署记录并落签名证据、签名图只认自己发起的记录、未登录 401；
撤销只认发起人本人、员工已签的撤不了、每小时刷新任务挂在应用的后台服务清单上。
外部签字服务全部打桩，不真连；用户与业务键都用随机值，不与共享库里的数据相撞。
"""

from __future__ import annotations

import base64
import uuid
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, patch

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.main import MODULE_EXTENSIONS
from app.main import app as fastapi_app
from app.platform.identity.deps import get_current_user
from app.platform.identity.models import User
from app.platform.integrations.signature import client
from app.platform.module_lifecycle import ModuleHost
from app.platform.scheduler import SchedulerRegistry
from app.platform.signature import service
from app.platform.signature.lifecycle import SIGNATURE_PLATFORM_EXTENSION
from app.platform.signature.models import SignatureRequest
from app.platform.signature.scheduled import REFRESH_PENDING_TASK, run_refresh_pending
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
        expires_at=datetime.now(UTC) + timedelta(days=7),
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


@pytest.mark.asyncio
async def test_mine_revoke_invalidates_own_pending_signature(
    api: _Harness, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """发起人撤销自己发的待签署签字：签字服务上的链接作废，
    列表里这条变成已撤销、没有签名图，之后也不再向签字服务刷新它。"""
    me = await api.user("发起人甲")
    record = await _seed(api, me)
    revoke = AsyncMock()
    remote_get = AsyncMock()
    monkeypatch.setattr(client, "revoke_signature_request", revoke)
    monkeypatch.setattr(client, "get_signature_request", remote_get)

    async with api.client(me) as ac:
        res = await ac.delete(f"{BASE}/mine/{record.token}")
        assert res.status_code == 200, res.text
        rows = (await ac.get(f"{BASE}/mine")).json()["data"]
        row = next(r for r in rows if r["token"] == record.token)
        assert (row["status"], row["has_signature"]) == ("revoked", False)
        res = await ac.get(f"{BASE}/mine/{record.token}/signature.png")

    assert res.status_code == 404
    revoke.assert_awaited_once_with(record.token)
    remote_get.assert_not_awaited()


@pytest.mark.asyncio
async def test_revoke_only_allowed_for_the_initiator(
    api: _Harness, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """别人发起的签字撤不了（按不存在处理），没登录也撤不了；两种情况都不会去动签字服务。"""
    me = await api.user("发起人甲")
    other = await api.user("发起人乙")
    record = await _seed(api, me)
    revoke = AsyncMock()
    monkeypatch.setattr(client, "revoke_signature_request", revoke)

    async with api.client(other) as ac:
        res = await ac.delete(f"{BASE}/mine/{record.token}")
    assert res.status_code == 404

    async with api.client(None) as ac:
        res = await ac.delete(f"{BASE}/mine/{record.token}")
    assert res.status_code == 401

    revoke.assert_not_awaited()


@pytest.mark.asyncio
async def test_revoke_tells_hr_when_employee_already_signed(
    api: _Harness, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """员工已经签了还去撤：界面拿到一句能看懂的原因而不是技术报错，记录保持已签署。"""
    me = await api.user("发起人甲")
    record = await _seed(api, me, status="signed", signature_png=PNG_B64)
    revoke = AsyncMock()
    monkeypatch.setattr(client, "revoke_signature_request", revoke)

    async with api.client(me) as ac:
        res = await ac.delete(f"{BASE}/mine/{record.token}")
        assert res.status_code == 400, res.text
        assert res.json()["message"] == "员工已签署，不能撤销"
        rows = (await ac.get(f"{BASE}/mine")).json()["data"]

    assert next(r for r in rows if r["token"] == record.token)["status"] == "signed"
    revoke.assert_not_awaited()


def test_hourly_refresh_is_wired_as_background_task() -> None:
    """每小时刷新任务挂在应用的后台服务清单上：漏登记的话任务定义再对也不会跑，
    签署状态就只能靠有人打开列表才更新。"""
    host = ModuleHost(scheduler=SchedulerRegistry())

    SIGNATURE_PLATFORM_EXTENSION.register(host)

    task = host.scheduler.tasks[REFRESH_PENDING_TASK.name]
    assert task.schedule.expression == "0 * * * *"
    assert task.coro is run_refresh_pending
    assert any(ext is SIGNATURE_PLATFORM_EXTENSION for ext in MODULE_EXTENSIONS)
