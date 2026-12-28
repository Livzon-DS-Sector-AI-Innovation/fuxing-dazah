"""补开离职证明（docxtpl 模板 → PDF → 外部签字服务签署）— 业务规则测试。

覆盖：模板回填与转义、签字确认文案（系统配置 + 占位符）、核对表单预填（入职日期从员工档案兜底、
无敏感权限不给身份证号）、发起签署（条件、PDF 存档、台账回写、失败不留半截）、飞书发送签署链接
（发不出去只报错、不改状态）、签署情况回写（签字服务回调经平台钩子当场回写、随员工档案同步
只读本库回写一轮、出错不拖累同步）、接口权限与全链路。
外部签字服务、飞书发送与账号解析、LibreOffice 转换一律打桩，绝不外呼、不给真人发卡。
"""

import asyncio
import io
import re
import zipfile
from collections.abc import AsyncIterator
from datetime import UTC, date, datetime
from typing import Any, cast
from unittest.mock import AsyncMock

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.exceptions import AppException, NotFoundException
from app.main import app
from app.modules.hr import deps as hr_deps
from app.modules.hr.models import DepartureRecord, Employee
from app.modules.hr.offboarding import certificate, docx_pdf, receipt
from app.modules.hr.offboarding import settings as offboarding_settings
from app.platform.integrations.signature import client as signature_client
from app.platform.signature import public_api as signature
from app.platform.signature import service as platform_service
from app.platform.signature.models import SignatureRequest
from tests.modules.hr.conftest import _rand

# 夹具会把 initiate_signature 换成打桩；「失败不留半截」那个用例要走真实的那一个
_REAL_INITIATE = signature.initiate_signature
_REAL_LIST = signature.list_business_signatures


def _configure_callback_address(monkeypatch: pytest.MonkeyPatch) -> None:
    """真实的平台发起要求配好签字服务回调地址；用例不依赖 env，显式给一个。"""
    monkeypatch.setattr(get_settings(), "SIGNATURE_CALLBACK_BASE_URL", "http://dazah.test")

TOKEN = "tok-departure-1"
SIGN_URL = "http://sig.test/s/tok-departure-1?lk_mobile_jump_to_browser=true"
EXPIRES = datetime(2026, 12, 30, 10, 0, tzinfo=UTC)  # 北京时间 18:00
NOW = datetime(2026, 12, 23, 9, 0, tzinfo=UTC)
FAKE_PDF = b"%PDF-1.4 fake certificate for tests"
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16
ID_CARD = "350102199001011234"

FIELDS = certificate.CertificateFields(
    name="张梅梅", id_number=ID_CARD, entry_date=date(2019, 7, 15),
    department="人力资源部", position="薪酬绩效组",
    leave_date=date(2026, 12, 31), leave_reason="个人原因", issued_date=date(2026, 12, 23),
)


# ─── 打桩与造数据 ───


def _sig(token: str = TOKEN, *, status: str = "pending", signed: bool = False) -> signature.BusinessSignature:
    """一条假的签字发起记录（平台 public_api 的返回形态）。"""
    return signature.BusinessSignature(
        token=token, status=status, title=receipt.TITLE, signer_name="张梅梅", signer_id="100001",
        created_at=NOW, expires_at=EXPIRES,
        signed_at=NOW.replace(hour=11) if signed else None,
        opened_count=2 if status == "pending" else None,
        last_opened_at=NOW.replace(minute=30) if status == "pending" else None,
        device_check="matched" if signed else None, device_info={"deviceId": "d1"} if signed else None,
        has_signature=signed, sign_url=SIGN_URL,
    )


@pytest.fixture
def object_store(monkeypatch: pytest.MonkeyPatch) -> dict[str, bytes]:
    """对象存储换成内存字典：存进来的 PDF 在这里查。"""
    store: dict[str, bytes] = {}
    monkeypatch.setattr(receipt, "store_object", lambda module, key, data, *a, **kw: store.setdefault(key, data))
    monkeypatch.setattr(
        receipt, "read_object",
        lambda module, key: (store[key], "application/pdf") if key in store else None,
    )
    monkeypatch.setattr(receipt, "object_exists", lambda module, key: key in store)
    return store


