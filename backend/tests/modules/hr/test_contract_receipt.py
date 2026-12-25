"""劳动合同签收确认 — 业务规则测试。

覆盖：发送条件（必须先归档扫描件、员工在职、有飞书账号、不能重复发、已签收不能再发）、
签署页内容（确认语 + 当前归档的扫描件；签字服务不收的格式拒绝）、飞书卡片文案与送达、
卡片发不出去时整次发送作废、接口权限（仅 HR）与签名图的业务范围。
外部签字服务、飞书发送与账号解析全部打桩，绝不外呼、不给真人发卡。
"""

import base64
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppException, NotFoundException
from app.core.file_storage import store_object
from app.modules.hr.labor_contract import archive_service, receipt
from app.modules.hr.labor_contract import repository as repo
from app.modules.hr.labor_contract.models import ContractArchiveVersion
from app.modules.hr.models import DepartureRecord, Employee
from app.platform.identity.models import User
from app.platform.integrations.signature import client as signature_client
from app.platform.signature import public_api as signature
from app.platform.signature import service as platform_service
from app.platform.signature.models import SignatureRequest
from tests.modules.hr import labor_contract_fixtures as fx

API = fx.API
EMPLOYEE_OPEN_ID = "ou_receipt_employee"
TOKEN = "tok-receipt"
SIGN_URL = "http://sig.test/s/tok-receipt?lk_mobile_jump_to_browser=true"
EXPIRES = datetime(2026, 12, 24, 10, 0, tzinfo=UTC)
NOW = datetime(2026, 12, 17, 10, 0, tzinfo=UTC)
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16
BMP = b"BM" + b"\x00" * 16


# ─── 打桩与造数据 ───


def _record(
    token: str = TOKEN, *, status: str = "pending", expires_at: datetime = EXPIRES,
    signed: bool = False,
) -> signature.BusinessSignature:
    """一条假的签字发起记录（平台 public_api 的返回形态）。"""
    return signature.BusinessSignature(
        token=token, status=status, title=receipt.TITLE, signer_name="张三", signer_id="100001",
        created_at=NOW, expires_at=expires_at,
        signed_at=NOW + timedelta(hours=1) if signed else None,
        opened_count=1 if status == "pending" else None,
        last_opened_at=NOW + timedelta(minutes=5) if status == "pending" else None,
        device_check="matched" if signed else None, device_info={"deviceId": "d1"} if signed else None,
        has_signature=signed,
    )


def _stub(
    monkeypatch: pytest.MonkeyPatch, records: list[signature.BusinessSignature],
    *, card_sent: bool = True,
) -> dict[str, AsyncMock]:
    """签字平台的调用、飞书发卡、账号解析全部打桩。

    records 是这份合同现有的签字记录；发起签署的打桩像真实流程一样往里加一条待签署。
    """
    async def initiate(*args: Any, **kwargs: Any) -> signature.SignatureInitiation:
        records.append(_record())
        return signature.SignatureInitiation(token=TOKEN, sign_url=SIGN_URL, expires_at=EXPIRES)

    stubs = {
        "initiate": AsyncMock(side_effect=initiate),
        "list": AsyncMock(side_effect=lambda *args, **kwargs: list(records)),
        "send_card": AsyncMock(return_value=card_sent),
    }
    monkeypatch.setattr(signature, "initiate_signature", stubs["initiate"])
    monkeypatch.setattr(signature, "list_business_signatures", stubs["list"])
    monkeypatch.setattr(
        "app.platform.integrations.feishu.notification.send_user_card", stubs["send_card"],
    )
    # 账号解析只看档案登记值：不查登录用户、不拉飞书通讯录
    monkeypatch.setattr(
        receipt, "_employee_open_id",
        AsyncMock(side_effect=lambda employee: employee.feishu_open_id),
    )
    return stubs


async def _archived(
    db: AsyncSession, *, open_id: str | None = EMPLOYEE_OPEN_ID,
    scan: bytes = fx.PDF, filename: str = "scan.pdf", **contract_kwargs: Any,
) -> tuple[Employee, Any]:
    """一个合同已录入且扫描件已归档的员工——发送签收确认的起点（飞书账号默认可用）。"""
    employee = await fx.employee(db)
    employee.feishu_open_id = open_id
    contract = await fx.contract(db, employee, **contract_kwargs)
    await archive_service.create_archive_version(
        db, contract=contract, file_bytes=scan, filename=filename,
    )
    return employee, contract


