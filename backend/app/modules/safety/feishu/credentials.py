"""安全模块飞书应用的凭证读取：各客户端共用一处，缺哪一项都按「未配置」处理。

App Secret 只在内存里用：不进日志、异常信息和返回值。
"""

from __future__ import annotations

from app.core.config import get_settings


def app_credentials() -> tuple[str, str] | None:
    """(app_id, app_secret)；任一项为空返回 None，调用方不得外呼飞书。"""
    settings = get_settings()
    app_id = settings.SAFETY_FEISHU_APP_ID
    app_secret = settings.SAFETY_FEISHU_APP_SECRET
    if not app_id or not app_secret:
        return None
    return app_id, app_secret
