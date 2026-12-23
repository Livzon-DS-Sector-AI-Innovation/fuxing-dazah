"""在线签字平台域 service / public_api 测试。

跑在共享开发库上（db_session 每用例回滚）：业务键用 uuid 派生值避免与
历史残留数据相撞，断言只针对本用例创建的记录；外部客户端函数全部打桩，
不真连签字服务。
"""

from __future__ import annotations

import asyncio
import base64
import uuid
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppException
from app.platform.identity.models import User
from app.platform.integrations.signature import client
from app.platform.signature import public_api, repository, service
from app.platform.signature.models import SignatureRequest


def _unique(name: str) -> str:
    """业务键/token 用 uuid 派生，保证与共享库残留数据不冲突。"""
    return f"{name}-{uuid.uuid4().hex[:12]}"


async def _seed(
    db: AsyncSession,
    *,
    business_type: str,
    business_id: str,
    token: str,
    status: str = "pending",
    expires_at: datetime | None = None,
    signature_png: str | None = None,
    created_by: uuid.UUID | None = None,
) -> SignatureRequest:
    """直接落一条签字记录（绕过外部调用），供刷新/查询类用例做前置。"""
    record = SignatureRequest(
        business_type=business_type,
        business_id=business_id,
        title="劳动合同签署确认",
        signer_name="郑伟",
        signer_id="111003032",
        token=token,
        sign_url=f"http://sig.test/s/{token}",
        status=status,
        expires_at=expires_at or datetime.now(UTC) + timedelta(days=7),
        signature_png=signature_png,
        created_by=created_by,
    )
    return await repository.create(db, record)


async def _any_user_id(db: AsyncSession) -> uuid.UUID:
    """created_by 有 identity.users 外键：取开发库里任意一个真实用户当发起人。"""
    return (await db.execute(select(User.id).order_by(User.id).limit(1))).scalar_one()


