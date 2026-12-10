"""邮件发送传输分支（app/modules/hr/mail_service.py::send_email）— 业务规则测试。

覆盖：465 端口走 SMTP_SSL（不再 STARTTLS）、其它端口走 SMTP+STARTTLS、配置了账号
密码才登录、附件（含中文名）随正文一起发出且文件名可读回、发送失败包装成带原因的
RuntimeError、关闭连接失败不掩盖原始错误。

smtplib 全部 mock，绝不真实发信；SMTP 配置打桩（配置读取本身见 test_mail_service.py）。
"""

import smtplib
from email import message_from_string
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.modules.hr.mail_service import send_email


def _config(port: int, *, user: str = "hr@company.cn", password: str = "secret") -> dict[str, str]:
    return {
        "smtp_host": "smtp.company.cn", "smtp_port": str(port),
        "smtp_user": user, "smtp_password": password, "smtp_from": "hr@company.cn",
    }


def _patch_transport(
    monkeypatch: pytest.MonkeyPatch, cfg: dict[str, str],
) -> tuple[MagicMock, MagicMock]:
    """打桩 SMTP 配置与 smtplib：返回 (SMTP_SSL 构造 mock, SMTP 构造 mock)。"""
    ssl_cls, tls_cls = MagicMock(), MagicMock()
    monkeypatch.setattr(smtplib, "SMTP_SSL", ssl_cls)
    monkeypatch.setattr(smtplib, "SMTP", tls_cls)
    monkeypatch.setattr(
        "app.modules.hr.mail_service._read_smtp_config",
        AsyncMock(return_value=cfg),
    )
    return ssl_cls, tls_cls


@pytest.mark.asyncio
async def test_port_465_uses_ssl_without_starttls(monkeypatch: pytest.MonkeyPatch) -> None:
    """465 端口（隐式 SSL）：走 SMTP_SSL 且不再 STARTTLS；账号密码都配了才登录。"""
    ssl_cls, tls_cls = _patch_transport(monkeypatch, _config(465))

    assert await send_email(to="emp@example.com", subject="离职证明", html_body="<p>请查收</p>") is True

    tls_cls.assert_not_called()  # 非 465 的通道完全不用
    ssl_cls.assert_called_once_with("smtp.company.cn", 465, timeout=30)
    server = ssl_cls.return_value
    server.starttls.assert_not_called()  # SSL 直连：再升级是错的
    server.login.assert_called_once_with("hr@company.cn", "secret")
    args = server.sendmail.call_args.args
    assert args[0] == "hr@company.cn" and args[1] == ["emp@example.com"]
    server.quit.assert_called_once()


@pytest.mark.asyncio
async def test_other_ports_use_starttls(monkeypatch: pytest.MonkeyPatch) -> None:
    """非 465 端口（如 587）：明文连接后升级 STARTTLS，再登录发信。"""
    ssl_cls, tls_cls = _patch_transport(monkeypatch, _config(587))

    assert await send_email(to="emp@example.com", subject="体检通知", html_body="<p>ok</p>") is True

    ssl_cls.assert_not_called()
    tls_cls.assert_called_once_with("smtp.company.cn", 587, timeout=30)
    server = tls_cls.return_value
    server.starttls.assert_called_once()
    server.login.assert_called_once_with("hr@company.cn", "secret")
    server.quit.assert_called_once()

    tls_cls.assert_called_once_with("smtp.company.cn", 587, timeout=30)
    server = tls_cls.return_value
    server.starttls.assert_called_once()
    server.login.assert_called_once_with("hr@company.cn", "secret")
    server.quit.assert_called_once()


@pytest.mark.asyncio
async def test_no_credentials_skips_login(monkeypatch: pytest.MonkeyPatch) -> None:
    """SMTP 没配账号密码（匿名中转）：不调用登录，邮件照发。"""
    ssl_cls, _tls_cls = _patch_transport(monkeypatch, _config(465, user="", password=""))

    assert await send_email(to="emp@example.com", subject="通知", html_body="<p>ok</p>") is True

    ssl_cls.return_value.login.assert_not_called()


@pytest.mark.asyncio
async def test_attachments_travel_with_readable_filenames(monkeypatch: pytest.MonkeyPatch) -> None:
    """附件（含中文文件名）随正文一起发出：收到的 MIME 可解析出附件名与内容。"""
    ssl_cls, _tls_cls = _patch_transport(monkeypatch, _config(465))
    report = b"%PDF-1.4 fake contract"

    await send_email(
        to="emp@example.com", subject="离职证明", html_body="<p>请查收附件</p>",
        attachments=[("离职证明.pdf", report), ("签收单.pdf", b"PNGDATA")],
    )

    raw = ssl_cls.return_value.sendmail.call_args.args[2]
    msg = message_from_string(raw)
    payloads = [part for part in msg.walk() if part.get_content_disposition() == "attachment"]
    assert [part.get_filename() for part in payloads] == ["离职证明.pdf", "签收单.pdf"]  # 中文名可读回
    assert payloads[0].get_payload(decode=True) == report


@pytest.mark.asyncio
async def test_send_failure_wrapped_as_runtime_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """SMTP 发送失败（拒信/网络断）：包装成带原始原因的 RuntimeError，不裸抛 smtplib 异常。"""
    ssl_cls, _tls_cls = _patch_transport(monkeypatch, _config(465))
    # typeshed 按协议规定拒信载荷的响应文本为 bytes
    ssl_cls.return_value.sendmail.side_effect = smtplib.SMTPRecipientsRefused(
        {"emp@example.com": (550, b"no such user")},
    )

    with pytest.raises(RuntimeError, match="邮件发送失败.*550"):
        await send_email(to="emp@example.com", subject="x", html_body="y")


@pytest.mark.asyncio
async def test_quit_failure_does_not_mask_original_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """关闭连接失败只记日志：不掩盖真正的发送异常（错误信息仍是发送失败的原因）。"""
    ssl_cls, _tls_cls = _patch_transport(monkeypatch, _config(465))
    ssl_cls.return_value.sendmail.side_effect = smtplib.SMTPException("connection reset")
    ssl_cls.return_value.quit.side_effect = RuntimeError("quit failed too")

    with pytest.raises(RuntimeError, match="connection reset"):
        await send_email(to="emp@example.com", subject="x", html_body="y")