@pytest.fixture
async def stubs(monkeypatch: pytest.MonkeyPatch, db_session: AsyncSession) -> dict[str, Any]:
    """PDF 转换、签字平台、飞书发卡、账号解析全部打桩。

    ``stubs["records"]`` 是这个人现有的签字记录；发起签署的打桩像真实流程一样往里加一条待签署。
    """
    async def initiate(*args: Any, **kwargs: Any) -> signature.SignatureInitiation:
        mocks["records"].append(_sig())
        return signature.SignatureInitiation(token=TOKEN, sign_url=SIGN_URL, expires_at=EXPIRES)

    mocks: dict[str, Any] = {
        "records": [],
        "pdf": AsyncMock(return_value=FAKE_PDF),
        "initiate": AsyncMock(side_effect=initiate),
        "list": AsyncMock(side_effect=lambda *args, **kwargs: list(mocks["records"])),
        "png": AsyncMock(return_value=PNG),
        "send_card": AsyncMock(return_value=True),
        "open_id": AsyncMock(return_value="ou_departure_employee"),
    }
    monkeypatch.setattr(certificate, "render_pdf", mocks["pdf"])
    monkeypatch.setattr(signature, "initiate_signature", mocks["initiate"])
    monkeypatch.setattr(signature, "list_business_signatures", mocks["list"])
    monkeypatch.setattr(signature, "get_signature_png", mocks["png"])
    monkeypatch.setattr(
        "app.platform.integrations.feishu.notification.send_user_card", mocks["send_card"],
    )
    monkeypatch.setattr(receipt, "_resolve_open_id", mocks["open_id"])
    return mocks


async def _departure(db: AsyncSession, *, entry_date: date | None = date(2019, 7, 15)) -> DepartureRecord:
    """落一条内容齐全的离职台账行（证明字段的来源；入职日期可缺）。"""
    rec = DepartureRecord(
        name="张梅梅", employee_number=_rand("ZM"), department=_rand("证明部"), position="薪酬绩效组",
        id_card=ID_CARD, livo_entry_date=entry_date, offboarding_date=date(2026, 12, 31),
        offboarding_type="个人原因",
    )
    db.add(rec)
    await db.flush()
    return rec


def _fields_in(**overrides: Any) -> dict[str, Any]:
    payload = {
        "name": "张梅梅", "id_number": ID_CARD, "entry_date": "2019-07-15",
        "department": "人力资源部", "position": "薪酬绩效组",
        "leave_date": "2026-12-31", "leave_reason": "个人原因", "issued_date": "2026-12-23",
    }
    return {**payload, **overrides}


# ─── 证明生成 ───


def test_render_docx_fills_template_without_leaking_the_sample() -> None:
    """模板回填：姓名、身份证号、日期（月日不补零，与原件写法一致）、离职原因都落到正文；
    模板里没有原件那个人的信息，也没有内嵌字体（子集字体留着会让新名字回退成别的字体）。"""
    data = certificate.render_docx(FIELDS)
    with zipfile.ZipFile(io.BytesIO(data)) as package:
        names = package.namelist()
        xml = package.read("word/document.xml").decode("utf-8")
        everything = b"".join(
            package.read(name) for name in names if name.endswith((".xml", ".rels"))
        ).decode("utf-8", "ignore")
    # Word 会把一句话拆成多个 run：先把各段文字拼起来，再抹掉排版空白，
    # 不用「按 </w:t> 换行」的办法，否则跨 run 的句子永远匹配不上。
    plain = "".join(re.findall(r"<w:t[^>]*>([^<]*)</w:t>", xml))
    flat = re.sub(r"\s+", "", plain)
    assert "张梅梅" in plain and ID_CARD in plain
    assert "2019年7月15日到我公司工作" in flat
    assert "从事人力资源部/薪酬绩效组工作。现因个人原因，于2026年12月31日正式解除劳动关系" in flat
    assert "2026年12月23日" in plain
    assert "{{" not in plain
    # 原件里的个人信息和内嵌字体都不能带进模板
    assert "刘天清" not in everything and "350305199912285619" not in everything
    assert not any(name.startswith("word/fonts/") for name in names)
    assert "docProps/thumbnail.wmf" not in names


def test_render_docx_escapes_xml_special_characters() -> None:
    """姓名 / 部门里有 & < 这类字符时转义后写入，生成的 docx 仍是合法 XML、打得开。"""
    fields = certificate.CertificateFields(
        name="A&B <测试>", id_number="123", entry_date=date(2020, 1, 1),
        department="研发<一部>", position="QA&QC", leave_date=date(2026, 1, 1),
        leave_reason="其他", issued_date=date(2026, 1, 2),
    )
    with zipfile.ZipFile(io.BytesIO(certificate.render_docx(fields))) as package:
        xml = package.read("word/document.xml").decode("utf-8")
    assert "A&amp;B &lt;测试&gt;" in xml and "研发&lt;一部&gt;" in xml
    assert "QA&amp;QC" in xml


