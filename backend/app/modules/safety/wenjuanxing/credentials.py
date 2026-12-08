"""安全模块问卷星 ApiKey 的凭证读取；未配置返回 None，调用方不得外呼。

ApiKey 只在内存里用：不进日志、异常信息和返回值。
"""

from __future__ import annotations

from app.core.config import get_settings


def api_key() -> str | None:
    """问卷星开放平台 ApiKey；未配置返回 None。"""
    key = get_settings().SAFETY_WJX_API_KEY.strip()
    return key or None
