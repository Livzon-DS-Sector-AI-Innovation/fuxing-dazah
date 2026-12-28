"""在线签字平台域 service / public_api 测试。

跑在共享开发库上（db_session 每用例回滚）：业务键用 uuid 派生值避免与
历史残留数据相撞，断言只针对本用例创建的记录；外部客户端函数全部打桩，
不真连签字服务；飞书发卡也不真发（见 conftest 的 signature_env）。
"""

from __future__ import annotations

import asyncio
import base64
import uuid
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.exceptions import AppException
from app.platform.identity.models import User
from app.platform.integrations.signature import client
from app.platform.signature import public_api, repository, service
from app.platform.signature.models import SignatureRequest
from tests.conftest import _test_session_factory

BUSINESS = "hr_labor_contract"
NOW = datetime(2026, 12, 17, 10, 0, tzinfo=UTC)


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
    callback_key: str | None = None,
) -> SignatureRequest:
    """直接落一条签字记录（绕过外部调用），供刷新/查询/回调类用例做前置。"""
    record = SignatureRequest(
        business_type=business_type,
        business_id=business_id,
        title="劳动合同签署确认",
        signer_name="郑伟",
        signer_id="111003032",
        token=token,
        callback_key=callback_key,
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


async def test_initiate_leaves_callback_address_and_keeps_token_out_of_it(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """发起时把回调地址交给签字服务：地址按本条记录的回调 key 路由、不含 token
    （token 能打开签署页内容，会进访问日志）；key 落库，回调凭它找到记录。"""
    seen: dict[str, object] = {}
    token = _unique("tok")

    async def fake_create(**kwargs: object) -> client.SignatureCreated:
        seen.update(kwargs)
        return client.SignatureCreated(
            token=token, url=f"http://sig.test/s/{token}", status="pending",
            createdAt=NOW, expiresAt=NOW + timedelta(days=7),
        )

    monkeypatch.setattr(client, "create_signature_request", fake_create)
    business_id = _unique("biz")

    await public_api.initiate_signature(
        db_session,
        business_type=BUSINESS,
        business_id=business_id,
        title="劳动合同签收确认",
        signer_name="郑伟",
        content=[{"type": "markdown", "markdown": "请确认签收"}],
    )

    url = str(seen["callback_url"])
    key = url.rsplit("/", 1)[1]
    assert url == f"http://dazah.test{service.CALLBACK_PATH}/{key}"
    assert token not in url
    record = await repository.get_by_callback_key(db_session, key=key)
    assert record is not None and record.token == token


async def test_initiate_without_callback_address_fails_closed(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """没配回调地址：发起直接报「签字服务暂时不可用」，不去动签字服务——没有回调地址的
    记录等不到状态变化，而定时的兜底查询已经没了，不能留一条永远刷不到的记录。"""
    monkeypatch.setattr(get_settings(), "SIGNATURE_CALLBACK_BASE_URL", "  ")
    create = AsyncMock()
    monkeypatch.setattr(client, "create_signature_request", create)

    with pytest.raises(AppException) as ei:
        await public_api.initiate_signature(
            db_session,
            business_type=BUSINESS,
            business_id=_unique("biz"),
            title="t",
            signer_name="郑伟",
            content=[{"type": "markdown", "markdown": "m"}],
        )

    assert ei.value.status_code == 502
    assert ei.value.message == service.SERVICE_UNAVAILABLE_MESSAGE
    create.assert_not_awaited()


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


# ─── 签字服务回调 ───

# 签字服务查询接口在「已签署」时返回的签署结果
SIGNED = {
    "signedAt": "2026-12-28T02:11:03.000Z",
    "deviceCheck": "matched",
    "device": {"deviceId": "d1", "summary": "iPhone · Safari"},
    "signature": {"png": "aWNn", "width": 600, "height": 200},
}


def _remote(token: str, status: str, **fields: object) -> client.SignatureStatus:
    """一条查询结果（签字服务 GET 接口的返回形态）。"""
    return client.SignatureStatus.model_validate(
        {"token": token, "status": status, "openedCount": 2, **fields}
    )


async def _seed_callback(
    db: AsyncSession, *, business_type: str = BUSINESS, created_by: uuid.UUID | None = None,
) -> SignatureRequest:
    """落一条带回调 key 的待签署记录，返回它（callback_key 已填）。"""
    key = _unique("cb")
    return await _seed(
        db, business_type=business_type, business_id=_unique("biz"), token=_unique("tok"),
        created_by=created_by, callback_key=key,
    )


async def _local(db: AsyncSession, record: SignatureRequest) -> SignatureRequest:
    """重新从库里读这条记录（只读本库，不碰签字服务）。"""
    got = await repository.get_by_callback_key(db, key=record.callback_key)  # type: ignore[arg-type]
    assert got is not None
    return got


async def _deliver(db: AsyncSession, record: SignatureRequest) -> service.CallbackResult:
    """签字服务的一次回调走完整：前半段查询并落库，后半段通知发起人、业务回写（生产里两段之间由路由提交）。"""
    result = await service.handle_callback(db, key=record.callback_key)  # type: ignore[arg-type]
    await service.finish_callback(db, result)
    return result


async def test_callback_captures_signature_nobody_came_to_read(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """没人打开过列表：回调到达后凭 token 查询，签名图 / 签署时间 / 设备结论落库；
    这条就此是终态，之后用户打开列表也不再去问签字服务。"""
    record = await _seed_callback(db_session)
    get = AsyncMock(return_value=_remote(record.token, "signed", **SIGNED))
    monkeypatch.setattr(client, "get_signature_request", get)

    await _deliver(db_session, record)

    stored = await _local(db_session, record)
    assert stored.status == "signed" and stored.signature_png == "aWNn"
    assert stored.signed_at == datetime(2026, 12, 28, 2, 11, 3, tzinfo=UTC)
    assert stored.device_check == "matched" and stored.opened_count == 2
    rows = await public_api.list_business_signatures(
        db_session, business_type=BUSINESS, business_id=record.business_id,
    )
    assert rows[0].status == "signed" and rows[0].has_signature is True
    get.assert_awaited_once_with(record.token)


async def test_forged_signed_callback_is_ignored_and_latest_query_wins(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """回调不带凭证，只当查询信号：伪造的「已签署」回调，查回来仍是待签署，就什么都不改；
    之后真正的签署由下一次查询（回调或手动查看）落到库里——以最新一次查询结果为准。"""
    record = await _seed_callback(db_session)
    get = AsyncMock(return_value=_remote(record.token, "pending", openedCount=4))
    monkeypatch.setattr(client, "get_signature_request", get)

    await _deliver(db_session, record)

    rows = await public_api.list_business_signatures(
        db_session, business_type=BUSINESS, business_id=record.business_id,
    )
    assert rows[0].status == "pending" and rows[0].has_signature is False
    assert rows[0].opened_count == 4  # 查回来的打开次数照常更新

    get.return_value = _remote(record.token, "signed", **SIGNED)
    rows = await public_api.list_business_signatures(
        db_session, business_type=BUSINESS, business_id=record.business_id,
    )
    assert rows[0].status == "signed" and rows[0].has_signature is True


async def test_callback_marks_revoked(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch, signature_env: AsyncMock,
) -> None:
    """在签字服务那边被撤销（管理页或别的入口）：回调核实后本地置已撤销，没有签名图，也不通知发起人。"""
    record = await _seed_callback(db_session)
    monkeypatch.setattr(
        client, "get_signature_request", AsyncMock(return_value=_remote(record.token, "revoked")),
    )

    await _deliver(db_session, record)

    stored = await _local(db_session, record)
    assert stored.status == "revoked" and stored.signature_png is None
    signature_env.assert_not_awaited()


@pytest.mark.parametrize("failure", ["down", "missing"])
async def test_callback_unverifiable_leaves_local_state(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch, failure: str,
) -> None:
    """回调核实不了（签字服务不可用 / 服务端已没有这条记录）：抛 CallbackUnverifiedError 让路由
    回 503、等签字服务重试；本地保持待签署，不落半截结果。"""
    record = await _seed_callback(db_session)
    error = (
        client.SignatureServiceError("连接签字服务失败")
        if failure == "down"
        else client.SignatureRequestNotFoundError("服务端无此记录")
    )
    monkeypatch.setattr(client, "get_signature_request", AsyncMock(side_effect=error))

    with pytest.raises(service.CallbackUnverifiedError):
        await service.handle_callback(db_session, key=record.callback_key)  # type: ignore[arg-type]

    stored = await _local(db_session, record)
    assert stored.status == "pending" and stored.signature_png is None


async def test_callback_with_unknown_key_is_rejected_without_querying(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """认不出的回调 key（伪造的、或上线回调之前发起的记录）：按不存在处理，不去问签字服务。"""
    get = AsyncMock()
    monkeypatch.setattr(client, "get_signature_request", get)

    with pytest.raises(AppException) as ei:
        await service.handle_callback(db_session, key=_unique("cb"))

    assert ei.value.status_code == 404
    get.assert_not_awaited()


async def test_callback_runs_business_hook(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """业务登记了回写钩子：回调落库后带着 (db, business_id) 调它，业务把变化抄到自己的表上；
    没登记钩子的业务不会被调用。"""
    hook = AsyncMock()
    hooked = _unique("biztype")
    service.register_business(hooked, "测试业务签收", on_changed=hook)
    monkeypatch.setattr(
        client, "get_signature_request", AsyncMock(return_value=_remote("", "revoked")),
    )

    record = await _seed_callback(db_session, business_type=hooked)
    await _deliver(db_session, record)
    hook.assert_awaited_once_with(db_session, record.business_id)

    hook.reset_mock()
    plain = await _seed_callback(db_session)
    await _deliver(db_session, record=plain)
    hook.assert_not_awaited()


async def test_hook_failure_after_commit_replays_only_the_write_back(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch, signature_env: AsyncMock,
) -> None:
    """业务回写失败：签字行已落定、通知已发出，都不受影响；签字服务重试时只补回写，不再发第二张卡片。"""
    hook = AsyncMock(side_effect=RuntimeError("台账写不进去"))
    hooked = _unique("biztype")
    service.register_business(hooked, "测试业务签收", on_changed=hook)
    user_id = await _initiator(db_session, open_id="ou_sig_initiator")
    record = await _seed_callback(db_session, business_type=hooked, created_by=user_id)
    monkeypatch.setattr(
        client, "get_signature_request", AsyncMock(return_value=_remote(record.token, "signed", **SIGNED)),
    )

    result = await service.handle_callback(db_session, key=record.callback_key)  # type: ignore[arg-type]
    with pytest.raises(RuntimeError, match="台账写不进去"):
        await service.finish_callback(db_session, result)

    assert (await _local(db_session, record)).status == "signed"
    assert signature_env.await_count == 1 and hook.await_count == 1

    hook.side_effect = None  # 签字服务重试，这回业务表能写了
    await _deliver(db_session, record)

    assert hook.await_count == 2 and signature_env.await_count == 1


async def test_concurrent_views_of_one_signing_claim_it_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """回调与手动查看同时看到已签署（员工刚签、HR 正好点了刷新）：「待签署 → 已签署」只能被认领一次，
    后到的那次认领不到，也就不会再通知发起人。两个真实会话验证数据库层面的并发。"""
    monkeypatch.setattr(client, "get_signature_request", AsyncMock())
    record_id = user_id = None
    try:
        async with _test_session_factory() as first, _test_session_factory() as second:
            user_id = await _initiator(first, open_id="ou_sig_initiator")
            record = await _seed_callback(first, created_by=user_id)
            record_id = record.id
            await first.commit()
            # 两个会话都在对方落库之前读到「待签署」
            early = await repository.get_by_token(
                first, business_type=BUSINESS, business_id=record.business_id, token=record.token,
            )
            late = await repository.get_by_token(
                second, business_type=BUSINESS, business_id=record.business_id, token=record.token,
            )
            assert early is not None and late is not None
            remote = _remote(record.token, "signed", **SIGNED)

            assert await service.apply_remote(first, early, remote) is True
            await first.commit()
            assert await service.apply_remote(second, late, remote) is False
            await second.commit()

        async with _test_session_factory() as check:
            stored = await check.get(SignatureRequest, record_id)
            assert stored is not None and stored.status == "signed"
    finally:
        async with _test_session_factory() as cleanup:
            await cleanup.execute(delete(SignatureRequest).where(SignatureRequest.id == record_id))
            await cleanup.execute(delete(User).where(User.id == user_id))
            await cleanup.commit()


async def test_local_read_never_queries_signature_service(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """只读本库的查询（refresh=False）：给后台回写任务用，绝不向签字服务发请求；
    默认的查询（用户正在看页面）照常刷新待签署的记录。"""
    record = await _seed_callback(db_session)
    get = AsyncMock(return_value=_remote(record.token, "signed", **SIGNED))
    monkeypatch.setattr(client, "get_signature_request", get)

    rows = await public_api.list_business_signatures(
        db_session, business_type=BUSINESS, business_id=record.business_id, refresh=False,
    )
    assert rows[0].status == "pending"
    get.assert_not_awaited()

    rows = await public_api.list_business_signatures(
        db_session, business_type=BUSINESS, business_id=record.business_id,
    )
    assert rows[0].status == "signed"
    get.assert_awaited_once_with(record.token)


# ─── 签署后通知发起人 ───


async def _initiator(db: AsyncSession, *, open_id: str | None) -> uuid.UUID:
    """造一位发起人；open_id 为 None 表示没有飞书账号。"""
    row = User(name="发起人", employee_no=f"SIG-{uuid.uuid4().hex[:8].upper()}", feishu_open_id=open_id)
    db.add(row)
    await db.flush()
    return row.id


async def test_initiator_gets_feishu_notice_when_signed(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch, signature_env: AsyncMock,
) -> None:
    """员工签了：发起人收到飞书卡片，写明是哪份签字、谁签的、什么时候签的（北京时间）。"""
    user_id = await _initiator(db_session, open_id="ou_sig_initiator")
    record = await _seed_callback(db_session, created_by=user_id)
    monkeypatch.setattr(
        client, "get_signature_request", AsyncMock(return_value=_remote(record.token, "signed", **SIGNED)),
    )

    await _deliver(db_session, record)

    signature_env.assert_awaited_once()
    open_id, title, content = signature_env.await_args.args
    assert open_id == "ou_sig_initiator" and title == "签字已签署"
    assert record.title in content and "**郑伟**" in content
    assert "2026-12-28 10:11" in content


@pytest.mark.parametrize("has_initiator", [True, False])
async def test_no_notice_when_initiator_has_no_feishu_account(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch, signature_env: AsyncMock,
    has_initiator: bool,
) -> None:
    """发起人没有飞书账号（或记录没有发起人）：不发通知也不报错，签署状态照常落库。"""
    user_id = await _initiator(db_session, open_id=None) if has_initiator else None
    record = await _seed_callback(db_session, created_by=user_id)
    monkeypatch.setattr(
        client, "get_signature_request", AsyncMock(return_value=_remote(record.token, "signed", **SIGNED)),
    )

    await _deliver(db_session, record)

    signature_env.assert_not_awaited()
    assert (await _local(db_session, record)).status == "signed"


@pytest.mark.parametrize("failure", ["returns_false", "raises"])
async def test_notice_failure_does_not_block_state(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch, signature_env: AsyncMock,
    failure: str,
) -> None:
    """飞书发不出去（返回失败 / 直接抛错）：只记日志，签署状态和签名图照常落库，回调处理
    不抛错——签字服务不必因此重试，也就不会重复通知。"""
    user_id = await _initiator(db_session, open_id="ou_sig_initiator")
    record = await _seed_callback(db_session, created_by=user_id)
    monkeypatch.setattr(
        client, "get_signature_request", AsyncMock(return_value=_remote(record.token, "signed", **SIGNED)),
    )
    if failure == "returns_false":
        signature_env.return_value = False
    else:
        signature_env.side_effect = RuntimeError("飞书不可用")

    await _deliver(db_session, record)

    stored = await _local(db_session, record)
    assert stored.status == "signed" and stored.signature_png == "aWNn"


async def test_notice_sent_once_when_view_sees_signature_before_callback(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch, signature_env: AsyncMock,
) -> None:
    """回调晚到（后端重启期间签字服务在重试）、用户先打开列表看到了已签署：通知在状态变化时
    就发；之后回调到达只是再查一次，不重发。"""
    user_id = await _initiator(db_session, open_id="ou_sig_initiator")
    record = await _seed_callback(db_session, created_by=user_id)
    monkeypatch.setattr(
        client, "get_signature_request", AsyncMock(return_value=_remote(record.token, "signed", **SIGNED)),
    )

    await public_api.list_business_signatures(
        db_session, business_type=BUSINESS, business_id=record.business_id,
    )
    assert signature_env.await_count == 1

    await _deliver(db_session, record)
    assert signature_env.await_count == 1


async def test_no_notice_for_revoked_or_long_signed_records(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch, signature_env: AsyncMock,
) -> None:
    """撤销、以及上线前就已经签好的存量记录：都不发通知——通知只挂在「待签署 → 已签署」这一次变化上。"""
    user_id = await _initiator(db_session, open_id="ou_sig_initiator")
    revoked = await _seed_callback(db_session, created_by=user_id)
    old = await _seed(
        db_session, business_type=BUSINESS, business_id=_unique("biz"), token=_unique("tok"),
        status="signed", signature_png="aWNn", created_by=user_id, callback_key=_unique("cb"),
    )
    monkeypatch.setattr(
        client, "get_signature_request",
        AsyncMock(side_effect=lambda t: _remote(t, "revoked" if t == revoked.token else "signed", **SIGNED)),
    )

    await _deliver(db_session, revoked)
    await _deliver(db_session, old)

    signature_env.assert_not_awaited()