async def test_initiate_persists_business_record(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """发起签字：调外部服务拿 token/链接后完整落库，业务键与发起人可追溯。"""
    token = _unique("tok")
    # created_by 有 identity.users 外键，取开发库真实用户当发起人
    user_id = (
        await db_session.execute(select(User.id).order_by(User.id).limit(1))
    ).scalar_one()

    async def fake_create(**kwargs: object) -> client.SignatureCreated:
        assert kwargs["title"] == "离职证明签收"
        return client.SignatureCreated.model_validate(
            {
                "token": token,
                "url": f"http://sig.test/s/{token}",
                "status": "pending",
                "createdAt": "2026-12-15T10:23:45.000Z",
                "expiresAt": "2026-12-22T10:23:45.000Z",
            }
        )

    monkeypatch.setattr(client, "create_signature_request", fake_create)

    business_id = _unique("biz")
    initiation = await public_api.initiate_signature(
        db_session,
        business_type="hr_departure_record",
        business_id=business_id,
        title="离职证明签收",
        signer_name="郑伟",
        signer_id="111003032",
        content=[{"type": "markdown", "markdown": "请确认签收"}],
        initiated_by=user_id,
    )

    assert initiation.token == token
    assert initiation.sign_url == f"http://sig.test/s/{token}"
    record = await repository.get_by_token(
        db_session,
        business_type="hr_departure_record",
        business_id=business_id,
        token=token,
    )
    assert record is not None
    assert record.status == "pending"
    assert record.signer_id == "111003032"
    assert record.expires_at == datetime(2026, 12, 22, 10, 23, 45, tzinfo=UTC)
    assert record.created_by == user_id


async def test_initiate_translates_service_error_to_502(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """外部服务失败时发起签字：对外统一成 502 AppException（模块端点可直接透传），
    界面只看到一句能照着做的话，技术原因（未配置 / 连不上 / 鉴权失败）只进日志。"""

    async def fake_create(**kwargs: object) -> client.SignatureCreated:
        raise client.SignatureServiceError("签字服务未配置：请在 .env 设置 SIGNATURE_SERVICE_API_KEY")

    monkeypatch.setattr(client, "create_signature_request", fake_create)
    # 业务日志不向根 logger 传播，pytest 的 caplog 抓不到：直接记下 logger 的调用
    logged: list[str] = []

    class _Logger:
        def error(self, message: str, *args: object) -> None:
            logged.append(message % args)

    monkeypatch.setattr(service, "logger", _Logger())

    with pytest.raises(AppException) as ei:
        await public_api.initiate_signature(
            db_session,
            business_type="hr_labor_contract",
            business_id=_unique("biz"),
            title="t",
            signer_name="n",
            content=[{"type": "markdown", "markdown": "m"}],
        )
    assert ei.value.status_code == 502
    # 给 HR 看的是业务文案：不出现环境变量名、英文报错这类技术细节
    assert ei.value.message == service.SERVICE_UNAVAILABLE_MESSAGE
    assert "SIGNATURE_SERVICE_API_KEY" not in ei.value.message
    # 技术原因留给排查的人
    assert len(logged) == 1 and "SIGNATURE_SERVICE_API_KEY" in logged[0]


def test_client_times_out_fast_on_connect_but_allows_large_uploads() -> None:
    """连接签字服务最多等 5 秒（服务不可达时不让用户干等）；
    读写仍放宽到 60 秒（发起签署要把合同扫描件整个传过去）。"""
    assert client._TIMEOUT.connect == 5.0
    assert client._TIMEOUT.read == 60.0
    assert client._TIMEOUT.write == 60.0


async def test_list_refresh_captures_signature_evidence_once(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """列表刷新见到已签署：签名图/设备结论/签署时间一次性落库（证据自持），
    且 signed 是终态，再次列表不再调外部服务。"""
    token = _unique("tok")
    business_id = _unique("biz")
    await _seed(
        db_session,
        business_type="hr_labor_contract",
        business_id=business_id,
        token=token,
    )
    calls = {"n": 0}

    async def fake_get(t: str) -> client.SignatureStatus:
        calls["n"] += 1
        assert t == token
        return client.SignatureStatus.model_validate(
            {
                "token": t,
                "status": "signed",
                "deviceCheck": "unmatched",
                "signedAt": "2026-12-16T03:00:00.000Z",
                "openedCount": 2,
                "lastOpenedAt": "2026-12-16T02:55:00.000Z",
                "device": {"type": "mobile", "summary": "iPhone · Safari"},
                "signature": {"png": "aWNn", "width": 600, "height": 200},
            }
        )

    monkeypatch.setattr(client, "get_signature_request", fake_get)

    signatures = await public_api.list_business_signatures(
        db_session, business_type="hr_labor_contract", business_id=business_id
    )
    assert [s.status for s in signatures] == ["signed"]
    assert signatures[0].has_signature is True
    assert signatures[0].device_check == "unmatched"
    assert signatures[0].signed_at == datetime(2026, 12, 16, 3, 0, 0, tzinfo=UTC)
    # 链接打开情况随刷新一并落库：次数与最近打开时间对模块可见
    assert signatures[0].opened_count == 2
    assert signatures[0].last_opened_at == datetime(2026, 12, 16, 2, 55, 0, tzinfo=UTC)

    # 证据确实落库（服务不保证留存），终态记录第二次列表不再触发外部调用
    png = await service.get_signature_png(
        db_session,
        business_type="hr_labor_contract",
        business_id=business_id,
        token=token,
    )
    assert png == base64.b64decode("aWNn")
    await public_api.list_business_signatures(
        db_session, business_type="hr_labor_contract", business_id=business_id
    )
    assert calls["n"] == 1


async def test_list_refreshes_pending_in_parallel(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """多条 pending 同时刷新：每条都等到其它条也发起后返回；逐条刷新会卡在第一条。"""
    business_id = _unique("biz")
    tokens = [_unique("tok") for _ in range(3)]
    for token in tokens:
        await _seed(
            db_session,
            business_type="hr_labor_contract",
            business_id=business_id,
            token=token,
        )

    started = 0
    gate = asyncio.Event()

    async def fake_get(t: str) -> client.SignatureStatus:
        nonlocal started
        started += 1
        if started == len(tokens):
            gate.set()
        await asyncio.wait_for(gate.wait(), timeout=0.5)
        return client.SignatureStatus.model_validate(
            {"token": t, "status": "pending", "openedCount": 1}
        )

    monkeypatch.setattr(client, "get_signature_request", fake_get)

    signatures = await public_api.list_business_signatures(
        db_session, business_type="hr_labor_contract", business_id=business_id
    )

    assert len(signatures) == 3
    assert [s.opened_count for s in signatures] == [1, 1, 1]


async def test_list_refresh_timeout_keeps_local_snapshot(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """单条远端刷新超时：最多等整体时限，其它条照常刷新，超时那条保持本地快照。"""
    monkeypatch.setattr(service, "_REFRESH_TIMEOUT_SECONDS", 0.05)
    business_id = _unique("biz")
    slow_token = _unique("tok-slow")
    fast_token = _unique("tok-fast")
    for token in (slow_token, fast_token):
        await _seed(
            db_session,
            business_type="hr_labor_contract",
            business_id=business_id,
            token=token,
        )

    async def fake_get(t: str) -> client.SignatureStatus:
        if t == slow_token:
            await asyncio.sleep(10)
        return client.SignatureStatus.model_validate(
            {"token": t, "status": "signed", "signedAt": "2026-12-16T03:00:00.000Z"}
        )

    monkeypatch.setattr(client, "get_signature_request", fake_get)

    signatures = await asyncio.wait_for(
        public_api.list_business_signatures(
            db_session, business_type="hr_labor_contract", business_id=business_id
        ),
        timeout=2,
    )
    by_token = {s.token: s for s in signatures}
    assert by_token[slow_token].status == "pending"
    assert by_token[fast_token].status == "signed"


async def test_list_scoped_to_business(db_session: AsyncSession) -> None:
    """业务范围隔离：token 全局唯一，但 A 业务查不到 B 业务的记录与签名图。"""
    token_a = _unique("tok-a")
    token_b = _unique("tok-b")
    biz_a = _unique("biz-a")
    biz_b = _unique("biz-b")
    await _seed(
        db_session,
        business_type="hr_labor_contract",
        business_id=biz_a,
        token=token_a,
        status="signed",
        signature_png="aWNn",
    )
    await _seed(
        db_session, business_type="hr_labor_contract", business_id=biz_b, token=token_b
    )

    signatures_a = await public_api.list_business_signatures(
        db_session, business_type="hr_labor_contract", business_id=biz_a
    )
    assert [s.token for s in signatures_a] == [token_a]

    # 用 A 业务的范围去取 B 业务的 token：视为不存在
    with pytest.raises(HTTPException) as ei:
        await service.get_signature_png(
            db_session,
            business_type="hr_labor_contract",
            business_id=biz_a,
            token=token_b,
        )
    assert ei.value.status_code == 404


async def test_list_degrades_to_local_snapshot_when_remote_down(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """远端故障时列表降级：返回本地快照（pending），不因单条刷新失败拖垮整个列表。"""
    token = _unique("tok")
    business_id = _unique("biz")
    await _seed(
        db_session,
        business_type="hr_labor_contract",
        business_id=business_id,
        token=token,
    )

    async def fake_get(t: str) -> client.SignatureStatus:
        raise client.SignatureServiceError("连接签字服务失败")

    monkeypatch.setattr(client, "get_signature_request", fake_get)

    signatures = await public_api.list_business_signatures(
        db_session, business_type="hr_labor_contract", business_id=business_id
    )
    assert [s.status for s in signatures] == ["pending"]
    assert signatures[0].has_signature is False


async def test_expired_derived_locally_when_remote_unreachable(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """pending 且已过有效期、远端又查不到（如被清理）：本地落 expired，
    后续列表不再重复请求，签名图仍 404。"""
    token = _unique("tok")
    business_id = _unique("biz")
    await _seed(
        db_session,
        business_type="hr_labor_contract",
        business_id=business_id,
        token=token,
        expires_at=datetime.now(UTC) - timedelta(hours=1),
    )
    calls = {"n": 0}

    async def fake_get(t: str) -> client.SignatureStatus:
        calls["n"] += 1
        raise client.SignatureRequestNotFoundError(
            f"签署记录在签字服务不存在（token={t}）"
        )

    monkeypatch.setattr(client, "get_signature_request", fake_get)

    signatures = await public_api.list_business_signatures(
        db_session, business_type="hr_labor_contract", business_id=business_id
    )
    assert [s.status for s in signatures] == ["expired"]
    record = await repository.get_by_token(
        db_session,
        business_type="hr_labor_contract",
        business_id=business_id,
        token=token,
    )
    assert record is not None
    assert record.status == "expired"

    await public_api.list_business_signatures(
        db_session, business_type="hr_labor_contract", business_id=business_id
    )
    assert calls["n"] == 1

    with pytest.raises(HTTPException) as ei:
        await service.get_signature_png(
            db_session,
            business_type="hr_labor_contract",
            business_id=business_id,
            token=token,
        )
    assert ei.value.status_code == 404


async def test_get_signature_png_requires_signed_evidence(
    db_session: AsyncSession,
) -> None:
    """未签署的记录没有签名图：取图 404（证据只在见到已签署时落库）。"""
    token = _unique("tok")
    business_id = _unique("biz")
    await _seed(
        db_session,
        business_type="hr_labor_contract",
        business_id=business_id,
        token=token,
    )

    with pytest.raises(HTTPException) as ei:
        await service.get_signature_png(
            db_session,
            business_type="hr_labor_contract",
            business_id=business_id,
            token=token,
        )
    assert ei.value.status_code == 404


# ─── 撤销 ───


async def _seed_initiated(
    db: AsyncSession, *, status: str = "pending"
) -> tuple[uuid.UUID, str]:
    """落一条「有人发起的」签字记录，返回 (发起人, token)。"""
    user_id = await _any_user_id(db)
    token = _unique("tok")
    await _seed(
        db,
        business_type="hr_labor_contract",
        business_id=_unique("biz"),
        token=token,
        status=status,
        created_by=user_id,
    )
    return user_id, token


async def test_revoke_marks_pending_record_revoked(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """发起人撤销自己发起的待签署记录：签字服务上的链接作废，本地置 revoked；
    revoked 是终态，之后「我发起的签字」不再向签字服务查这条。"""
    user_id, token = await _seed_initiated(db_session)
    revoked: list[str] = []

    async def fake_revoke(t: str) -> None:
        revoked.append(t)

    async def unexpected_get(t: str) -> client.SignatureStatus:
        raise AssertionError("终态记录不应再查询签字服务")

    monkeypatch.setattr(client, "revoke_signature_request", fake_revoke)
    monkeypatch.setattr(client, "get_signature_request", unexpected_get)

    await service.revoke_initiated(db_session, user_id=user_id, token=token)

    assert revoked == [token]
    records, _total = await service.list_initiated_by(db_session, user_id=user_id)
    assert {r.token: r.status for r in records}[token] == "revoked"


async def test_revoke_refuses_records_no_longer_pending(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """已签署 / 已过期 / 已撤销过的记录不能再撤：不去动签字服务、本地不变，提示说明原因。"""
    revoke = AsyncMock()
    monkeypatch.setattr(client, "revoke_signature_request", revoke)
    cases = {
        "signed": "员工已签署，不能撤销",
        "expired": "签署链接已过期，不能撤销",
        "revoked": "这条签署已经撤销过了",
    }
    for status, message in cases.items():
        user_id, token = await _seed_initiated(db_session, status=status)
        with pytest.raises(AppException) as ei:
            await service.revoke_initiated(db_session, user_id=user_id, token=token)
        assert ei.value.message == message
        record = await repository.get_initiated_by_token(
            db_session, user_id=user_id, token=token
        )
        assert record is not None and record.status == status
    revoke.assert_not_awaited()


async def test_revoke_refuses_other_peoples_records(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """别人发起的签字撤不了：按不存在处理（404），签字服务不会被调用。"""
    _user_id, token = await _seed_initiated(db_session)
    revoke = AsyncMock()
    monkeypatch.setattr(client, "revoke_signature_request", revoke)

    with pytest.raises(HTTPException) as ei:
        await service.revoke_initiated(db_session, user_id=uuid.uuid4(), token=token)

    assert ei.value.status_code == 404
    revoke.assert_not_awaited()


@pytest.mark.parametrize(
    ("remote_status", "message"),
    [
        ("signed", "员工已签署，不能撤销"),
        ("expired", "签署链接已过期，不能撤销"),
        (None, "签字服务上已找不到这条签署记录，不能撤销"),
    ],
)
async def test_revoke_reports_why_remote_refused(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch,
    remote_status: str | None, message: str,
) -> None:
    """本地还是待签署、签字服务却拒绝了（员工刚签完 / 刚过期 / 记录已被清理）：
    界面拿到一句说得清的原因，本地记录保持原样等下一次刷新跟上。"""
    user_id, token = await _seed_initiated(db_session)

    async def fake_revoke(t: str) -> None:
        raise client.SignatureRequestClosedError(
            remote_status, f"撤销签署未生效（token={t}）"
        )

    monkeypatch.setattr(client, "revoke_signature_request", fake_revoke)

    with pytest.raises(AppException) as ei:
        await service.revoke_initiated(db_session, user_id=user_id, token=token)

    assert ei.value.message == message
    assert ei.value.status_code == 400
    record = await repository.get_initiated_by_token(db_session, user_id=user_id, token=token)
    assert record is not None and record.status == "pending"


async def test_revoke_translates_service_error_to_502(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """撤销时签字服务连不上：对外统一成 502 的「暂时不可用」，技术原因只进日志，本地不变。"""
    user_id, token = await _seed_initiated(db_session)

    async def fake_revoke(t: str) -> None:
        raise client.SignatureServiceError(f"连接签字服务失败：{t}")

    monkeypatch.setattr(client, "revoke_signature_request", fake_revoke)
    logged: list[str] = []

    class _Logger:
        def error(self, message: str, *args: object) -> None:
            logged.append(message % args)

    monkeypatch.setattr(service, "logger", _Logger())

    with pytest.raises(AppException) as ei:
        await service.revoke_initiated(db_session, user_id=user_id, token=token)

    assert ei.value.status_code == 502
    assert ei.value.message == service.SERVICE_UNAVAILABLE_MESSAGE
    assert len(logged) == 1 and token in logged[0]


# ─── 每小时定时刷新 ───


async def test_refresh_open_records_captures_signatures_nobody_came_to_read(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """定时刷新：没人打开列表，员工签了的待签署记录也在这一轮把签名图 / 签署时间落库；
    已是终态的记录（已签署 / 已过期 / 已撤销）不再去问签字服务。"""
    signed_token = _unique("tok-signed")
    business_id = _unique("biz")
    await _seed(db_session, business_type="hr_labor_contract", business_id=business_id, token=signed_token)
    terminal: list[str] = []
    for status in ("signed", "expired", "revoked"):
        token = _unique(f"tok-{status}")
        terminal.append(token)
        await _seed(
            db_session, business_type="hr_labor_contract", business_id=business_id,
            token=token, status=status, signature_png="aWNn" if status == "signed" else None,
        )
    queried: list[str] = []

    async def fake_get(t: str) -> client.SignatureStatus:
        queried.append(t)
        if t != signed_token:
            # 共享库里别的待签署记录：当作这次没问到，保持本地快照
            raise client.SignatureServiceError("连接签字服务失败")
        return client.SignatureStatus.model_validate({
            "token": t, "status": "signed", "signedAt": "2026-12-23T08:00:00.000Z",
            "signature": {"png": "aWNn", "width": 600, "height": 200},
        })

    monkeypatch.setattr(client, "get_signature_request", fake_get)

    changed = await service.refresh_open_records(db_session)

    assert changed == 1
    assert signed_token in queried and set(terminal).isdisjoint(queried)
    png = await service.get_signature_png(
        db_session, business_type="hr_labor_contract", business_id=business_id, token=signed_token,
    )
    assert png == base64.b64decode("aWNn")