def test_fontconfig_maps_template_fonts_to_bundled_ones() -> None:
    """转 PDF 用的 fontconfig 把模板点名的仿宋映射到随代码打包的思源宋体，并把 assets/fonts 交给 LibreOffice；
    不这样的话镜像里一个中文字体都没有，PDF 中文整段丢失。"""
    conf = docx_pdf.fontconfig_for_pdf()
    assert "<family>方正仿宋_GB2312</family><prefer><family>Noto Serif SC</family></prefer>" in conf
    assert "<family>方正公文仿宋</family><prefer><family>Noto Serif SC</family></prefer>" in conf
    fonts_dir = docx_pdf.bundled_fonts_dir()
    assert fonts_dir is not None and f"<dir>{fonts_dir}</dir>" in conf


@pytest.mark.skipif(docx_pdf.find_soffice() is None, reason="本机没装 LibreOffice")
async def test_render_pdf_through_libreoffice() -> None:
    """端到端转一份真 PDF（需要本机 LibreOffice）：是 PDF、一页、正文里有这个人的名字。"""
    import pymupdf

    pdf = await certificate.render_pdf(FIELDS)
    assert pdf.startswith(b"%PDF-")
    with pymupdf.open(stream=pdf, filetype="pdf") as doc:
        assert doc.page_count == 1
        assert "张梅梅" in doc[0].get_text() and ID_CARD in doc[0].get_text()


# ─── 签字确认文案与卡片 ───


def test_statement_text_replaces_placeholders_and_keeps_unknown_braces() -> None:
    """系统配置里的文案把 {姓名} {工号} {离职日期} 换成本人信息；写了别的花括号原样保留、不报错；
    没配、或配成空白，用缺省文案（没有工号写「—」）。"""
    text = offboarding_settings.statement_text(
        "本人{姓名}（{工号}）已于 {未知} 收到《解除劳动关系证明》（{离职日期}）。",
        name="张梅梅", employee_number="100001", leave_date="2026年12月31日",
    )
    assert text == "本人张梅梅（100001）已于 {未知} 收到《解除劳动关系证明》（2026年12月31日）。"
    default = offboarding_settings.statement_text(
        "   ", name="张梅梅", employee_number=None, leave_date="2026年12月31日",
    )
    assert default == offboarding_settings.DEFAULT_SIGN_STATEMENT.replace(
        "{姓名}", "张梅梅",
    ).replace("{工号}", "—").replace("{离职日期}", "2026年12月31日")
    assert "张梅梅" in default and "{" not in default  # 缺省文案的占位符也要换得掉
    # 发起时用的就是这个口径（没有工号的台账行）
    record = DepartureRecord(name="张梅梅", department="d", position="p")
    assert receipt.statement_text("", record, name=record.name, leave_date=date(2026, 12, 31)) == default


def test_employee_card_is_plain_text_with_link() -> None:
    """发给员工的卡片纯文字 + 签署链接，不带按钮；用北京时间写着链接的有效期。"""
    record = DepartureRecord(name="张梅梅", department="d", position="p")
    card = receipt.employee_card(record, sign_url=SIGN_URL, expires_at=EXPIRES)
    assert card["header"]["title"]["content"] == receipt.TITLE
    [element] = card["body"]["elements"]
    assert element["tag"] == "markdown"
    assert "张梅梅" in element["content"] and f"[打开签署页]({SIGN_URL})" in element["content"]
    assert "12 月 30 日 18:00 前有效" in element["content"]
    assert "action" not in str(card) and "button" not in str(card)


# ─── 核对表单预填 ───


async def test_prefill_comes_from_record_with_employee_fallback(db_session: AsyncSession) -> None:
    """核对表单预填：字段都从台账行带出；台账没有入职日期时用员工档案的入职日期（档案已被同步软删的也算）；
    都没有就留空让 HR 补；没有敏感信息权限时不给身份证号。"""
    number = _rand("FB")
    db_session.add(Employee(
        employee_number=number, name="张梅梅", department="证明部", position="薪酬绩效组",
        status="离职", hire_date=date(2018, 3, 1), is_deleted=True,  # 人离职后档案被同步软删
    ))
    record = await _departure(db_session, entry_date=None)
    record.employee_number = number
    await db_session.flush()

    fields = await receipt.prefill(db_session, record)
    assert fields["entry_date"] == "2018-03-01"
    assert fields["leave_reason"] == "个人原因" and fields["leave_date"] == "2026-12-31"
    assert fields["issued_date"] == date.today().isoformat()
    assert fields["id_number"] == ID_CARD
    assert (await receipt.prefill(db_session, record, include_id_number=False))["id_number"] is None

    record.employee_number = None
    await db_session.flush()
    assert (await receipt.prefill(db_session, record))["entry_date"] is None


