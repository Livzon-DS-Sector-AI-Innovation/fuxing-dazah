"""系统设置请求模型。"""

from typing import Any

from pydantic import RootModel


class SystemSettingsUpdate(RootModel[dict[str, Any]]):
    """保存系统设置请求体：键为配置键、值为任意 JSON 值（存储时统一字符串化）。"""