def _initiate_call(stubs: dict[str, AsyncMock]) -> Any:
    """发起签署那一次调用的记录；没有调用就断言失败。"""
    call = stubs["initiate"].await_args
    assert call is not None
    return call


def _statement(stubs: dict[str, AsyncMock]) -> str:
    """发起签署时交给签字服务的确认语。"""
    content = _initiate_call(stubs).kwargs["content"]
    assert content[0]["type"] == "markdown"
    return str(content[0]["markdown"])


def _sent_card(stubs: dict[str, AsyncMock]) -> tuple[str, dict[str, Any]]:
    """发给员工的飞书卡片：返回 (open_id, 卡片 JSON)。"""
    call = stubs["send_card"].await_args
    assert call is not None
    return call.args[0], call.kwargs["card"]


def _card_text(stubs: dict[str, AsyncMock]) -> str:
    return str(_sent_card(stubs)[1]["body"]["elements"][0]["content"])


@contextmanager
def scoped(scope: str) -> Iterator[None]:
    """把当前用户的数据范围换成指定值（部门范围 / 仅本人），用法同归档用例。"""
    with patch(
        "app.platform.permission.repository.PermissionRepository.get_effective_data_scope",
        new_callable=AsyncMock, return_value=scope,
    ):
        yield


# ─── 发送条件 ───


@pytest.mark.asyncio
async def test_send_requires_archived_scan(db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch) -> None:
    """没归档扫描件不能发：签收情况给出原因，发送被拒；归档后才能发。"""
    employee = await fx.employee(db_session)
    employee.feishu_open_id = EMPLOYEE_OPEN_ID
    contract = await fx.contract(db_session, employee)
    stubs = _stub(monkeypatch, [])
    try:
        state = await receipt.state(db_session, contract)
        assert state["status"] == "none"
        assert state["can_send"] is False
        assert "请先上传合同扫描件" in state["blocked_reason"]
        with pytest.raises(AppException, match="请先上传合同扫描件"):
            await receipt.send(db_session, contract=contract, user_id=None)
        stubs["initiate"].assert_not_awaited()

        await archive_service.create_archive_version(
            db_session, contract=contract, file_bytes=fx.PDF, filename="scan.pdf",
        )
        state = await receipt.state(db_session, contract)
        assert (state["status"], state["can_send"], state["blocked_reason"]) == ("none", True, None)
    finally:
        await fx.cleanup(db_session, [contract.id])