# ─── 签署情况回写 ───


def test_apply_results_writes_status_back_to_record() -> None:
    """签字记录反映的情况回写到台账行：签了写签收时间和签收人；都在等签是待签署；都过期是已过期；
    签字服务这边一条记录都没有时，台账上的待签署是陈旧状态，改回只看开没开过证明；
    存量已签收的行不动。"""
    record = DepartureRecord(name="x", department="d", position="p")
    assert receipt.apply_results(record, [_sig(status="signed", signed=True)]) == "signed"
    assert record.cert_sign_status == "signed" and record.cert_signed_at is not None
    assert record.cert_sign_name == "张梅梅"
    assert receipt.apply_results(record, [_sig(status="expired")]) == "expired"
    assert record.cert_sign_status == "expired"
    assert receipt.apply_results(record, [_sig()]) == "pending"
    assert receipt.apply_results(record, []) == "none" and record.cert_sign_status is None

    legacy = DepartureRecord(name="x", department="d", position="p", cert_sign_status="signed")
    assert receipt.apply_results(legacy, []) == "signed" and legacy.cert_sign_status == "signed"


@pytest.mark.asyncio
async def test_revoked_signature_is_not_reported_as_expired(
    db_session: AsyncSession, stubs: dict[str, Any],
) -> None:
    """发起人撤销待签记录后：离职证明显示“已撤销”且仍可重新发起，不能写成“已过期”。"""
    record = await _departure(db_session)
    record.cert_issued_at = NOW
    stubs["records"] = [_sig(token="revoked", status="revoked")]

    state = await receipt.sign_state(db_session, record)

    assert (state["status"], state["status_label"]) == ("revoked", "已撤销")
    assert state["can_initiate"] is True
    assert (state["current"]["status"], state["current"]["status_label"]) == ("revoked", "已撤销")
    assert state["current"]["sign_url"] == ""
    assert record.cert_sign_status == "revoked"
    assert receipt.record_status(record) == "revoked"


# ─── 发起签署 ───


async def test_initiate_creates_signature_archives_pdf_and_writes_back(
    db_session: AsyncSession, stubs: dict[str, Any],
) -> None:
    """发起签署：用核对表单的字段生成 PDF 并发起签署（签署页 = 确认文案 + 这份证明）、PDF 存档、
    台账行回写开具时间与「待签署」；返回的签署情况里带着可复制的链接，并且不能再发一次。"""
    record = await _departure(db_session)

    state = await receipt.initiate(db_session, record_id=record.id, fields=FIELDS, user_id=None)

    call = stubs["initiate"].await_args
    assert call is not None
    assert call.kwargs["business_type"] == receipt.BUSINESS_TYPE
    assert call.kwargs["business_id"] == str(record.id)
    assert call.kwargs["signer_name"] == "张梅梅" and call.kwargs["signer_id"] == record.employee_number
    assert call.kwargs["title"] == f"离职证明签收 - 张梅梅（{record.employee_number}）"
    [statement, pdf] = call.kwargs["content"]
    assert statement["type"] == "markdown"
    # 签署页上的话 = 缺省文案换了占位符（没配文案时）
    assert statement["markdown"] == offboarding_settings.DEFAULT_SIGN_STATEMENT.replace(
        "{姓名}", "张梅梅",
    ).replace("{工号}", record.employee_number).replace("{离职日期}", "2026年12月31日")
    assert pdf["type"] == "pdf" and pdf["data"] and pdf["filename"] == "解除劳动关系证明_张梅梅.pdf"

    assert receipt.read_pdf(record, TOKEN) == FAKE_PDF
    assert record.cert_issued_at is not None and record.cert_sign_status == "pending"
    assert record.cert_sign_channel == receipt.CHANNEL_ONLINE
    assert state["status"] == "pending" and state["can_initiate"] is False
    assert "等员工签署" in state["blocked_reason"]
    assert state["current"]["sign_url"] == SIGN_URL and state["current"]["has_pdf"] is True

    with pytest.raises(AppException, match="等员工签署"):
        await receipt.initiate(db_session, record_id=record.id, fields=FIELDS, user_id=None)
    assert stubs["initiate"].await_count == 1


