"""HR MCP 工具（员工本人证件查询，配合 dazah-agent 飞书机器人）。

一线工人没有平台账号，身份以飞书 open_id（员工信息表「员工账号」列同步）为准。
覆盖的业务规则：
- 按 open_id 找不到对应员工档案 → 工具返回错误结果而非抛异常（机器人可直接回文案）
- list_my_certificates：只列本人当前版本的在档证件；证件号输出脱敏；
  对照应交清单给出「待补交」提示；应交清单配置是全局的，测试内用回滚事务收窄
- get_my_certificate_file：只能取本人名下证件（他人证件越权请求被拒绝）；
  原件以 base64 返回（机器人侧转图片/文件）；对象存储缺文件时给出可读提示；
  本人调阅写审计日志（user_id 为空 = Agent 通道）
对象存储全程 mock，绝不真实读写 MinIO。
"""

import base64
from datetime import date
from typing import Any
from uuid import uuid4

import pytest
from fastmcp.tools.base import ToolResult
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.hr import mcp_tools
from app.modules.hr.models import CertificateRequirement, Employee, EmployeeCertificate
from app.platform.audit.models import AuditLog
from app.platform.mcp.deps import reset_context, set_context
from tests.modules.hr.conftest import _rand

PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16


async def _employee_with_open_id(db_session: AsyncSession, open_id: str, name: str) -> Employee:
    """造一个绑定了飞书 open_id 的在职员工（6 位工号，不与真实 9 位工号相撞）。"""
    employee = Employee(
        employee_number=str(820000 + uuid4().int % 89999),
        name=name,
        department=f"证件机器人部{_rand()}",
        position="操作工",
        status="在职",
        hire_date=date.today(),
        feishu_open_id=open_id,
    )
    db_session.add(employee)
    await db_session.flush()
    return employee


def _cert(employee: Employee, *, category: str, **kw: Any) -> EmployeeCertificate:
    """该员工名下的一份当前版本证件。"""
    values = dict(
        employee_id=employee.id,
        category=category,
        certificate_name=kw.pop("certificate_name", "测试证件"),
        certificate_no=kw.pop("certificate_no", None),
        storage_key=kw.pop("storage_key", f"certificates/{_rand()}"),
        filename=kw.pop("filename", "证件.png"),
        content_type=kw.pop("content_type", "image/png"),
        size=kw.pop("size", len(PNG_BYTES)),
    )
    values.update(kw)
    return EmployeeCertificate(**values)


def _text(result: ToolResult) -> str:
    """ToolResult 的纯文本部分（机器人回给工人的文案）。"""
    return "".join(getattr(b, "text", "") for b in result.content)


async def test_list_certificates_unknown_open_id_is_tool_error(db_session: AsyncSession) -> None:
    """未同步「员工账号」的飞书用户查询证件：工具返回错误结果并给出同步引导，不抛异常。"""
    token = set_context(db_session)
    try:
        result = await mcp_tools.list_my_certificates(open_id="ou_nobody_here")
    finally:
        reset_context(*token)

    assert result.is_error
    assert "未在员工档案中找到" in _text(result)
    assert result.structured_content == {"error": _text(result)}