@pytest.mark.asyncio
async def test_send_rejects_departed_or_unreachable_employee(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """员工已离职不能再发；找不到飞书账号发不出签署链接。两种情况都不去动签字服务。"""
    employee, contract = await _archived(db_session)
    _other, other_contract = await _archived(db_session, open_id=None)
    stubs = _stub(monkeypatch, [])
    try:
        db_session.add(DepartureRecord(
            name=employee.name, employee_number=employee.employee_number,
            department=employee.department, position="专员",
            offboarding_type="个人原因", offboarding_date=date.today(),
        ))
        await db_session.flush()
        state = await receipt.state(db_session, contract)
        assert state["can_send"] is False
        assert "已离职" in state["blocked_reason"]

        # 签署链接只经飞书卡片送达：账号找不到时在发起之前就拦下
        state = await receipt.state(db_session, other_contract)
        assert state["can_send"] is False
        assert "飞书账号" in state["blocked_reason"]
        with pytest.raises(AppException, match="飞书账号"):
            await receipt.send(db_session, contract=other_contract, user_id=None)
        stubs["initiate"].assert_not_awaited()
    finally:
        await fx.cleanup(db_session, [contract.id, other_contract.id])


@pytest.mark.asyncio
async def test_resend_rules(db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch) -> None:
    """还在等签时不能重复发；链接过期后可以重发；已签收后不能再发。"""
    _employee, contract = await _archived(db_session)
    try:
        _stub(monkeypatch, [_record()])
        state = await receipt.state(db_session, contract)
        assert (state["status"], state["can_send"]) == ("pending", False)
        assert "等员工签署" in state["blocked_reason"] and "12 月 24 日" in state["blocked_reason"]
        with pytest.raises(AppException, match="等员工签署"):
            await receipt.send(db_session, contract=contract, user_id=None)

        # 平台查询会把「待签署且已过有效期」的记录按已过期返回
        stale = _record("tok-old", status="expired", expires_at=NOW - timedelta(days=1))
        _stub(monkeypatch, [stale])
        state = await receipt.state(db_session, contract)
        assert (state["status"], state["can_send"], state["blocked_reason"]) == ("expired", True, None)

        done = _record("tok-done", status="signed", signed=True)
        _stub(monkeypatch, [stale, done])
        state = await receipt.state(db_session, contract)
        assert (state["status"], state["can_send"]) == ("signed", False)
        assert "已签收" in state["blocked_reason"]
        assert state["current"]["token"] == "tok-done" and state["current"]["has_signature"] is True
        assert [r["token"] for r in state["history"]] == ["tok-old", "tok-done"]
    finally:
        await fx.cleanup(db_session, [contract.id])


@pytest.mark.asyncio
async def test_revoked_link_shows_as_revoked_and_can_be_resent(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """发起人在「我发起的签字」里撤销了签收链接：合同显示「已撤销」而不是「已过期」，
    HR 可以重新发送；撤销之后重发并被签收的，仍按已签收算。"""
    _employee, contract = await _archived(db_session)
    try:
        revoked = _record("tok-revoked", status="revoked")
        _stub(monkeypatch, [revoked])
        state = await receipt.state(db_session, contract)
        assert (state["status"], state["status_label"], state["can_send"], state["blocked_reason"]) == (
            "revoked", "已撤销", True, None,
        )
        assert state["current"]["status_label"] == "已撤销"

        # 撤销后重发：新链接进入待签署，被撤销的那条留在历次记录里
        await receipt.send(db_session, contract=contract, user_id=None)
        state = await receipt.state(db_session, contract)
        assert (state["status"], state["current"]["token"]) == ("pending", TOKEN)
        assert [r["token"] for r in state["history"]] == ["tok-revoked", TOKEN]

        done = _record("tok-done", status="signed", signed=True)
        _stub(monkeypatch, [done, revoked])
        state = await receipt.state(db_session, contract)
        assert (state["status"], state["can_send"]) == ("signed", False)
    finally:
        await fx.cleanup(db_session, [contract.id])


@pytest.mark.asyncio
async def test_send_locks_contract_and_rechecks_after_waiting(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """发送先锁合同行再判发送条件：等锁期间刚写入的待签记录会被这次发送看见并拦下。"""
    _employee, contract = await _archived(db_session)
    records: list[signature.BusinessSignature] = []
    stubs = _stub(monkeypatch, records)
    original_get = repo.get
    saw_lock = False

    async def racing_get(db: AsyncSession, contract_id: Any, **kwargs: Any) -> Any:
        nonlocal saw_lock
        locked = await original_get(db, contract_id, **kwargs)
        if kwargs.get("for_update"):
            saw_lock = True
            records.append(_record())  # 另一位 HR 在这把锁释放前已经发过一条
        return locked

    monkeypatch.setattr(repo, "get", racing_get)
    try:
        with pytest.raises(AppException, match="等员工签署"):
            await receipt.send(db_session, contract=contract, user_id=None)
        assert saw_lock
        stubs["initiate"].assert_not_awaited()
        stubs["send_card"].assert_not_awaited()
    finally:
        await fx.cleanup(db_session, [contract.id])


# ─── 签署页内容与送达 ───


@pytest.mark.asyncio
async def test_send_passes_scan_and_statement_to_signing_page(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """发送 = 把确认语和当前归档的扫描件交给签字服务，再把签署链接用飞书卡片发给员工本人。"""
    employee, contract = await _archived(db_session)
    stubs = _stub(monkeypatch, [])
    try:
        state = await receipt.send(db_session, contract=contract, user_id=None)

        call = _initiate_call(stubs)
        assert call.kwargs["business_type"] == receipt.BUSINESS_TYPE
        assert call.kwargs["business_id"] == str(contract.id)
        title = call.kwargs["title"]
        assert title.startswith("劳动合同签收确认")
        assert employee.name in title and employee.employee_number in title
        assert f"{contract.start_date.isoformat()} 至 {contract.end_date.isoformat()}" in title
        assert call.kwargs["signer_name"] == employee.name
        assert call.kwargs["signer_id"] == employee.employee_number
        statement = _statement(stubs)
        assert employee.name in statement
        assert f"{contract.start_date.isoformat()} 至 {contract.end_date.isoformat()}" in statement
        attachment = call.kwargs["content"][1]
        assert attachment["type"] == "pdf"
        assert base64.b64decode(attachment["data"]) == fx.PDF

        stubs["send_card"].assert_awaited_once()
        open_id, card = _sent_card(stubs)
        assert open_id == EMPLOYEE_OPEN_ID
        text = _card_text(stubs)
        assert f"[打开签署页]({SIGN_URL})" in text
        assert "确认您已收到合同文本一份" in text
        # 有效期按应用时区显示（EXPIRES 是 10:00 UTC）
        assert "12 月 24 日 18:00 前有效" in text
        # 发给员工的卡片只有文字和链接，没有按钮
        assert [element["tag"] for element in card["body"]["elements"]] == ["markdown"]

        assert (state["status"], state["can_send"]) == ("pending", False)
    finally:
        await fx.cleanup(db_session, [contract.id])


@pytest.mark.asyncio
async def test_send_accepts_image_scan_and_words_open_ended_contract(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """图片扫描件按图片交给签字服务；无固定期限的合同在确认语和卡片里写「无固定期限」。"""
    _employee, contract = await _archived(db_session, scan=PNG, filename="scan.png", open_ended=True)
    stubs = _stub(monkeypatch, [])
    try:
        await receipt.send(db_session, contract=contract, user_id=None)
        attachment = _initiate_call(stubs).kwargs["content"][1]
        assert (attachment["type"], attachment["mimeType"]) == ("image", "image/png")
        assert base64.b64decode(attachment["data"]) == PNG

        statement = _statement(stubs)
        assert "无固定期限" in statement and " 至 " not in statement
        assert "无固定期限" in _card_text(stubs)
    finally:
        await fx.cleanup(db_session, [contract.id])


@pytest.mark.asyncio
async def test_send_rejects_scan_type_signature_service_cannot_show(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """存量归档里的 BMP（现已不允许上传）签字服务展示不了：拒绝发送并提示换格式。"""
    _employee, contract = await _archived(db_session)
    key = f"contracts/{contract.id}/legacy.bmp"
    store_object(archive_service.MODULE, key, BMP, "image/bmp")
    # 每份合同只有一条当前归档：先让原来那条转历史，再放一条 BMP 的当前扫描件
    previous = await repo.get_current_version(db_session, contract.id)
    assert previous is not None
    previous.is_current = False
    await db_session.flush()
    db_session.add(ContractArchiveVersion(
        contract_id=contract.id, version_no=2, is_current=True, storage_key=key,
        file_name="legacy.bmp", content_type="image/bmp", size=len(BMP),
    ))
    await db_session.flush()
    stubs = _stub(monkeypatch, [])
    try:
        with pytest.raises(AppException, match="BMP"):
            await receipt.send(db_session, contract=contract, user_id=None)
        stubs["initiate"].assert_not_awaited()
        stubs["send_card"].assert_not_awaited()
    finally:
        await fx.cleanup(db_session, [contract.id], [key])


@pytest.mark.asyncio
async def test_send_aborts_when_card_is_not_delivered(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """卡片发不出去时发送失败并给出原因：不能留一条「待签署」却没人收到链接的记录。"""
    _employee, contract = await _archived(db_session)
    _stub(monkeypatch, [], card_sent=False)
    try:
        with pytest.raises(AppException, match=receipt.SEND_FAILED_MESSAGE):
            await receipt.send(db_session, contract=contract, user_id=None)
    finally:
        await fx.cleanup(db_session, [contract.id])


@pytest.mark.asyncio
async def test_send_reports_signature_service_failure(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """签字服务失败时把平台的对外文案原样报给 HR（技术原因在平台层就换掉了），且不去给员工发卡片。"""
    _employee, contract = await _archived(db_session)
    stubs = _stub(monkeypatch, [])
    stubs["initiate"].side_effect = AppException(
        status_code=502, message=platform_service.SERVICE_UNAVAILABLE_MESSAGE,
    )
    try:
        with pytest.raises(AppException, match="签字服务暂时不可用") as ei:
            await receipt.send(db_session, contract=contract, user_id=None)
        assert ei.value.status_code == 502
        stubs["send_card"].assert_not_awaited()
    finally:
        await fx.cleanup(db_session, [contract.id])


# ─── 接口 ───


@pytest.mark.asyncio
async def test_receipt_api_for_hr(
    client: AsyncClient, db_session: AsyncSession, test_user: User, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """HR 发送签收确认：记审计、返回待签署的签收情况；同一份合同再发被接口拦下。"""
    _employee, contract = await _archived(db_session)
    stubs = _stub(monkeypatch, [])
    try:
        res = await client.get(f"{API}/labor-contracts/{contract.id}/receipt")
        assert res.status_code == 200, res.text
        assert (res.json()["data"]["status"], res.json()["data"]["can_send"]) == ("none", True)

        res = await client.post(f"{API}/labor-contracts/{contract.id}/receipt/send")
        assert res.status_code == 200, res.text
        body = res.json()
        assert (body["data"]["status"], body["data"]["can_send"]) == ("pending", False)
        assert body["message"] == "已发送，等员工签署"
        assert _initiate_call(stubs).kwargs["initiated_by"] == test_user.id

        res = await client.post(f"{API}/labor-contracts/{contract.id}/receipt/send")
        assert res.status_code == 400
        assert "等员工签署" in res.json()["message"]
    finally:
        await fx.cleanup(db_session, [contract.id])


@pytest.mark.asyncio
async def test_send_rolls_back_signature_record_when_card_fails(
    client: AsyncClient, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """卡片发不出去时发送失败：真实签字服务写入的记录随本次发送回滚，签收情况仍是没有发过。"""
    _employee, contract = await _archived(db_session)
    token = "tok-card-failed"
    initiated: list[str] = []

    async def fake_create(**kwargs: Any) -> signature_client.SignatureCreated:
        initiated.append(str(kwargs["title"]))
        return signature_client.SignatureCreated.model_validate({
            "token": token,
            "url": f"http://sig.test/s/{token}",
            "status": "pending",
            "createdAt": "2026-12-17T10:00:00.000Z",
            "expiresAt": "2026-12-24T10:00:00.000Z",
        })

    monkeypatch.setattr(signature_client, "create_signature_request", fake_create)
    monkeypatch.setattr(
        "app.platform.integrations.feishu.notification.send_user_card",
        AsyncMock(return_value=False),
    )
    res = await client.post(f"{API}/labor-contracts/{contract.id}/receipt/send")
    assert res.status_code == 400, res.text
    assert receipt.SEND_FAILED_MESSAGE in res.json()["message"]
    assert initiated  # 真的走到了发起签署，不是在前置检查就失败
    rows = (await db_session.execute(
        select(SignatureRequest).where(
            SignatureRequest.business_type == receipt.BUSINESS_TYPE,
            SignatureRequest.business_id == str(contract.id),
        )
    )).scalars().all()
    assert rows == []
    res = await client.get(f"{API}/labor-contracts/{contract.id}/receipt")
    assert res.status_code == 200, res.text
    data = res.json()["data"]
    assert (data["status"], data["can_send"], data["history"]) == ("none", True, [])


@pytest.mark.asyncio
async def test_receipt_endpoints_are_hr_only(
    client: AsyncClient, db_session: AsyncSession, test_user: User, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """部门数据范围看不到也发不了签收确认、取不到签名图：签署情况带着员工本人的签名。"""
    test_user.department = "甲部门"
    employee, contract = await _archived(db_session)
    employee.department = "甲部门"
    contract.department = "甲部门"
    stubs = _stub(monkeypatch, [])
    try:
        with scoped("department"):
            res = await client.get(f"{API}/labor-contracts/{contract.id}/receipt")
            assert res.status_code == 403
            res = await client.post(f"{API}/labor-contracts/{contract.id}/receipt/send")
            assert res.status_code == 403
            res = await client.get(f"{API}/labor-contracts/{contract.id}/receipt/signatures/{TOKEN}")
            assert res.status_code == 403
        stubs["initiate"].assert_not_awaited()
    finally:
        await fx.cleanup(db_session, [contract.id])


@pytest.mark.asyncio
async def test_signature_png_is_scoped_to_this_contract(
    client: AsyncClient, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """签名图按「这份合同 + 这个 token」取：路由把合同 ID 和 token 一起交给平台，别的合同取不到。"""
    _employee, contract = await _archived(db_session)
    _other, other = await _archived(db_session)
    asked: list[tuple[str, str, str]] = []

    async def fake_png(db: AsyncSession, *, business_type: str, business_id: str, token: str) -> bytes:
        asked.append((business_type, business_id, token))
        if business_id != str(contract.id) or token != TOKEN:
            raise NotFoundException("签署记录", token)
        return PNG

    monkeypatch.setattr(signature, "get_signature_png", fake_png)
    try:
        res = await client.get(f"{API}/labor-contracts/{contract.id}/receipt/signatures/{TOKEN}")
        assert res.status_code == 200
        assert res.content == PNG and res.headers["content-type"] == "image/png"

        res = await client.get(f"{API}/labor-contracts/{other.id}/receipt/signatures/{TOKEN}")
        assert res.status_code == 404
        assert asked == [
            (receipt.BUSINESS_TYPE, str(contract.id), TOKEN),
            (receipt.BUSINESS_TYPE, str(other.id), TOKEN),
        ]
    finally:
        await fx.cleanup(db_session, [contract.id, other.id])
