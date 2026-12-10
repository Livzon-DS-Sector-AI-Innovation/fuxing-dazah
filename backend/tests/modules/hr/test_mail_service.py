"""邮件服务测试：SMTP 配置读取 + 未配置时的失败路径（传输分支见 test_mail_send.py）"""

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.hr.mail_service import _read_smtp_config, send_email
from tests.modules.hr.conftest import _rand


class TestSmtpConfig:
    @pytest.mark.asyncio
    async def test_read_empty_config_returns_dict(self, db_session: AsyncSession) -> None:
        """配置读取只收 smtp_ 前缀的键：种下两条 smtp_* 设置后原样读回键值，无关键不混入。"""
        from app.modules.hr.models import SystemSetting

        host_key = f"smtp_host_{_rand()}"
        port_key = f"smtp_port_{_rand()}"
        db_session.add_all([
            SystemSetting(key=host_key, value="smtp.example.com"),
            SystemSetting(key=port_key, value="465"),
            SystemSetting(key=f"ldap_{_rand()}", value="不该被当成邮件配置"),
        ])
        await db_session.flush()

        cfg = await _read_smtp_config(db_session)
        assert cfg[host_key] == "smtp.example.com"
        assert cfg[port_key] == "465"
        assert all(key.startswith("smtp_") for key in cfg)  # 非 smtp_ 前缀的设置一律不读

    @pytest.mark.asyncio
    async def test_send_email_empty_config_dict(self) -> None:
        """空配置 dict 时 send_email 抛 RuntimeError（host 为空）"""
        from unittest.mock import AsyncMock, patch

        with patch("app.modules.hr.mail_service._read_smtp_config", new_callable=AsyncMock) as mock_read:
            mock_read.return_value = {}
            with pytest.raises(RuntimeError, match="SMTP 未配置"):
                await send_email(
                    to="test@example.com",
                    subject="测试",
                    html_body="<p>测试</p>",
                    session=AsyncMock(),
                )
