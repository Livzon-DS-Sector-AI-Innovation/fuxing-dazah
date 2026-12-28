"""签字平台用例的公共前置。"""

from __future__ import annotations

from collections.abc import AsyncIterator
from unittest.mock import AsyncMock

import pytest

from app.core.config import get_settings


@pytest.fixture(autouse=True)
async def signature_env(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[AsyncMock]:
    """回调地址已配置（发起时要拼进 callbackUrl）；飞书发卡一律打桩——用例里的发起人
    可能是开发库里的真实账号，签署通知绝不能真发出去。返回打桩对象供用例断言。"""
    monkeypatch.setattr(get_settings(), "SIGNATURE_CALLBACK_BASE_URL", "http://dazah.test")
    send = AsyncMock(return_value=True)
    monkeypatch.setattr("app.platform.integrations.feishu.notification.send_user_card", send)
    yield send