async def test_list_my_certificates_masks_numbers_and_lists_missing(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """证件清单：只列本人当前版本、证件号脱敏；对照应交清单给出「待补交」提示。

    应交清单是全局配置：事务内先软删存量再放一条测试配置，断言才不受共享库影响。
    """
    employee = await _employee_with_open_id(db_session, "ou_worker_list", "机器人甲")
    db_session.add_all([
        _cert(employee, category="health", certificate_no="350111001",
              expiry_date=date.today()),
        _cert(employee, category="id_card", certificate_no="440104199001011234",
              is_permanent=True),
    ])
    # 软删全局应交配置，换成「只要求毕业证」——健康证/身份证成了多余项，毕业证是缺件
    await db_session.execute(update(CertificateRequirement).values(is_deleted=True))
    db_session.add(CertificateRequirement(
        category=EmployeeCertificate.CATEGORY_GRADUATION,
        applies_to=CertificateRequirement.APPLIES_ALL,
    ))
    await db_session.flush()

    token = set_context(db_session)
    try:
        result = await mcp_tools.list_my_certificates(open_id="ou_worker_list")
    finally:
        reset_context(*token)

    assert not result.is_error
    data = result.structured_content
    assert data is not None  # 成功结果必带结构化数据
    assert data["employee_name"] == "机器人甲"
    assert data["missing_categories"] == ["graduation"]

    by_category = {c["category"]: c for c in data["certificates"]}
    # 证件号脱敏：长号保留首尾各 2 位，中间全部遮住
    assert by_category["health"]["certificate_no"] == "35" + "*" * 5 + "01"
    assert by_category["id_card"]["certificate_no"] == "44" + "*" * 14 + "34"
    # 只列当前版本，且序列化不含存储路径（原件须走 get_my_certificate_file）
    assert all(c["is_current"] for c in data["certificates"])
    assert all("storage_key" not in c for c in data["certificates"])

    text = _text(result)
    assert "机器人甲 的证件档案" in text
    assert "待补交" in text and "学历证" in text


async def test_get_my_certificate_file_returns_base64_and_audits(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """本人证件原件：base64 返回（机器人转图片用），并留「本人调阅」审计日志。"""
    employee = await _employee_with_open_id(db_session, "ou_worker_file", "机器人乙")
    cert = _cert(employee, category="health", filename="健康证.png")
    db_session.add(cert)
    await db_session.flush()

    def fake_read_object(module: str, key: str) -> tuple[bytes, str]:
        assert module == "hr" and key == cert.storage_key
        return PNG_BYTES, "image/png"

    monkeypatch.setattr(mcp_tools, "read_object", fake_read_object)

    token = set_context(db_session)
    try:
        result = await mcp_tools.get_my_certificate_file(
            open_id="ou_worker_file", certificate_id=str(cert.id),
        )
    finally:
        reset_context(*token)

    assert not result.is_error
    data = result.structured_content
    assert data is not None  # 成功结果必带结构化数据
    assert data["filename"] == "健康证.png"
    assert data["content_type"] == "image/png"
    assert data["size"] == len(PNG_BYTES)
    assert base64.b64decode(data["data_base64"]) == PNG_BYTES
    assert "健康证" in _text(result)

    audit = (await db_session.execute(
        select(AuditLog).where(
            AuditLog.action == "certificate_view_self",
            AuditLog.resource_id == cert.id,
        )
    )).scalar_one()
    assert audit.user_id is None  # Agent 通道没有平台用户
    assert audit.extra is not None  # 调阅审计必带 extra 明细
    assert audit.extra["employee_id"] == str(employee.id)
    assert audit.extra["channel"] == "mcp_self"


async def test_get_my_certificate_file_rejects_other_employee_cert(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """越权：拿别人的证件 ID 调原件 → 工具错误结果「不属于本人」，对象存储不被访问。"""
    owner = await _employee_with_open_id(db_session, "ou_owner", "证件主人")
    stranger = await _employee_with_open_id(db_session, "ou_stranger", "机器人丙")
    cert = _cert(owner, category="id_card")
    db_session.add_all([cert, stranger])
    await db_session.flush()

    def _fail_read(module: str, key: str) -> tuple[bytes, str]:
        raise AssertionError("越权请求不应触达对象存储")

    monkeypatch.setattr(mcp_tools, "read_object", _fail_read)

    token = set_context(db_session)
    try:
        result = await mcp_tools.get_my_certificate_file(
            open_id="ou_stranger", certificate_id=str(cert.id),
        )
    finally:
        reset_context(*token)

    assert result.is_error
    assert "不属于本人" in _text(result)
    assert result.structured_content == {"error": "not_found_or_forbidden"}
    assert (await db_session.execute(
        select(AuditLog).where(AuditLog.resource_id == cert.id)
    )).scalar_one_or_none() is None  # 拒绝的调阅不留成功审计


async def test_get_my_certificate_file_missing_object_hint(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """对象存储里原件已丢失（如换存储后未迁移）：返回可读提示而不是 500 或空字节。"""
    employee = await _employee_with_open_id(db_session, "ou_worker_lost", "机器人丁")
    cert = _cert(employee, category="other")
    db_session.add(cert)
    await db_session.flush()

    monkeypatch.setattr(mcp_tools, "read_object", lambda module, key: None)

    token = set_context(db_session)
    try:
        result = await mcp_tools.get_my_certificate_file(
            open_id="ou_worker_lost", certificate_id=str(cert.id),
        )
    finally:
        reset_context(*token)

    assert result.is_error
    assert "文件缺失" in _text(result)
    assert result.structured_content == {"error": "file_missing"}


async def test_get_my_certificate_file_bad_uuid_is_tool_error(db_session: AsyncSession) -> None:
    """证件 ID 不是合法 UUID（机器人转述出错）→ 工具错误结果，不抛异常炸会话。"""
    employee = await _employee_with_open_id(db_session, "ou_worker_badid", "机器人戊")
    db_session.add(employee)
    await db_session.flush()

    token = set_context(db_session)
    try:
        result = await mcp_tools.get_my_certificate_file(
            open_id="ou_worker_badid", certificate_id="not-a-uuid",
        )
    finally:
        reset_context(*token)

    assert result.is_error
    assert _text(result)  # 有可回给机器人的文案