async def test_initiate_is_blocked_when_signed_and_reopens_after_expiry(
    db_session: AsyncSession, stubs: dict[str, Any],
) -> None:
    """员工已签收就不能再发起（也不会开新的签署）；链接过期没签成的可以重新发起，开具时间跟着更新。"""
    record = await _departure(db_session)
    stubs["records"].append(_sig(status="signed", signed=True))
    with pytest.raises(AppException, match="员工已签收"):
        await receipt.initiate(db_session, record_id=record.id, fields=FIELDS, user_id=None)
    assert stubs["initiate"].await_count == 0 and record.cert_issued_at is None

    stubs["records"] = [_sig(token="old", status="expired")]
    old_issued = datetime(2026, 11, 1, tzinfo=UTC)
    record.cert_issued_at, record.cert_sign_status = old_issued, "expired"
    state = await receipt.initiate(db_session, record_id=record.id, fields=FIELDS, user_id=None)
    assert state["status"] == "pending" and state["current"]["token"] == TOKEN
    assert record.cert_issued_at > old_issued and record.cert_sign_status == "pending"
    assert {item["token"] for item in state["history"]} == {TOKEN, "old"}


async def test_initiate_leaves_nothing_behind_on_failure(
    db_session: AsyncSession, stubs: dict[str, Any], monkeypatch: pytest.MonkeyPatch,
) -> None:
    """PDF 转不出来：什么都不发生。签字服务已受理、但证明文件没存下来：本地签字记录随保存点回滚、
    台账行不变——不留「待签署」却拿不出证明的半截状态。"""
    record = await _departure(db_session)

    monkeypatch.setattr(
        certificate, "render_pdf",
        AsyncMock(side_effect=AppException(status_code=503, message="转换失败")),
    )
    with pytest.raises(AppException, match="转换失败"):
        await receipt.initiate(db_session, record_id=record.id, fields=FIELDS, user_id=None)
    assert stubs["initiate"].await_count == 0 and record.cert_issued_at is None
    monkeypatch.setattr(certificate, "render_pdf", AsyncMock(return_value=FAKE_PDF))

    # 走真实的平台发起：HTTP 客户端打桩成「服务已受理」，存档一步失败
    monkeypatch.setattr(signature, "initiate_signature", _REAL_INITIATE)
    _configure_callback_address(monkeypatch)
    monkeypatch.setattr(
        signature_client, "create_signature_request",
        AsyncMock(return_value=signature_client.SignatureCreated(
            token="tok-accepted", url=SIGN_URL, status="pending", createdAt=NOW, expiresAt=EXPIRES,
        )),
    )
    def _disk_full(*args: Any, **kwargs: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(receipt, "store_object", _disk_full)
    with pytest.raises(OSError, match="disk full"):
        await receipt.initiate(db_session, record_id=record.id, fields=FIELDS, user_id=None)
    assert record.cert_issued_at is None and record.cert_sign_status is None
    # 只数这条台账行的签字记录：共享库里还有别的业务（合同签收）的记录
    assert (await db_session.execute(
        select(func.count()).select_from(SignatureRequest).where(
            SignatureRequest.business_type == receipt.BUSINESS_TYPE,
            SignatureRequest.business_id == str(record.id),
        )
    )).scalar_one() == 0


async def test_concurrent_initiate_serialized_by_row_lock(
    monkeypatch: pytest.MonkeyPatch, stubs: dict[str, Any],
) -> None:
    """两个会话同时对同一台账行发起签署：行锁让后到者先等先到者提交，最后只创建一条待签记录。"""
    from sqlalchemy import delete, func, select

    from app.platform.signature.models import SignatureRequest
    from tests.conftest import _test_session_factory

    created: list[str] = []

    async def create_signature_request(**kwargs: Any) -> signature_client.SignatureCreated:
        token = f"tok-concurrent-{len(created) + 1}"
        created.append(token)
        return signature_client.SignatureCreated(
            token=token, url=f"{SIGN_URL}?{token}", status="pending",
            createdAt=NOW, expiresAt=EXPIRES,
        )

    monkeypatch.setattr(signature, "initiate_signature", _REAL_INITIATE)
    monkeypatch.setattr(signature, "list_business_signatures", _REAL_LIST)
    _configure_callback_address(monkeypatch)
    monkeypatch.setattr(signature_client, "create_signature_request", create_signature_request)
    monkeypatch.setattr(signature_client, "get_signature_request", AsyncMock(return_value=None))

    async with _test_session_factory() as setup:
        record = await _departure(setup)
        record_id = record.id
        await setup.commit()
    try:
        async with _test_session_factory() as first, _test_session_factory() as second:
            first_state = await receipt.initiate(
                first, record_id=record_id, fields=FIELDS, user_id=None,
            )
            assert first_state["status"] == "pending" and created
            second_task = asyncio.create_task(receipt.initiate(
                second, record_id=record_id, fields=FIELDS, user_id=None,
            ))
            await asyncio.sleep(0.2)
            assert not second_task.done()
            await first.commit()  # 先到者提交，行锁释放
            with pytest.raises(AppException, match="等员工签署"):
                await asyncio.wait_for(second_task, timeout=5)
            await second.rollback()
        async with _test_session_factory() as check:
            count = (await check.execute(
                select(func.count()).select_from(SignatureRequest).where(
                    SignatureRequest.business_type == receipt.BUSINESS_TYPE,
                    SignatureRequest.business_id == str(record_id),
                )
            )).scalar_one()
        assert count == 1 and len(created) == 1
    finally:
        async with _test_session_factory() as cleanup:
            await cleanup.execute(delete(SignatureRequest).where(
                SignatureRequest.business_type == receipt.BUSINESS_TYPE,
                SignatureRequest.business_id == str(record_id),
            ))
            await cleanup.execute(delete(DepartureRecord).where(DepartureRecord.id == record_id))
            await cleanup.commit()


# ─── 飞书发送 ───


async def test_send_delivers_link_by_feishu_card(db_session: AsyncSession, stubs: dict[str, Any]) -> None:
    """飞书发送：给员工本人发一张带签署链接的卡片（按工号解析出的飞书账号）。"""
    record = await _departure(db_session)
    stubs["records"].append(_sig())
    record.cert_sign_status = "pending"

    state = await receipt.send(db_session, record=record, token=TOKEN, user_id=None)

    stubs["open_id"].assert_awaited_once_with(db_session, record)
    stubs["send_card"].assert_awaited_once()
    assert stubs["send_card"].await_args.args[0] == "ou_departure_employee"
    assert SIGN_URL in str(stubs["send_card"].await_args.kwargs["card"])
    assert state["status"] == "pending"


async def test_send_failures_change_nothing(db_session: AsyncSession, stubs: dict[str, Any]) -> None:
    """发不出去只报错、不改状态：员工没有飞书账号（离职后注销）提示改用复制链接；
    卡片发送失败同样；链接已签收 / 已过期不能再发；不是这个人的签署记录按不存在处理。"""
    record = await _departure(db_session)
    stubs["records"].append(_sig())
    record.cert_sign_status = "pending"

    stubs["open_id"].return_value = None
    with pytest.raises(AppException, match="没找到员工的飞书账号"):
        await receipt.send(db_session, record=record, token=TOKEN, user_id=None)
    assert stubs["send_card"].await_count == 0

    stubs["open_id"].return_value = "ou_departure_employee"
    stubs["send_card"].return_value = False
    with pytest.raises(AppException, match="请复制签署链接"):
        await receipt.send(db_session, record=record, token=TOKEN, user_id=None)
    stubs["send_card"].side_effect = RuntimeError("boom")
    with pytest.raises(AppException, match="请复制签署链接"):
        await receipt.send(db_session, record=record, token=TOKEN, user_id=None)
    assert record.cert_sign_status == "pending"

    stubs["records"] = [_sig(status="signed", signed=True)]
    with pytest.raises(AppException, match="已失效"):
        await receipt.send(db_session, record=record, token=TOKEN, user_id=None)
    with pytest.raises(NotFoundException):
        await receipt.send(db_session, record=record, token="not-mine", user_id=None)


async def test_sign_state_refreshes_pending_record(db_session: AsyncSession, stubs: dict[str, Any]) -> None:
    """打开补开证明抽屉：这一条向签字服务刷新，员工已签的当场变成已签收并回写；签名图按这条记录取。"""
    record = await _departure(db_session)
    record.cert_sign_status, record.cert_issued_at = "pending", NOW
    stubs["records"].append(_sig(status="signed", signed=True))

    state = await receipt.sign_state(db_session, record)
    assert state["status"] == "signed" and state["current"]["has_signature"] is True
    assert state["current"]["sign_url"] == ""  # 签完的链接不再给
    assert record.cert_sign_status == "signed" and record.cert_sign_name == "张梅梅"
    assert await receipt.signature_png(db_session, record, TOKEN) == PNG
    with pytest.raises(NotFoundException):
        await receipt.ensure_signature(db_session, record, "not-mine")


# ─── 签署情况回写：签字服务回调 / 随员工档案同步 ───


async def test_callback_write_back_hook_updates_ledger_row(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """签字服务回调落库后平台调离职证明登记的回写钩子：员工签了，台账行当场变「已签收」
    并写上签署时间和姓名——不用等有人打开抽屉，也不靠每日同步。"""
    record = await _departure(db_session)
    record.cert_sign_status, record.cert_issued_at, record.cert_sign_channel = "pending", NOW, "online"
    request = SignatureRequest(
        business_type=receipt.BUSINESS_TYPE, business_id=str(record.id),
        title=receipt.signature_title(record, "张梅梅"), signer_name="张梅梅",
        signer_id=record.employee_number, token=_rand("tok"), callback_key=_rand("cb"),
        sign_url=SIGN_URL, status="pending", expires_at=EXPIRES, created_by=None,
    )
    db_session.add(request)
    await db_session.flush()
    monkeypatch.setattr(signature_client, "get_signature_request", AsyncMock(return_value=signature_client.SignatureStatus.model_validate({
        "token": request.token, "status": "signed", "signedAt": "2026-12-23T03:00:00.000Z",
        "deviceCheck": "matched", "signature": {"png": "aWNn", "width": 600, "height": 200},
    })))

    result = await platform_service.handle_callback(db_session, key=request.callback_key)  # type: ignore[arg-type]
    await platform_service.finish_callback(db_session, result)  # 生产里这两步之间由路由提交

    assert record.cert_sign_status == "signed" and record.cert_sign_channel == "online"
    assert record.cert_signed_at == datetime(2026, 12, 23, 3, 0, tzinfo=UTC)
    assert record.cert_sign_name == "张梅梅"
    assert request.status == "signed" and request.signature_png == "aWNn"


async def test_refresh_open_records_reads_local_records_only(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """随员工档案同步跑的那轮回写只读本库、不向签字服务查询：签了的行变已签收，还在等签的
    和没发起过的行不碰。过期没有回调，台账里的「待签署 → 已过期」靠它翻过来。"""
    signed = await _departure(db_session)
    waiting = await _departure(db_session)
    untouched = await _departure(db_session)  # 没发起过：不该被碰
    for rec in (signed, waiting):
        rec.cert_sign_status, rec.cert_issued_at = "pending", NOW
    await db_session.flush()
    # 回写函数最后会提交；用例里换成 flush，teardown 统一回滚，不给共享库留数据
    monkeypatch.setattr(db_session, "commit", db_session.flush)

    calls: list[dict[str, Any]] = []

    async def list_signatures(*args: Any, **kwargs: Any) -> list[signature.BusinessSignature]:
        calls.append(kwargs)
        if kwargs["business_id"] == str(signed.id):
            return [_sig(status="signed", signed=True)]  # 这个人已经签了
        # 还在等签的行、以及共享库里别的待签署行（一律当作仍在等签）：不变
        return [_sig()] if kwargs["business_id"] in (str(waiting.id), str(untouched.id)) else []

    monkeypatch.setattr(signature, "list_business_signatures", list_signatures)
    remote_get = AsyncMock()
    monkeypatch.setattr(signature_client, "get_signature_request", remote_get)

    changed = await receipt.refresh_open_records(db_session)

    assert changed == 1
    assert signed.cert_sign_status == "signed" and signed.cert_sign_name == "张梅梅"
    assert waiting.cert_sign_status == "pending" and untouched.cert_sign_status is None
    # 每一行的查询都是只读本库的，签字服务一次都没被问
    assert calls and all(kwargs.get("refresh") is False for kwargs in calls)
    remote_get.assert_not_awaited()


async def test_refresh_best_effort_never_breaks_employee_sync(monkeypatch: pytest.MonkeyPatch) -> None:
    """挂在飞书同步后面的那一轮刷新：签字服务出错只回滚、记日志并返回 0，
    不能让员工档案同步跟着失败；正常时原样返回变化的行数。"""
    events: list[str] = []

    class _Session:
        async def rollback(self) -> None:
            events.append("rollback")

    db = cast(AsyncSession, _Session())
    monkeypatch.setattr(receipt, "refresh_open_records", AsyncMock(side_effect=RuntimeError("签字服务不可用")))

    assert await receipt.refresh_open_records_best_effort(db) == 0
    assert events == ["rollback"]  # 出错回滚了，异常没有冒出来

    monkeypatch.setattr(receipt, "refresh_open_records", AsyncMock(return_value=3))
    assert await receipt.refresh_open_records_best_effort(db) == 3
    assert events == ["rollback"]  # 正常那一轮不动事务


# ─── 接口层 ───


@pytest.fixture
async def sensitive_client(client: AsyncClient) -> AsyncIterator[AsyncClient]:
    """有敏感信息权限的测试客户端（证明带完整身份证号，相关接口要这个权限）。"""
    async def _yes() -> bool:
        return True

    app.dependency_overrides[hr_deps.check_sensitive_permission] = _yes
    try:
        yield client
    finally:
        app.dependency_overrides.pop(hr_deps.check_sensitive_permission, None)


async def test_api_without_sensitive_permission_hides_id_and_refuses_generation(
    client: AsyncClient, db_session: AsyncSession, stubs: dict[str, Any],
) -> None:
    """没有敏感信息权限：预填里不给身份证号和签署链接，预览 / 发起 / 下载证明 / 看签名图一律 403。"""
    record = await _departure(db_session)
    base = f"/api/v1/hr/departure-records/{record.id}/certificate"

    shown = (await client.get(base)).json()["data"]
    assert shown["fields"]["id_number"] is None and shown["can_view_detail"] is False
    assert shown["sign_state"]["status"] == "none"
    preview = await client.post(f"{base}/preview", json=_fields_in())
    assert preview.status_code == 403 and "敏感信息" in preview.text
    assert (await client.post(f"{base}/signatures", json=_fields_in())).status_code == 403
    assert (await client.get(f"{base}/signatures/{TOKEN}/pdf")).status_code == 403
    assert (await client.get(f"{base}/signatures/{TOKEN}/signature.png")).status_code == 403

    # 链接打开就是带完整身份证号的证明：等签中也不给链接，只给状态
    stubs["records"].append(_sig())
    record.cert_sign_status = "pending"
    state = (await client.get(base)).json()["data"]["sign_state"]
    assert state["status"] == "pending" and state["current"]["sign_url"] == ""


async def test_api_certificate_end_to_end(
    sensitive_client: AsyncClient, db_session: AsyncSession, stubs: dict[str, Any],
) -> None:
    """补开证明全链路：预填 → 预览 PDF → 发起签署（创建链接）→ 飞书发送 → 看签名图 / 下载证明；
    记录不存在 404；字段缺必填 422。"""
    record = await _departure(db_session)
    base = f"/api/v1/hr/departure-records/{record.id}/certificate"
    client = sensitive_client

    shown = (await client.get(base)).json()["data"]
    assert shown["fields"]["name"] == "张梅梅" and shown["fields"]["id_number"] == ID_CARD
    assert shown["fields"]["entry_date"] == "2019-07-15" and shown["can_view_detail"] is True
    assert shown["sign_state"] == {
        "status": "none", "status_label": "未开具", "can_initiate": True,
        "blocked_reason": None, "current": None, "history": [],
    }

    preview = await client.post(f"{base}/preview", json=_fields_in())
    assert preview.status_code == 200 and preview.content == FAKE_PDF
    assert preview.headers["content-type"] == "application/pdf"
    assert "inline" in preview.headers["content-disposition"]

    invalid = await client.post(f"{base}/signatures", json=_fields_in(entry_date=None))
    assert invalid.status_code == 422  # 入职日期缺了必须让 HR 补，不带着空位生成

    created = await client.post(f"{base}/signatures", json=_fields_in())
    assert created.status_code == 200, created.text
    state = created.json()["data"]
    assert state["status"] == "pending" and state["current"]["sign_url"] == SIGN_URL
    assert record.cert_sign_status == "pending" and record.cert_issued_at is not None

    sent = await client.post(f"{base}/signatures/{TOKEN}/send")
    assert sent.status_code == 200, sent.text
    assert "已通过飞书发送" in sent.json()["message"]

    image = await client.get(f"{base}/signatures/{TOKEN}/signature.png")
    assert image.status_code == 200 and image.content == PNG
    pdf = await client.get(f"{base}/signatures/{TOKEN}/pdf")
    assert pdf.status_code == 200 and pdf.content == FAKE_PDF
    assert "inline" in pdf.headers["content-disposition"]  # 新标签页直接看，不强制下载

    assert (await client.get(f"{base}/signatures/nope/pdf")).status_code == 404
    missing = await client.get("/api/v1/hr/departure-records/00000000-0000-0000-0000-000000000000/certificate")
    assert missing.status_code == 404


async def test_api_send_reports_why_feishu_delivery_failed(
    sensitive_client: AsyncClient, db_session: AsyncSession, stubs: dict[str, Any],
) -> None:
    """员工账号已注销发不出去：接口把原因和出路（复制链接）告诉 HR，状态不变。"""
    record = await _departure(db_session)
    stubs["records"].append(_sig())
    record.cert_sign_status = "pending"
    stubs["open_id"].return_value = None

    sent = await sensitive_client.post(
        f"/api/v1/hr/departure-records/{record.id}/certificate/signatures/{TOKEN}/send",
    )
    assert sent.status_code == 400 and "复制签署链接" in sent.text
    assert record.cert_sign_status == "pending"
